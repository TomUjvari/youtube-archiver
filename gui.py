"""Simple GUI for the YouTube archiver (tkinter).

Layout: URL input, "Download video" / "Download audio" buttons, a Settings
button (the settings window also has "Download yt-dlp" and "Update yt-dlp"
buttons), and a log area. The download type (single video / playlist / channel)
is inferred from the URL; if that fails the user is asked to pick one.
"""

import json
import os
import queue
import shutil
import sys
import threading
import tkinter as tk
from datetime import datetime
from tkinter import filedialog, messagebox, ttk
from urllib.parse import parse_qs, urlparse

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

import main as archiver  # noqa: E402  (main anchors its own paths to its folder)

SETTINGS_PATH = os.path.join(BASE_DIR, "settings.json")

# (key, label, choices) - choices None means free-text entry
SETTINGS_FIELDS = [
    ("API_KEY", "YouTube API key", None),
    ("BROWSER", "Cookies browser", ["firefox", "chrome"]),
    ("JS_RUNTIME", "JS runtime", ["node", "deno", "bun", "quickjs"]),
    ("FORMAT", "Video format", ["mp4", "mkv"]),
    ("AUDIO_FORMAT", "Audio format", ["mp3", "flac"]),
]

# Settings added after the first release: missing on disk means this default
SETTINGS_DEFAULTS = {"AUDIO_FORMAT": "mp3"}


#region Settings helpers

def load_settings():
    """Load settings.json without any console prompts. Returns None if missing/incomplete."""
    try:
        with open(SETTINGS_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict):
        return None
    for key, _, _ in SETTINGS_FIELDS:
        if key not in data:
            if key in SETTINGS_DEFAULTS:
                data[key] = SETTINGS_DEFAULTS[key]
            else:
                return None
    return data


def save_settings(data):
    with open(SETTINGS_PATH, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=4)

#endregion

#region URL helpers

def normalize_url(url):
    url = url.strip()
    if "://" not in url:
        url = "https://" + url
    return url


def infer_kind(url):
    """Infer 'video', 'playlist' or 'channel' from a URL. Returns None if unclear."""
    parsed = urlparse(url)
    host = parsed.netloc.lower()
    if host.startswith("www."):
        host = host[4:]
    parts = [p for p in parsed.path.split("/") if p]
    query = parse_qs(parsed.query)

    if host in ("youtube.com", "m.youtube.com", "music.youtube.com"):
        if "v" in query:
            return "video"
        if parts[:1] == ["playlist"] or "list" in query:
            return "playlist"
        if parts and parts[0].startswith("@"):
            return "channel"
        if len(parts) >= 2 and parts[0] in ("c", "user", "channel"):
            return "channel"
        return None
    if host == "youtu.be":
        return "video" if parts else None
    return None


def extract_channel(url):
    """Return ('handle', name) or ('playlist', uploads_playlist_url), or None."""
    parsed = urlparse(url)
    parts = [p for p in parsed.path.split("/") if p]
    if not parts:
        return None
    if parts[0].startswith("@") and len(parts[0]) > 1:
        return "handle", parts[0][1:]
    if parts[0] in ("c", "user") and len(parts) >= 2:
        return "handle", parts[1]
    if parts[0] == "channel" and len(parts) >= 2 and parts[1].startswith("UC"):
        # A channel's uploads playlist has the same ID with "UC" replaced by "UU"
        return "playlist", f"https://www.youtube.com/playlist?list=UU{parts[1][2:]}"
    return None


def ask_kind(root, url):
    """Ask the user what kind of download the URL is. Returns 'video'/'playlist'/'channel' or None."""
    dialog = tk.Toplevel(root)
    dialog.title("What kind of link is this?")
    dialog.transient(root)
    dialog.resizable(False, False)
    dialog.protocol("WM_DELETE_WINDOW", dialog.destroy)

    ttk.Label(
        dialog,
        text=f"Could not tell from the URL what to download:\n{url}\n\nWhat is this link?",
        justify="left",
        wraplength=440,
        padding=16,
    ).pack(anchor="w")

    choice = {"value": None}

    def pick(value):
        choice["value"] = value
        dialog.destroy()

    row = ttk.Frame(dialog, padding=(16, 0, 16, 16))
    row.pack()
    for label, value in (("Single video", "video"), ("Playlist", "playlist"), ("Channel", "channel")):
        ttk.Button(row, text=label, command=lambda v=value: pick(v)).pack(side="left", padx=4)
    ttk.Button(row, text="Cancel", command=dialog.destroy).pack(side="left", padx=4)

    dialog.update_idletasks()
    x = root.winfo_rootx() + max((root.winfo_width() - dialog.winfo_reqwidth()) // 2, 0)
    y = root.winfo_rooty() + max((root.winfo_height() - dialog.winfo_reqheight()) // 2, 0)
    dialog.geometry(f"+{x}+{y}")
    dialog.grab_set()
    root.wait_window(dialog)
    return choice["value"]

#endregion

#region Log plumbing

class QueueStream:
    """Text stream that forwards complete lines into a queue (used to show print() output in the GUI)."""

    def __init__(self, q):
        self.q = q
        self._buffer = ""
        self._lock = threading.Lock()

    def write(self, text):
        if not text:
            return 0
        with self._lock:
            self._buffer += text
            while "\n" in self._buffer:
                line, self._buffer = self._buffer.split("\n", 1)
                line = line.rstrip()
                if line:
                    self.q.put(("log", line))
        return len(text)

    def flush(self):
        pass

#endregion

#region Settings window

class SettingsWindow(tk.Toplevel):
    def __init__(self, app):
        super().__init__(app.root)
        self.app = app
        self.title("Settings")
        self.resizable(False, False)
        self.transient(app.root)
        self.protocol("WM_DELETE_WINDOW", self.destroy)

        frame = ttk.Frame(self, padding=16)
        frame.pack(fill="both", expand=True)

        self.vars = {}
        for i, (key, label, options) in enumerate(SETTINGS_FIELDS):
            ttk.Label(frame, text=label + ":").grid(row=i, column=0, sticky="w", pady=4, padx=(0, 10))
            var = tk.StringVar(value=self.app.settings.get(key, ""))
            self.vars[key] = var
            if options:
                widget = ttk.Combobox(frame, textvariable=var, values=options, width=28)
            else:
                widget = ttk.Entry(frame, textvariable=var, width=31, show="*" if key == "API_KEY" else "")
            widget.grid(row=i, column=1, sticky="ew", pady=4)

        buttons = ttk.Frame(frame)
        buttons.grid(row=len(SETTINGS_FIELDS), column=0, columnspan=2, sticky="ew", pady=(14, 0))
        ttk.Button(buttons, text="Save", command=self.save).pack(side="left")
        ttk.Button(buttons, text="Download yt-dlp", command=self.download_yt_dlp).pack(side="left", padx=(8, 0))
        ttk.Button(buttons, text="Update yt-dlp", command=self.update_yt_dlp).pack(side="left", padx=(8, 0))
        ttk.Button(buttons, text="Close", command=self.destroy).pack(side="right")

        self.status = tk.StringVar(value="")
        ttk.Label(frame, textvariable=self.status).grid(
            row=len(SETTINGS_FIELDS) + 1, column=0, columnspan=2, sticky="w", pady=(10, 0)
        )

        self.update_idletasks()
        x = app.root.winfo_rootx() + max((app.root.winfo_width() - self.winfo_reqwidth()) // 2, 0)
        y = app.root.winfo_rooty() + max((app.root.winfo_height() - self.winfo_reqheight()) // 2, 0)
        self.geometry(f"+{x}+{y}")

    def save(self):
        data = {key: self.vars[key].get().strip() for key, _, _ in SETTINGS_FIELDS}
        missing = [label for key, label, _ in SETTINGS_FIELDS if not data[key]]
        if missing:
            messagebox.showwarning("Settings", "Please fill in: " + ", ".join(missing), parent=self)
            return
        data["FORMAT"] = data["FORMAT"].lower()
        data["AUDIO_FORMAT"] = data["AUDIO_FORMAT"].lower()
        invalid = []
        if data["FORMAT"] not in ("mp4", "mkv"):
            invalid.append("Video format must be mp4 or mkv.")
        if data["AUDIO_FORMAT"] not in ("mp3", "flac"):
            invalid.append("Audio format must be mp3 or flac.")
        if invalid:
            messagebox.showwarning("Settings", "\n".join(invalid), parent=self)
            return
        save_settings(data)
        self.app.settings = data
        self.app.append_log("Settings saved to settings.json")
        self.status.set("Saved.")

    def update_yt_dlp(self):
        if self.app.busy:
            self.status.set("Another task is running - try again when it finishes.")
            return
        self.status.set("Updating yt-dlp...")

        def task(log):
            if archiver.update_yt_dlp(log=log):
                return "yt-dlp is up to date."
            raise RuntimeError("yt-dlp update failed - see the log for manual update instructions.")

        self.app.run_task("Updating yt-dlp", task, on_done=self._update_done)

    def download_yt_dlp(self):
        if self.app.busy:
            self.status.set("Another task is running - try again when it finishes.")
            return
        self.status.set("Downloading yt-dlp...")

        def task(log):
            if not archiver.download_ytdlp(log=log):
                raise RuntimeError("yt-dlp download failed - see the log for manual install instructions.")
            version = archiver.get_ytdlp_version()
            return f"yt-dlp downloaded ({version})." if version else "yt-dlp downloaded."

        self.app.run_task("Downloading yt-dlp", task, on_done=self._update_done)

    def _update_done(self, ok, message):
        if self.winfo_exists():
            self.status.set(message)

#endregion

#region Main window

class App:
    def __init__(self, root):
        self.root = root
        self.q = queue.Queue()
        self.busy = False
        self.progress_active = False
        self.settings = load_settings()
        self.settings_window = None

        # Show print()/tracebacks from main.py and workers in the log area
        sys.stdout = QueueStream(self.q)
        sys.stderr = QueueStream(self.q)

        root.title("YouTube Archiver")
        root.geometry("680x480")
        root.minsize(540, 360)

        outer = ttk.Frame(root, padding=12)
        outer.pack(fill="both", expand=True)
        outer.columnconfigure(0, weight=1)
        outer.columnconfigure(1, weight=1)
        outer.rowconfigure(6, weight=1)

        ttk.Label(outer, text="URL").grid(row=0, column=0, columnspan=2, sticky="w")
        self.url_var = tk.StringVar()
        self.url_entry = ttk.Entry(outer, textvariable=self.url_var)
        self.url_entry.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(2, 10))

        button_row = ttk.Frame(outer)
        button_row.grid(row=2, column=0, columnspan=2, sticky="w")
        self.video_btn = ttk.Button(button_row, text="Download video", command=self.on_download_video)
        self.video_btn.pack(side="left")
        self.audio_btn = ttk.Button(button_row, text="Download audio", command=self.on_download_audio)
        self.audio_btn.pack(side="left", padx=(8, 0))

        resume_row = ttk.Frame(outer)
        resume_row.grid(row=3, column=0, columnspan=2, sticky="w", pady=(8, 0))
        self.resume_btn = ttk.Button(resume_row, text="Resume failed batch download", command=self.on_resume_failed_batch)
        self.resume_btn.pack(side="left")

        self.settings_btn = ttk.Button(outer, text="Settings", command=self.open_settings)
        self.settings_btn.grid(row=4, column=0, columnspan=2, sticky="e", pady=(10, 6))

        self.status_var = tk.StringVar(value="Ready")
        ttk.Label(outer, textvariable=self.status_var).grid(row=5, column=0, columnspan=2, sticky="w", pady=(0, 4))

        log_frame = ttk.Frame(outer)
        log_frame.grid(row=6, column=0, columnspan=2, sticky="nsew")
        self.log_text = tk.Text(log_frame, height=12, state="disabled", wrap="word", font=("Consolas", 9))
        scrollbar = ttk.Scrollbar(log_frame, orient="vertical", command=self.log_text.yview)
        self.log_text.configure(yscrollcommand=scrollbar.set)
        self.log_text.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")

        self.buttons = [self.video_btn, self.audio_btn, self.resume_btn, self.settings_btn]

        root.protocol("WM_DELETE_WINDOW", self.on_close)
        root.after(80, self.poll_queue)
        root.after(100, self.startup_checks)

    # --- startup / shutdown ---

    def startup_checks(self):
        if self.settings is None:
            self.append_log("No complete settings found - please fill in the settings window and press Save.")
            self.open_settings()
        threading.Thread(target=self._report_dependencies, daemon=True).start()

    def _report_dependencies(self):
        """Log where yt-dlp/ffmpeg were found, or install hints (runs in a thread)."""
        info = archiver.get_ytdlp_info()
        if info is None:
            self.log("yt-dlp was not found.")
            for line in archiver.ytdlp_install_hint_lines():
                self.log(line)
        else:
            version = archiver.get_ytdlp_version() or "unknown version"
            self.log(f"Using yt-dlp {version} ({info['source']}: {info['location']})")
        if shutil.which("ffmpeg") is None:
            self.log("Warning: ffmpeg was not found - extracting audio and embedding thumbnails will fail.")
            for line in archiver.ffmpeg_install_hint_lines():
                self.log(line)
        missing_art = archiver.missing_cover_art_packages()
        if missing_art:
            self.log(f"Warning: cover art cropping is disabled - missing Python packages: {', '.join(missing_art)}")
            self.log(f"Install with: {archiver.COVER_ART_INSTALL_HINT}")

    def on_close(self):
        if self.busy:
            if not messagebox.askyesno(
                "Quit?",
                "A download is still running. Quit anyway?",
                parent=self.root,
            ):
                return
        self.root.destroy()

    # --- logging ---

    def log(self, msg):
        """Thread-safe log call (used as the log callback for main.py)."""
        self.q.put(("log", msg))

    def append_log(self, msg):
        """Append a line to the log area (main thread only)."""
        msg = str(msg)
        is_progress = msg.startswith("[download]") and "%" in msg
        self.log_text.configure(state="normal")
        if is_progress and self.progress_active:
            # overwrite the previous progress line instead of spamming the log
            self.log_text.delete("end-1c linestart", "end")
            self.log_text.insert("end", msg + "\n")
        else:
            self.log_text.insert("end", msg + "\n")
        self.progress_active = is_progress
        self.log_text.configure(state="disabled")
        self.log_text.see("end")

    def poll_queue(self):
        try:
            while True:
                item = self.q.get_nowait()
                kind = item[0]
                if kind == "log":
                    self.append_log(item[1])
                elif kind == "retry_prompt":
                    _, count, total, event, answer = item
                    try:
                        answer["value"] = self._ask_retry_dialog(count, total)
                    finally:
                        event.set()
                elif kind == "done":
                    _, ok, message, on_done = item
                    self.busy = False
                    self.set_busy(False)
                    self.status_var.set("Ready")
                    self.append_log(("Done: " if ok else "Error: ") + message)
                    if on_done is not None:
                        on_done(ok, message)
                    elif ok:
                        messagebox.showinfo("Finished", message, parent=self.root)
                    else:
                        messagebox.showerror("Failed", message, parent=self.root)
        except queue.Empty:
            pass
        self.root.after(80, self.poll_queue)

    def _ask_retry_dialog(self, count, total):
        return messagebox.askyesno(
            "Retry failed downloads?",
            f"{count} of {total} downloads failed.\n\n"
            f"Retry the remaining {count} download(s)?\n\n"
            "If you choose No, the links still to download have already been saved in the backups folder.",
            parent=self.root,
        )

    def prompt_retry(self, count, total):
        """Ask on the main thread whether to retry failed downloads (called from a worker)."""
        event = threading.Event()
        answer = {"value": False}
        self.q.put(("retry_prompt", count, total, event, answer))
        event.wait()
        return answer["value"]

    # --- task running ---

    def set_busy(self, busy):
        state = "disabled" if busy else "normal"
        for button in self.buttons:
            button.configure(state=state)

    def run_task(self, label, task, on_done=None):
        """Run task(log) in a worker thread; UI reports the result on the main thread."""
        if self.busy:
            self.append_log("Another download is already running. Please wait for it to finish.")
            return
        self.busy = True
        self.set_busy(True)
        self.status_var.set(label)
        self.append_log(f"--- {label} ---")

        def worker():
            try:
                message = task(self.log)
                self.q.put(("done", True, message or "finished.", on_done))
            except SystemExit:
                self.q.put(("done", False, "operation aborted (see log above).", on_done))
            except BaseException as exc:
                self.q.put(("done", False, str(exc) or exc.__class__.__name__, on_done))

        threading.Thread(target=worker, daemon=True).start()

    # --- button handlers (main thread) ---

    def require_settings(self):
        if self.settings is None:
            messagebox.showinfo("Settings", "Please set your settings first.", parent=self.root)
            self.open_settings()
            return False
        return True

    def get_url(self):
        url = self.url_var.get().strip()
        if not url:
            messagebox.showwarning("URL required", "Please paste a YouTube URL first.", parent=self.root)
            return None
        return normalize_url(url)

    def on_download_video(self):
        if self.busy or not self.require_settings():
            return
        url = self.get_url()
        if url is None:
            return

        kind = infer_kind(url)
        if kind is None:
            kind = ask_kind(self.root, url)
            if kind is None:
                self.append_log(f"Cancelled: could not tell what kind of link this is: {url}")
                return
            self.append_log(f"Download type chosen manually: {kind}")
        else:
            self.append_log(f"Detected download type: {kind}")

        label = {"video": "Downloading video", "playlist": "Downloading playlist", "channel": "Downloading channel"}[kind]
        self.run_task(label, lambda log: self.task_download_video(url, kind, log))

    def on_download_audio(self):
        if self.busy or not self.require_settings():
            return
        url = self.get_url()
        if url is None:
            return
        self.run_task("Downloading audio", lambda log: self.task_download_audio(url, log))

    def on_resume_failed_batch(self):
        if self.busy or not self.require_settings():
            return
        if not archiver.get_backup_files():
            messagebox.showinfo(
                "Resume failed batch download",
                f"No backup files found in:\n{archiver.BACKUPS_DIR}\n\n"
                "A backup is created when a batch download has links that fail.",
                parent=self.root,
            )
            return

        path = filedialog.askopenfilename(
            title="Resume failed batch download",
            initialdir=archiver.BACKUPS_DIR,
            filetypes=[("Text files", "*.txt")],
            parent=self.root,
        )
        if not path:
            return

        backups_dir = os.path.normcase(os.path.abspath(archiver.BACKUPS_DIR))
        if os.path.normcase(os.path.dirname(os.path.abspath(path))) != backups_dir:
            messagebox.showwarning(
                "Resume failed batch download",
                f"Please select a backup file from:\n{archiver.BACKUPS_DIR}",
                parent=self.root,
            )
            return

        self.append_log(f"Selected backup: {path}")
        self.run_task(
            "Resuming failed batch download",
            lambda log: self.task_resume_failed_batch(path, log),
        )

    def open_settings(self):
        if self.settings_window is not None and self.settings_window.winfo_exists():
            self.settings_window.lift()
            return
        if self.settings is None:
            self.settings = {
                "API_KEY": "",
                "BROWSER": "firefox",
                "JS_RUNTIME": "node",
                "FORMAT": "mp4",
                "AUDIO_FORMAT": "mp3",
            }
        self.settings_window = SettingsWindow(self)

    # --- worker tasks (background thread) ---

    def task_download_video(self, url, kind, log):
        s = self.settings
        if s is None:
            raise RuntimeError("Settings are not configured.")
        api_key, fmt = s["API_KEY"], s["FORMAT"]
        cookies, js = s["BROWSER"], s["JS_RUNTIME"]

        if kind == "video":
            try:
                dt = archiver.get_video_publish_date(api_key, url)
            except Exception as exc:
                log(f"Warning: could not fetch the publish date from the API ({exc}). Using the current time.")
                dt = datetime.now()
            out_dir = os.path.join(archiver.SAVED_DIR, "single")
            if not archiver.save_video(url, dt, fmt, out_dir, cookies, js, log=log):
                raise RuntimeError("yt-dlp failed to download the video (see log above).")
            return f"Video saved to {os.path.join(BASE_DIR, out_dir)}"

        if kind == "playlist":
            if "list=" not in url:
                raise ValueError("A playlist URL must contain a 'list=' parameter.")
            videos, folder = archiver.get_playlist_videos(api_key, url)
            result = archiver.download_batch(
                videos, fmt, folder, cookies, js, log=log, ask_retry=self.prompt_retry, api_key=api_key
            )
            return self._result_message(result, "videos", folder)

        if kind == "channel":
            info = extract_channel(url)
            if info is None:
                raise ValueError("No channel handle (@name) or channel ID (/channel/UC...) found in the URL.")
            channel_kind, value = info
            if channel_kind == "handle":
                folder = os.path.join(archiver.SAVED_DIR, value)
                result = archiver.download_channel(
                    api_key, value, fmt, cookies, js, log=log, ask_retry=self.prompt_retry
                )
            else:
                videos, folder = archiver.get_playlist_videos(api_key, value)
                result = archiver.download_batch(
                    videos, fmt, folder, cookies, js, log=log, ask_retry=self.prompt_retry, api_key=api_key
                )
            return self._result_message(result, "videos", folder)

        raise ValueError(f"Unknown download type: {kind}")

    def task_resume_failed_batch(self, backup_path, log):
        s = self.settings
        if s is None:
            raise RuntimeError("Settings are not configured.")
        result = archiver.resume_failed_batch_download(
            backup_path,
            s["API_KEY"],
            s["FORMAT"],
            s["BROWSER"],
            s["JS_RUNTIME"],
            log=log,
            ask_retry=self.prompt_retry,
        )
        name = os.path.splitext(os.path.basename(backup_path))[0]
        folder = os.path.join(archiver.SAVED_DIR, name)
        return self._result_message(result, "videos", folder)

    def task_download_audio(self, url, log):
        s = self.settings
        if s is None:
            raise RuntimeError("Settings are not configured.")
        out_dir = os.path.join(archiver.SAVED_DIR, "music")
        if not archiver.download_music(
            url, out_dir, s["BROWSER"], s["JS_RUNTIME"], log=log, audio_format=s.get("AUDIO_FORMAT", "mp3")
        ):
            raise RuntimeError("yt-dlp failed to download the audio (see log above).")
        return f"Audio saved to {os.path.join(BASE_DIR, out_dir)}"

    @staticmethod
    def _result_message(result, noun, folder):
        path = os.path.abspath(folder)
        if result.total == 0:
            return f"Nothing to download - the list is empty. Folder: {path}"
        if not result.pending:
            return f"Downloaded {result.succeeded}/{result.total} {noun}. Files are in {path}"
        message = (
            f"Downloaded {result.succeeded}/{result.total} {noun} - "
            f"{len(result.pending)} still not downloaded."
        )
        if result.backup_path:
            message += f" Remaining links saved to {result.backup_path}."
        else:
            message += " See log."
        return f"{message} Files are in {path}"

#endregion


def main():
    if sys.platform == "win32":
        try:
            import ctypes
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:
            pass
    root = tk.Tk()
    App(root)
    root.mainloop()


if __name__ == "__main__":
    main()
