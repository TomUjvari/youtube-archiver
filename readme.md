# Youtube Archiver  
This project allows you to archive an entire Youtube channel's content with their upload date embedded in the saved videos. Also works for playlists and single videos.\
It can also download music with embedded metadata and thumbnail; the solid color side bars YouTube adds to square song thumbnails are cropped off automatically.

## GUI  
Run the app without the console:  
- Windows: `run.bat`  
- Linux / macOS: `run.sh`
- Or on any platform: `python gui.py` (macOS/Linux may need `python3`)

The window has a **URL** field plus **Download video** / **Download audio** buttons. The link type (single video, playlist or channel) is detected from the URL; if it can't be detected you are asked to pick one. **Settings** opens a window with the API key (hidden input), browser, JS runtime, video format and audio format (mp3/flac) fields, plus **Download yt-dlp** and **Update yt-dlp** buttons.  
- Video downloads go to `saved/single`, `saved/playlist_<ID>` or `saved/<handle>`; audio downloads go to `saved/music`.  
- If a batch download (playlist or channel) has links that failed, the links left to download are saved immediately to `backups/<folder name>.txt`. You can choose to resume a failed batch download from this list at any moment.
- `main.py` still works as a console app if you prefer the menu.  
- All paths (settings, `saved/`, `backups/`, the yt-dlp binary) are resolved relative to the project folder, so it can be launched from any working directory.

## Converting videos for compatibility  
Many editing suites cannot import AV1/VP9 video or Opus audio, and YouTube serves 4K video only as AV1/VP9 with Opus audio, so archived videos often fail with "The file has an unsupported compression type". The archiver therefore keeps the best-quality streams, and `compatibility_encode.py` makes a widely compatible copy on demand:  
- Windows: drag video files or folders onto `compatibility_encode.bat` (or run `python compatibility_encode.py <files/folders>`).  
- Linux / macOS: run `./compatibility_encode.sh <files/folders>` (file managers there do not pass dropped files to scripts, so use the shell).  
- It writes `<name>_compat.mp4` next to the source and leaves the original untouched.  
- Already compatible files (H.264/HEVC + AAC) are skipped; H.264/HEVC with other audio are remuxed (video stream copied, audio to AAC); AV1/VP9 are transcoded with a GPU encoder when available (NVENC, QSV, AMF or VideoToolbox, in platform-appropriate order) and libx264/libx265 otherwise. Output is HEVC above 1080p and H.264 below.  
- Options: `--codec h264|hevc|auto`, `--height 1080` (downscale, e.g. 4K -> 1080p), `--no-hw` (software encode), `--force` (rebuild existing copies).  
- Needs `ffmpeg` and `ffprobe` on `PATH` (already required by the archiver).  

## Requirements  
- Get your own [Youtube API key](https://console.cloud.google.com/apis/api/youtube.googleapis.com) (needed for channel/playlist listings and video upload dates).  
- [Python](https://www.python.org/) 3.10+ with tkinter and the `requests` library installed.  
- `mutagen`, `pillow` and `numpy` for cropping the cover art of audio downloads: `pip install mutagen pillow numpy`. If they are missing the app logs a warning and skips the crop.
- [yt-dlp](https://github.com/yt-dlp/yt-dlp/releases) - looked up in this order:  
  1. a binary in the project folder (`yt-dlp.exe` on Windows, `yt-dlp_macos` on macOS, `yt-dlp_linux` on Linux; the plain `yt-dlp` zipapp also works on macOS/Linux)  
  2. `yt-dlp` on your `PATH` (pip, pipx, brew, winget, apt, ...)  
  3. the Python module (`python -m yt_dlp`), for pip installs whose scripts folder isn't on `PATH`  

  If none is found, the GUI Settings window (or the console startup prompt) can download the official binary for your OS/architecture into the project folder; if that fails, manual instructions are printed.  
- [FFMPEG](https://ffmpeg.org/) for audio extraction and embedding thumbnails. It must be on your `PATH`.

### Installing the dependencies  
- Windows: `winget install yt-dlp.yt-dlp` and `winget install Gyan.FFmpeg` (or `choco` / `scoop`, or download `yt-dlp.exe` into the project folder).  
- macOS: `brew install yt-dlp ffmpeg`.  
- Linux: `sudo apt install ffmpeg` (or your distro's package manager) and either `sudo apt install yt-dlp` or the `yt-dlp_linux` binary in the project folder.  

### Updating yt-dlp  
The **Update yt-dlp** button runs the built-in updater (`yt-dlp -U`) for standalone binaries, and `python -m pip install -U yt-dlp` for pip installs. If neither works (e.g. a distro package), the manual command to run is shown in the log.

### Cover art cropping  
After an audio download, the embedded thumbnail is cropped of the solid color bars YouTube adds when it pads square song artwork to 16:9. To run the same cleanup over an existing folder (default: the project folder), use `python thumbnails.py [folder]`; files that are already square are left alone.

> [!NOTE]
> You might get flagged as a bot. It is highly recommended to install the `yt-dlp-ejs` python library and a [supported javascript runtime](https://github.com/yt-dlp/yt-dlp/wiki/EJS) in order to avoid detection. The program will ask you for the browser to get cookies from (firefox/chrome) as well as your Javascript runtime (deno/node/bun/quickjs).
