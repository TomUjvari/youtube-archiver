import importlib.util
import json
import os
import platform
import shutil
import subprocess
import sys
import time
from datetime import datetime, timezone
from urllib.parse import urlparse, parse_qs

import requests

# Platform detection
IS_WINDOWS = sys.platform == "win32"
IS_MACOS = sys.platform == "darwin"
IS_LINUX = sys.platform.startswith("linux")

# Everything the app reads/writes lives next to this file, regardless of cwd
APP_DIR = os.path.dirname(os.path.abspath(__file__))
SETTINGS_FILE = os.path.join(APP_DIR, "settings.json")
SAVED_DIR = os.path.join(APP_DIR, "saved")

# Import Windows-specific modules only on Windows
if IS_WINDOWS:
    import ctypes
    from ctypes import wintypes

BASE_URL = "https://www.googleapis.com/youtube/v3"
YTDLP_RELEASES_URL = "https://github.com/yt-dlp/yt-dlp/releases/latest/download"
YTDLP_RELEASES_PAGE = "https://github.com/yt-dlp/yt-dlp/releases"

#region Settings

def change_settings():
    api_key = input("API key: ")
    browser = input("Preferred browser (firefox/chrome): ")
    js_runtime = input("JS runtime (deno/node/bun/quickjs): ")
    _formatInput = input("Save as MP4 instead of MKV? (Y/n): ")
    format = "mkv" if _formatInput.strip().lower() == "n" else "mp4"
    audio_format = input("Audio format (mp3/flac) [mp3]: ").strip().lower() or "mp3"
    if audio_format not in ("mp3", "flac"):
        print(f"Unknown audio format '{audio_format}', using mp3.")
        audio_format = "mp3"

    result = {"API_KEY": api_key, "BROWSER": browser, "JS_RUNTIME": js_runtime, "FORMAT": format, "AUDIO_FORMAT": audio_format}

    with open(SETTINGS_FILE, "w", encoding="utf-8") as fp:
        json.dump(result, fp, indent=4)
        print("Settings successfully saved to settings.json!")

    return result

def get_settings():
    try:
        with open(SETTINGS_FILE, "r", encoding="utf-8") as json_file:
            data = json.load(json_file)
            data.setdefault("AUDIO_FORMAT", "mp3")
            return data
    except (json.JSONDecodeError, FileNotFoundError):
        print("Settings not found. Let's set them.")
        return change_settings()

#endregion

#region Youtube API

def get_channel_id(api_key, handle):
    # Remove @ if present to prevent double encoding issues if user adds it
    handle = handle.replace("@", "")
    param = f"forHandle={handle}"
    url = f"{BASE_URL}/channels?key={api_key}&part=id,contentDetails&{param}"
    response = requests.get(url)
    data = response.json()

    if "items" not in data or len(data["items"]) == 0:
        print(f"Error: Could not find channel for '{handle}'.")
        # Print debug info safely
        if "error" in data:
            print("API Error:", data["error"]["message"])
        sys.exit(1)

    return data["items"][0]["id"]


def get_list_of_video_links(api_key:str, channel_id:str, output_file:str = None):
    url = f"{BASE_URL}/channels?key={api_key}&part=contentDetails&id={channel_id}"
    data = requests.get(url).json()
    
    try:
        uploads_id = data["items"][0]["contentDetails"]["relatedPlaylists"]["uploads"]
    except (IndexError, KeyError):
        print("Error: Could not retrieve uploads playlist. Check API Key or Channel ID.")
        sys.exit(1)

    videos = []
    page_token = ""
    print("Fetching video list...")

    while True:
        url = (
            f"{BASE_URL}/playlistItems"
            f"?part=snippet&playlistId={uploads_id}"
            f"&maxResults=50&pageToken={page_token}&key={api_key}"
        )
        res = requests.get(url).json()
        for item in res.get("items", []):
            video_id = item["snippet"]["resourceId"]["videoId"]
            publish_date = item["snippet"]["publishedAt"]
            videos.append((publish_date, f"https://youtu.be/{video_id}"))

        page_token = res.get("nextPageToken", "")
        if not page_token:
            break

    # Sort by date (oldest first)
    videos.sort(key=lambda x: x[0], reverse=False)

    if output_file:
        with open(output_file, "w", encoding="utf-8") as f:
            for date, link in videos:
                f.write(f"{date} {link}\n")
        print(f"Saved {len(videos)} videos to {output_file}")

    return videos


def get_video_publish_date(api_key: str, video_url: str) -> datetime:
    # Extract video ID
    if "v=" in video_url:
        video_id = video_url.split("v=")[1].split("&")[0]
    elif "youtu.be/" in video_url:
        video_id = video_url.split("youtu.be/")[1].split("?")[0]
    else:
        raise ValueError("Invalid YouTube URL")

    url = (
        f"{BASE_URL}/videos"
        f"?part=snippet&id={video_id}&key={api_key}"
    )
    data = requests.get(url).json()

    if not data.get("items"):
        raise RuntimeError("Could not retrieve video metadata")

    published_at = data["items"][0]["snippet"]["publishedAt"]
    return datetime.fromisoformat(published_at.replace("Z", "+00:00"))


def get_playlist_videos(api_key: str, playlist_url: str):
    """
    Fetch all videos from a playlist URL and save them to:
    ./saved/playlist_{ID}/video_list.txt
    
    Returns:
        List of (publish_date, video_url) and the folder path
    """

    # --- Extract playlist ID ---
    parsed = urlparse(playlist_url)
    query = parse_qs(parsed.query)

    if "list" not in query:
        # Fallback if the user pasted just the ID or a different format
        if "list=" in playlist_url:
             playlist_id = playlist_url.split("list=")[1].split("&")[0]
        else:
            raise ValueError("Invalid playlist URL: missing list parameter")
    else:
        playlist_id = query["list"][0]

    # --- Prepare output directory ---
    base_dir = os.path.join(SAVED_DIR, f"playlist_{playlist_id}")
    os.makedirs(base_dir, exist_ok=True)

    output_file = os.path.join(base_dir, "video_list.txt")

    videos = []
    page_token = ""

    print(f"Fetching playlist videos for ID: {playlist_id}...")

    while True:
        params = {
            "part": "snippet",
            "playlistId": playlist_id,
            "maxResults": 50,
            "pageToken": page_token,
            "key": api_key,
        }

        res = requests.get(f"{BASE_URL}/playlistItems", params=params).json()
        
        if "error" in res:
            print("API Error:", res["error"]["message"])
            break

        for item in res.get("items", []):
            snippet = item.get("snippet")
            if not snippet:
                continue

            video_id = snippet["resourceId"]["videoId"]
            publish_date = snippet["publishedAt"]
            videos.append((publish_date, f"https://youtu.be/{video_id}"))

        page_token = res.get("nextPageToken", "")
        if not page_token:
            break

    # Sort oldest → newest
    videos.sort(key=lambda x: x[0])

    # --- Save to file ---
    with open(output_file, "w", encoding="utf-8") as f:
        for date, link in videos:
            f.write(f"{date} {link}\n")

    print(f"Saved {len(videos)} videos to {output_file}")

    return videos, base_dir

#endregion

#region Video Saving

def set_windows_file_times(path, dt):
    """
    Set creation, access, and modification times on Windows.
    dt must be a timezone-aware UTC datetime.
    """
    if not IS_WINDOWS:
        return
    
    FILE_WRITE_ATTRIBUTES = 0x100
    OPEN_EXISTING = 3

    # Ensure path is absolute for ctypes
    path = os.path.abspath(path)

    try:
        handle = ctypes.windll.kernel32.CreateFileW(
            path,
            FILE_WRITE_ATTRIBUTES,
            0,
            None,
            OPEN_EXISTING,
            0,
            None
        )

        if handle == -1:
            return

        # Convert datetime to Windows FILETIME
        windows_epoch = datetime(1601, 1, 1, tzinfo=dt.tzinfo)
        intervals = int((dt - windows_epoch).total_seconds() * 10**7)

        low = intervals & 0xFFFFFFFF
        high = intervals >> 32

        filetime = wintypes.FILETIME(low, high)

        ctypes.windll.kernel32.SetFileTime(
            handle,
            ctypes.byref(filetime),
            ctypes.byref(filetime),
            ctypes.byref(filetime)
        )

        ctypes.windll.kernel32.CloseHandle(handle)
    except Exception:
        pass # Fail silently on timestamp errors to keep process running


def save_list_of_videos_from_list(links:list, format:str, output_dir:str, cookies_browser:str, js_runtime:str, log=None):
    succeeded = 0
    for i, (date, url) in enumerate(links):
        print(f"[{i+1}/{len(links)}] Processing {url}...")
        try:
            dt = datetime.fromisoformat(date.replace("Z", "+00:00"))
            if save_video(url, dt, format, output_dir, cookies_browser, js_runtime, log=log):
                succeeded += 1
        except Exception as e:
            print(f"Failed to process {url}: {e}")
    return succeeded, len(links)


def save_list_of_videos_from_txt_file(handle:str, format:str, cookies_browser:str, js_runtime:str, log=None):
    # Reconstruct the expected file path
    base_dir = os.path.join(SAVED_DIR, handle)
    video_list_path = os.path.join(base_dir, "video_list.txt")

    if not os.path.exists(video_list_path):
        print(f"Error: No such file: {video_list_path}")
        print("Run option [1] first to generate the video list.")
        return 0, 0

    with open(video_list_path, "r", encoding="utf-8") as f:
        lines = [line.strip() for line in f if line.strip()]

    total = len(lines)
    succeeded = 0
    for i, line in enumerate(lines):
        try:
            date_str, url = line.split(maxsplit=1)
            dt = datetime.fromisoformat(date_str.replace("Z", "+00:00"))
        except ValueError:
            print(f"Skipping invalid line: {line}")
            continue

        print(f"[{i+1}/{total}] Processing {url}...")
        try:
            if save_video(url, dt, format, base_dir, cookies_browser, js_runtime, log=log):
                succeeded += 1
        except Exception as e:
            print(f"Failed to process {url}: {e}")
    return succeeded, total


#region yt-dlp resolution

_ytdlp_cache = None


def ytdlp_asset_name():
    """Official yt-dlp release asset name for this OS/architecture."""
    if IS_WINDOWS:
        machine = platform.machine().lower()
        if machine in ("arm64", "aarch64"):
            return "yt-dlp_arm64.exe"
        if machine in ("x86", "i386", "i686"):
            return "yt-dlp_x86.exe"
        return "yt-dlp.exe"
    if IS_MACOS:
        return "yt-dlp_macos"

    # Linux and other POSIX: standalone build; musl detection like yt-dlp's own updater
    machine = platform.machine().lower()
    libc_name = platform.libc_ver()[0]
    prefix = "yt-dlp_linux" if libc_name == "glibc" else "yt-dlp_musllinux"
    if machine in ("aarch64", "arm64"):
        return prefix + "_aarch64"
    if machine in ("x86_64", "amd64"):
        return prefix
    return "yt-dlp"  # platform-independent zipapp (needs Python on PATH)


def _local_ytdlp_names():
    """Candidate file names for a yt-dlp binary stored in APP_DIR."""
    asset = ytdlp_asset_name()
    if IS_WINDOWS:
        names = [asset, "yt-dlp.exe", "yt-dlp_x86.exe", "yt-dlp_arm64.exe"]
    elif IS_MACOS:
        names = [asset, "yt-dlp", "yt-dlp_macos"]
    else:
        names = [asset, "yt-dlp", "yt-dlp_linux", "yt-dlp_linux_aarch64",
                 "yt-dlp_musllinux", "yt-dlp_musllinux_aarch64"]
    unique = []
    for name in names:
        if name not in unique:
            unique.append(name)
    return unique


def _is_pip_script(path):
    """True if path is a small Python wrapper script importing yt_dlp."""
    try:
        with open(path, "rb") as f:
            head = f.read(4096)
    except OSError:
        return False
    return head.startswith(b"#!") and b"yt_dlp" in head


def _is_pip_managed(path):
    """Best-effort guess whether a yt-dlp executable was installed with pip."""
    real = os.path.realpath(path)
    if IS_WINDOWS:
        scripts_dir = os.path.realpath(os.path.join(os.path.dirname(sys.executable), "Scripts"))
        return os.path.dirname(real).lower() == scripts_dir.lower()
    # POSIX: pip console scripts sit next to the interpreter in the same bin folder
    if _is_pip_script(real):
        return os.path.dirname(real) == os.path.realpath(os.path.dirname(sys.executable))
    return False


def clear_ytdlp_cache():
    global _ytdlp_cache
    _ytdlp_cache = None


def get_ytdlp_info():
    """Locate yt-dlp: binary in the app folder -> PATH -> python module.

    Returns {"argv", "source", "location", "kind"} (kind is "binary" or "pip") or None.
    """
    global _ytdlp_cache
    if _ytdlp_cache is not None:
        return _ytdlp_cache

    # 1. binary stored next to the app
    for name in _local_ytdlp_names():
        path = os.path.join(APP_DIR, name)
        if os.path.isfile(path):
            if not IS_WINDOWS and not os.access(path, os.X_OK):
                try:
                    os.chmod(path, os.stat(path).st_mode | 0o111)
                except OSError:
                    pass
            _ytdlp_cache = {"argv": [path], "source": "app folder", "location": path, "kind": "binary"}
            return _ytdlp_cache

    # 2. yt-dlp on PATH
    found = shutil.which("yt-dlp")
    if found:
        kind = "pip" if _is_pip_managed(found) else "binary"
        _ytdlp_cache = {"argv": [found], "source": "PATH", "location": found, "kind": kind}
        return _ytdlp_cache

    # 3. python module (pip install whose scripts folder is not on PATH)
    if importlib.util.find_spec("yt_dlp") is not None:
        _ytdlp_cache = {"argv": [sys.executable, "-m", "yt_dlp"], "source": "python module",
                        "location": sys.executable, "kind": "pip"}
        return _ytdlp_cache

    return None


def ytdlp_argv():
    """Command prefix for yt-dlp, or RuntimeError with an install hint if missing."""
    info = get_ytdlp_info()
    if info is None:
        raise RuntimeError("yt-dlp was not found. " + ytdlp_install_hint_lines()[0])
    return list(info["argv"])


def _hidden_window_kwargs():
    if IS_WINDOWS:
        return {"creationflags": subprocess.CREATE_NO_WINDOW}
    return {}


def get_ytdlp_version():
    info = get_ytdlp_info()
    if info is None:
        return None
    try:
        result = subprocess.run(
            list(info["argv"]) + ["--version"],
            capture_output=True,
            text=True,
            timeout=15,
            **_hidden_window_kwargs()
        )
        if result.returncode == 0:
            return result.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        pass
    return None


def ytdlp_install_hint_lines():
    lines = [
        f"Put the official yt-dlp binary in: {APP_DIR}",
        "  (Windows: yt-dlp.exe, macOS: yt-dlp_macos, Linux: yt-dlp_linux)",
        f"Downloads: {YTDLP_RELEASES_PAGE}",
    ]
    if IS_WINDOWS:
        lines.append("Or: winget install yt-dlp.yt-dlp   (also: choco install yt-dlp / scoop install yt-dlp)")
        lines.append('Or: py -m pip install -U "yt-dlp[default]"')
    elif IS_MACOS:
        lines.append("Or: brew install yt-dlp")
        lines.append('Or: python3 -m pip install -U "yt-dlp[default]"')
    else:
        lines.append("Or use your package manager (e.g. sudo apt install yt-dlp)")
        lines.append('Or: python3 -m pip install -U "yt-dlp[default]"')
    lines.append("The GUI Settings window can also download yt-dlp for you.")
    return lines


def ffmpeg_install_hint_lines():
    if IS_WINDOWS:
        return [
            "Or: winget install Gyan.FFmpeg   (also: choco install ffmpeg / scoop install ffmpeg)",
            "Restart the app after installing so the new PATH is picked up.",
        ]
    if IS_MACOS:
        return ["Or: brew install ffmpeg"]
    return ["Or use your package manager (e.g. sudo apt install ffmpeg)"]


def ytdlp_update_hint_lines():
    lines = ["Update yt-dlp manually:"]
    if IS_WINDOWS:
        lines.append("  winget upgrade yt-dlp.yt-dlp   (also: scoop update yt-dlp / choco upgrade yt-dlp)")
        lines.append(f"  Or download the latest yt-dlp.exe: {YTDLP_RELEASES_PAGE}")
    elif IS_MACOS:
        lines.append("  brew upgrade yt-dlp")
        lines.append('  Or: python3 -m pip install -U "yt-dlp[default]"')
    else:
        lines.append('  python3 -m pip install -U "yt-dlp[default]"')
        lines.append("  Or use your package manager (e.g. sudo apt install --only-upgrade yt-dlp)")
    return lines


def download_ytdlp(log=None):
    """Download the official yt-dlp release binary for this platform into APP_DIR.

    Returns True on success; on failure logs manual install instructions.
    """
    def emit(msg):
        if log:
            log(msg)
        else:
            print(msg)

    asset = ytdlp_asset_name()
    url = f"{YTDLP_RELEASES_URL}/{asset}"
    dest = os.path.join(APP_DIR, asset)
    part = dest + ".part"
    emit(f"Downloading yt-dlp from {url} ...")
    try:
        import urllib.request
        request = urllib.request.Request(url, headers={"User-Agent": "youtube-archiver"})
        with urllib.request.urlopen(request, timeout=60) as response, open(part, "wb") as out:
            shutil.copyfileobj(response, out)
        os.replace(part, dest)
    except Exception as e:
        try:
            if os.path.exists(part):
                os.remove(part)
        except OSError:
            pass
        emit(f"Could not download yt-dlp: {e}")
        emit("Install yt-dlp manually:")
        for line in ytdlp_install_hint_lines():
            emit("  " + line)
        return False

    if not IS_WINDOWS:
        try:
            os.chmod(dest, 0o755)
        except OSError:
            pass
    clear_ytdlp_cache()
    emit(f"yt-dlp saved to {dest}")
    return True


def run_command(cmd:list, log=None):
    """Run a command and return its exit code.

    If log is given (e.g. by the GUI), output is captured and passed to it
    line by line instead of being printed to the console.
    """
    if log is None:
        return subprocess.run(cmd, capture_output=False).returncode

    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        bufsize=1,
        **_hidden_window_kwargs()
    )
    stdout = proc.stdout
    if stdout is not None:
        for line in stdout:
            line = line.strip()
            if line:
                log(line)
        stdout.close()
    return proc.wait()


run_ytdlp = run_command

#endregion


def save_video(url:str, date:datetime, format:str, output_dir:str, cookies_browser:str, js_runtime:str, log=None):
    # Snapshot files in the specific output directory
    if not os.path.exists(output_dir):
        os.makedirs(output_dir)

    before_files = set(os.listdir(output_dir))

    # Construct the output path template for yt-dlp
    output_template = os.path.join(output_dir, "%(title)s.%(ext)s")
    
    cmd = ytdlp_argv()
    if cookies_browser:
        cmd.extend(["--cookies-from-browser", cookies_browser])
    if js_runtime:
        cmd.extend(["--js-runtimes", js_runtime])
    
    cmd.extend([
        "--embed-subs",
        "--embed-thumbnail",
        "--embed-metadata",
        "--embed-chapters",
        "--embed-info-json",
        "--remux-video", format,
        "-o", output_template,
        url
    ])

    # Run yt-dlp
    retry_count = 0
    while retry_count < 3:
        returncode = run_ytdlp(cmd, log)
        if returncode == 0:
            break
        print("Download failed, retrying in 5 seconds...")
        time.sleep(5)
        retry_count += 1
    
    if retry_count == 3:
        print(f"Error: yt-dlp failed to download {url} after 3 retries.")
        return False

    # Check for new files in the output directory
    after_files = set(os.listdir(output_dir))
    new_files = list(after_files - before_files)

    video_path = None
    
    # 1. Look for exact format match among new files
    for f in new_files:
        if f.lower().endswith(f".{format}"):
            video_path = os.path.join(output_dir, f)
            break
            
    # 2. Fallback: take the largest new file
    if not video_path and new_files:
        new_files_full_path = [os.path.join(output_dir, f) for f in new_files]
        new_files_full_path.sort(key=os.path.getsize, reverse=True)
        video_path = new_files_full_path[0]

    if not video_path:
        # This usually means the file already existed and yt-dlp skipped it.
        # We return quietly so we don't try to set timestamps on a null path.
        print(f"No new file created (File likely already exists).")
        return True

    # Set modification & access time (portable)
    ts = date.timestamp()
    try:
        os.utime(video_path, (ts, ts))
        # Set creation time (Windows only)
        if IS_WINDOWS:
            set_windows_file_times(video_path, date)
    except OSError as e:
        print(f"Could not set timestamps on {video_path}: {e}")

    return True


def get_upload_date_from_info_json(info_json_path):
    """Read upload_date (or timestamp) from a yt-dlp .info.json file. Returns aware UTC datetime or None."""
    try:
        with open(info_json_path, "r", encoding="utf-8") as f:
            info = json.load(f)
    except (OSError, json.JSONDecodeError):
        return None

    try:
        if info.get("timestamp"):
            return datetime.fromtimestamp(info["timestamp"], tz=timezone.utc)
        if info.get("upload_date"):
            dt = datetime.strptime(info["upload_date"], "%Y%m%d")
            return dt.replace(tzinfo=timezone.utc)
    except (ValueError, OSError, OverflowError):
        return None
    return None


AUDIO_FORMATS = ("mp3", "flac")
AUDIO_EXTENSIONS = (".mp3", ".flac", ".m4a", ".opus", ".ogg", ".wav")

COVER_ART_PACKAGES = ("mutagen", "PIL", "numpy")
COVER_ART_INSTALL_HINT = "pip install mutagen pillow numpy"
_cover_art_warned = False


def missing_cover_art_packages():
    """Python packages needed to crop cover art that cannot be imported."""
    return [name for name in COVER_ART_PACKAGES if importlib.util.find_spec(name) is None]


def crop_cover_art(path, log=None):
    """Trim solid YouTube bars from the cover art embedded in a downloaded audio file."""
    global _cover_art_warned

    def emit(msg):
        if log:
            log(msg)
        else:
            print(msg)

    try:
        import thumbnails
    except ImportError as e:
        if not _cover_art_warned:
            _cover_art_warned = True
            emit(f"Cover art cropping is disabled ({e}). Install with: {COVER_ART_INSTALL_HINT}")
        return

    status = thumbnails.crop_cover_art(path)
    emit(f"Cover art: {os.path.basename(path)}: {status}")


def download_music(url:str, output_dir:str, cookies_browser:str, js_runtime:str, log=None, audio_format:str="mp3"):
    audio_format = (audio_format or "mp3").strip().lower()
    if audio_format not in AUDIO_FORMATS:
        print(f"Unknown audio format '{audio_format}', using mp3.")
        audio_format = "mp3"

    if not os.path.exists(output_dir):
        os.makedirs(output_dir)

    before_files = set(os.listdir(output_dir))

    # yt-dlp fills the first available field in %(artist,creator,uploader)s
    output_template = os.path.join(output_dir, "%(artist,creator,uploader)s - %(title)s.%(ext)s")

    cmd = ytdlp_argv()
    if cookies_browser:
        cmd.extend(["--cookies-from-browser", cookies_browser])
    if js_runtime:
        cmd.extend(["--js-runtimes", js_runtime])

    cmd.extend([
        "-f", "bestaudio/best",
        "-x",
        "--audio-format", audio_format,
        "--audio-quality", "0",
        "--embed-metadata",
        "--embed-thumbnail",
        "--convert-thumbnails", "jpg",
        "--add-metadata",
        # info json is written only to read the upload date and deleted afterwards
        "--write-info-json",
        "-o", output_template,
        url
    ])

    retry_count = 0
    while retry_count < 3:
        returncode = run_ytdlp(cmd, log)
        if returncode == 0:
            break
        print("Download failed, retrying in 5 seconds...")
        time.sleep(5)
        retry_count += 1

    if retry_count == 3:
        print(f"Error: yt-dlp failed to download {url} after 3 retries.")
        return False

    after_files = set(os.listdir(output_dir))
    new_files = list(after_files - before_files)

    new_audio = [f for f in new_files if f.lower().endswith(AUDIO_EXTENSIONS)]
    new_info_files = [f for f in new_files if f.lower().endswith(".info.json")]

    def find_audio(stem):
        for ext in AUDIO_EXTENSIONS:
            candidate = os.path.join(output_dir, stem + ext)
            if os.path.exists(candidate):
                return candidate
        return None

    # Audio files yt-dlp wrote or re-tagged this run. An existing file is not
    # in new_files, but yt-dlp can still re-embed its thumbnail, so info json
    # matches count as well.
    audio_paths = [os.path.join(output_dir, f) for f in new_audio]
    info_matches = []
    for info_file in new_info_files:
        info_path = os.path.join(output_dir, info_file)
        audio_path = find_audio(info_file[:-len(".info.json")])
        info_matches.append((info_path, audio_path))
        if audio_path and audio_path not in audio_paths:
            audio_paths.append(audio_path)

    # Crop the solid side bars YouTube adds to square song thumbnails. Must run
    # before the timestamps are set, because rewriting the tags updates mtime.
    for audio_path in audio_paths:
        crop_cover_art(audio_path, log=log)

    # Set the file times to the upload date, like video downloads do. The info
    # json is only used to read the date and is deleted afterwards so it does
    # not clutter the results.
    for info_path, audio_path in info_matches:
        dt = get_upload_date_from_info_json(info_path)
        if audio_path and dt:
            ts = dt.timestamp()
            try:
                os.utime(audio_path, (ts, ts))
                if IS_WINDOWS:
                    set_windows_file_times(audio_path, dt)
            except OSError as e:
                print(f"Could not set timestamps on {audio_path}: {e}")

        try:
            os.remove(info_path)
        except OSError as e:
            print(f"Could not remove {info_path}: {e}")

    if not new_audio:
        # yt-dlp skips files that already exist, so nothing new was written.
        print("No new audio file created (File likely already exists).")
        return True

    return True

#endregion

#region Main Commands

def get_main_input():
    cmd = input(
        "\nWhat do you want to do?"
        "\n[1] Download an entire channel"
        "\n[2] Resume channel download (from saved list)"
        "\n[3] Download a single video"
        "\n[4] Download a Playlist"
        "\n[5] Download music (MP3)"
        "\n[6] Update yt-dlp"
        "\n[7] Change settings"
        "\n[8] Quit"
        "\n>"
    )
    if cmd not in ["1", "2", "3", "4", "5", "6", "7", "8"]:
        print("Invalid input. Try again.")
        return get_main_input()
    return cmd


def get_download_input(single_mode:bool = False):
    settings = get_settings()
    API_KEY = settings["API_KEY"]
    COOKIES = settings["BROWSER"]
    JS_RUNTIME = settings["JS_RUNTIME"]
    FORMAT = settings["FORMAT"]
    
    result = {
        "API_KEY": API_KEY,
        "FORMAT": FORMAT,
        "COOKIES": COOKIES,
        "JS_RUNTIME": JS_RUNTIME,
    }

    if single_mode:
        VIDEO_URL = input("Enter video URL: \n>").strip()
        result["VIDEO_URL"] = VIDEO_URL
    else:
        HANDLE = input("Enter channel handle (e.g. ChannelName): \n>").strip().replace("@", "")
        result["HANDLE"] = HANDLE 
    
    return result

def get_music_input():
    settings = get_settings()

    url = input("Enter music URL (video or playlist): \n>").strip()
    output_dir = input("Enter output directory (default: ./saved/music):\n>").strip()
    if not output_dir:
        output_dir = os.path.join(SAVED_DIR, "music")

    return {
        "URL": url,
        "OUTPUT_DIR": output_dir,
        "COOKIES": settings["BROWSER"],
        "JS_RUNTIME": settings["JS_RUNTIME"],
        "AUDIO_FORMAT": settings.get("AUDIO_FORMAT", "mp3"),
    }


def get_playlist_input():
    settings = get_settings()
    
    url = input("Enter Playlist URL: \n>").strip()
    
    return {
        "API_KEY": settings["API_KEY"],
        "FORMAT": settings["FORMAT"],
        "COOKIES": settings["BROWSER"],
        "JS_RUNTIME": settings["JS_RUNTIME"],
        "URL": url
    }


def download_channel(api_key:str, handle:str, format:str, cookies:str, js_runtime:str, log=None):
    # 1. Define and Create Directory Path: ./saved/{handle}
    folder_path = os.path.join(SAVED_DIR, handle)

    if not os.path.exists(folder_path):
        os.makedirs(folder_path)
        print(f"Created directory: {folder_path}")

    # 2. Get Channel ID safely
    CHANNEL_ID = get_channel_id(api_key, handle)
    print(f"Found Channel ID: {CHANNEL_ID}")

    # 3. Get Links
    list_output_path = os.path.join(folder_path, "video_list.txt")
    VIDEO_LINKS = get_list_of_video_links(api_key, CHANNEL_ID, list_output_path)
    
    # 4. Save Videos
    counts = save_list_of_videos_from_list(VIDEO_LINKS, format, folder_path, cookies, js_runtime, log=log)
    
    print(f"\nAll tasks completed. Videos are in: {folder_path}")
    return counts


def download_channel_from_txt_file(handle:str, format:str, cookies:str, js_runtime:str, log=None):
    # 1. Define folder path just for the final print message logic
    folder_path = os.path.join(SAVED_DIR, handle)

    # 2. Save Videos (logic handles reading the file)
    counts = save_list_of_videos_from_txt_file(handle, format, cookies, js_runtime, log=log)
    
    print(f"\nAll tasks completed. Videos are in: {folder_path}")
    return counts


def download_playlist_process(api_key: str, playlist_url: str, format: str, cookies: str, js_runtime: str, log=None):
    # 1. Fetch videos and get the determined folder path
    video_links, folder_path = get_playlist_videos(api_key, playlist_url)
    
    # 2. Save Videos
    counts = save_list_of_videos_from_list(video_links, format, folder_path, cookies, js_runtime, log=log)
    
    print(f"\nAll tasks completed. Videos are in: {folder_path}")
    return counts


def download_single_video(api_key: str, url: str, format: str, cookies: str, js_runtime: str):
    output_dir = input("Enter output directory (default: ./saved/single):\n>").strip()

    if not output_dir:
        output_dir = os.path.join(SAVED_DIR, "single")

    if not os.path.exists(output_dir):
        os.makedirs(output_dir)

    try:
        dt = get_video_publish_date(api_key, url)
        print(f"Video publish date: {dt.isoformat()}")
    except Exception as e:
        print(f"Warning: Could not fetch date from API ({e}). Using current time.")
        dt = datetime.now()

    save_video(url, dt, format, output_dir, cookies, js_runtime)


def update_yt_dlp(log=None):
    """Update yt-dlp: built-in self-update for standalone binaries, pip for pip installs."""
    def emit(msg):
        if log:
            log(msg)
        else:
            print(msg)

    info = get_ytdlp_info()
    if info is None:
        emit("yt-dlp was not found, so it cannot be updated.")
        for line in ytdlp_install_hint_lines():
            emit("  " + line)
        return False

    if info["kind"] == "pip":
        emit("Updating yt-dlp with pip ...")
        cmd = [sys.executable, "-m", "pip", "install", "-U", "--disable-pip-version-check", "yt-dlp"]
    else:
        emit("Updating yt-dlp with its built-in updater ...")
        cmd = list(info["argv"]) + ["-U"]

    if run_command(cmd, log) != 0:
        emit("yt-dlp update failed.")
        for line in ytdlp_update_hint_lines():
            emit("  " + line)
        return False

    version = get_ytdlp_version()
    emit(f"yt-dlp is now version {version}" if version else "yt-dlp was updated.")
    return True


def check_dependencies(interactive=True):
    """Check for yt-dlp and ffmpeg, offer to download yt-dlp, print install hints."""
    missing = []
    if get_ytdlp_info() is None:
        missing.append("yt-dlp")
    if shutil.which("ffmpeg") is None:
        missing.append("ffmpeg")

    missing_art = missing_cover_art_packages()
    if missing_art:
        print(f"\nWarning: cover art cropping is disabled - missing Python packages: {', '.join(missing_art)}")
        print(f"  Install with: {COVER_ART_INSTALL_HINT}")

    if not missing:
        return True

    print("\n⚠️  WARNING: Missing dependencies!")
    print(f"Missing: {', '.join(missing)}\n")

    if "yt-dlp" in missing and interactive:
        answer = input("Download yt-dlp automatically now? (y/N): ").strip().lower()
        print()
        if answer == "y":
            if download_ytdlp():
                missing.remove("yt-dlp")
                if not missing:
                    return True
                print()

    if "yt-dlp" in missing:
        print("yt-dlp:")
        for line in ytdlp_install_hint_lines():
            print("  " + line)
    if "ffmpeg" in missing:
        print("ffmpeg:")
        for line in ffmpeg_install_hint_lines():
            print("  " + line)
    print()

    if not interactive:
        return False

    response = input("Continue anyway? (y/N): ").strip().lower()
    if response != 'y':
        sys.exit(1)
    return False

#endregion


# Main Process
if __name__ == "__main__":
    print(f"Running on: {platform.system()}")
    check_dependencies()
    _info = get_ytdlp_info()
    if _info:
        print(f"Using yt-dlp {get_ytdlp_version() or 'unknown version'} ({_info['source']}: {_info['location']})")
    
    while True:
        cmd = get_main_input()

        match cmd:
            case "1":
                _ = get_download_input()
                download_channel(_["API_KEY"], _["HANDLE"], _["FORMAT"], _["COOKIES"], _["JS_RUNTIME"])
            case "2":
                print("INFO: Resuming from saved/handle/video_list.txt")
                _ = get_download_input()
                download_channel_from_txt_file(_["HANDLE"], _["FORMAT"], _["COOKIES"], _["JS_RUNTIME"])
            case "3":
                _ = get_download_input(single_mode=True)
                download_single_video(_["API_KEY"], _["VIDEO_URL"], _["FORMAT"], _["COOKIES"], _["JS_RUNTIME"])
            case "4":
                _ = get_playlist_input()
                download_playlist_process(_["API_KEY"], _["URL"], _["FORMAT"], _["COOKIES"], _["JS_RUNTIME"])
            case "5":
                _ = get_music_input()
                download_music(_["URL"], _["OUTPUT_DIR"], _["COOKIES"], _["JS_RUNTIME"], audio_format=_["AUDIO_FORMAT"])
            case "6":
                update_yt_dlp()
            case "7":
                change_settings()
            case "8":
                print("Exiting...")
                break

        print("\n----- TASK COMPLETED -----\n")