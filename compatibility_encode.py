#!/usr/bin/env python3
"""Make editor-compatible copies of downloaded videos.

Many editing suites cannot decode AV1 or VP9 video, nor Opus audio inside MP4.
YouTube serves 4K only as AV1/VP9, so archived videos often fail to import
with "The file has an unsupported compression type".

Drag video files (or folders) onto this script, or onto compatibility_encode.bat,
and it writes a `<name>_compat.mp4` next to each one using only widely supported
codecs (H.264/HEVC video + AAC audio). On Linux/macOS use ./compatibility_encode.sh <files/folders>.

- H.264/HEVC video + AAC audio are already compatible -> the file is skipped.
- H.264/HEVC video with non-AAC audio -> video is stream-copied, audio -> AAC.
- AV1/VP9 (or anything else) -> video transcoded with the GPU encoder if
  available (NVENC / QSV / AMF / VideoToolbox), otherwise libx264/libx265.

The original file is never modified. Requires ffmpeg/ffprobe on PATH.
"""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

VIDEO_EXTENSIONS = {".mp4", ".mkv", ".webm", ".mov", ".m4v", ".avi", ".ts", ".flv", ".wmv"}
MP4_FAMILY = {".mp4", ".m4v", ".mov"}
COMPAT_VIDEO = {"h264", "hevc"}  # codes broadly supported by editing software
SUFFIX = "_compat"

DEFAULT_HEIGHT = None       # no downscale by default
H264_CQ = "19"              # NVENC constant quality (H.264)
HEVC_CQ = "21"              # NVENC constant quality (HEVC)
H264_CRF = "18"             # libx264
HEVC_CRF = "20"             # libx265
AUDIO_BITRATE = "256k"


#region helpers

def run(cmd, capture=True, binary=False):
    return subprocess.run(
        cmd,
        stdout=subprocess.PIPE if capture else None,
        stderr=subprocess.STDOUT if capture else None,
        text=not binary,
        encoding=None if binary else "utf-8",
        errors=None if binary else "replace",
    )


def require_tools():
    missing = [t for t in ("ffmpeg", "ffprobe") if shutil.which(t) is None]
    if missing:
        print(f"ERROR: {', '.join(missing)} not found on PATH. Install ffmpeg first.")
        sys.exit(1)


def available_encoders():
    """Set of ffmpeg encoder names, e.g. {'h264_nvenc', 'libx264', ...}."""
    out = run(["ffmpeg", "-hide_banner", "-encoders"], binary=True).stdout or b""
    names = set()
    for line in out.decode("utf-8", "replace").splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[0].startswith(("V", "A", "S")) and "." in parts[0]:
            names.add(parts[1])
    return names


def probe(path):
    """Return dict with first real video stream, first audio stream, duration."""
    res = run([
        "ffprobe", "-v", "error", "-print_format", "json",
        "-show_format", "-show_streams", str(path),
    ])
    if res.returncode != 0:
        raise RuntimeError(res.stdout.strip() or "ffprobe failed")
    data = json.loads(res.stdout or "{}")

    video = None
    audio = None
    for st in data.get("streams", []):
        if st.get("codec_type") == "video" and not st.get("disposition", {}).get("attached_pic"):
            video = video or st
        elif st.get("codec_type") == "audio":
            audio = audio or st
    if video is None:
        raise RuntimeError("no video stream found")

    return {
        "video": video,
        "audio": audio,
        "duration": float(data.get("format", {}).get("duration") or 0),
    }


def is_hdr(video_stream):
    return video_stream.get("color_transfer") in ("smpte2084", "arib-std-b67")


def is_10bit(video_stream):
    return "10" in (video_stream.get("pix_fmt") or "")


def choose_codec(video_stream, preference):
    if preference in ("h264", "hevc"):
        return preference
    # auto: HEVC above 1080p (smaller, widely supported, GPU decoded), H.264 otherwise
    height = int(video_stream.get("height") or 0)
    return "hevc" if height > 1080 else "h264"


def pick_encoder(kind, encoders, no_hw):
    """Return (encoder_name, extra_args, is_hw) for 'h264' or 'hevc'."""
    hw_priority = {
        "win32": ["nvenc", "qsv", "amf"],
        "darwin": ["videotoolbox", "nvenc"],
    }.get(sys.platform, ["nvenc", "qsv", "amf", "videotoolbox"])
    sw = {"h264": "libx264", "hevc": "libx265"}

    if not no_hw:
        for suffix in hw_priority:
            enc = f"{kind}_{suffix}"
            if enc not in encoders:
                continue
            cq = H264_CQ if kind == "h264" else HEVC_CQ
            if suffix == "nvenc":
                extra = ["-preset", "p5", "-rc", "vbr", "-cq", cq, "-b:v", "0"]
            elif suffix == "qsv":
                extra = ["-preset", "medium", "-global_quality", cq]
            elif suffix == "amf":
                q = "22" if cq == H264_CQ else "24"
                extra = ["-quality", "quality", "-rc", "cqp", "-qp_i", q, "-qp_p", q]
            else:  # videotoolbox (macOS hardware encoder)
                extra = ["-q:v", "60"]
                if kind == "hevc":
                    # hvc1 tag is what QuickTime / macOS editors expect
                    extra += ["-tag:v", "hvc1"]
            return enc, extra, True

    if sw[kind] not in encoders:
        raise RuntimeError(f"no {kind} encoder available in this ffmpeg build")
    crf = H264_CRF if kind == "h264" else HEVC_CRF
    return sw[kind], ["-preset", "medium", "-crf", crf], False


def run_ffmpeg_with_progress(cmd, duration, label):
    """Run ffmpeg with -progress on stdout and print a single-line progress."""
    full = cmd + ["-progress", "pipe:1", "-nostats"]
    proc = subprocess.Popen(
        full, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
        encoding="utf-8", errors="replace", bufsize=1,
    )
    last_line = ""
    shown = -1
    for line in proc.stdout:
        line = line.strip()
        if not line:
            continue
        if "=" not in line:
            last_line = line
            continue
        key, _, value = line.partition("=")
        if key == "out_time_us" and duration > 0:
            try:
                pct = min(100, int(int(value) / 1_000_000 / duration * 100))
            except ValueError:
                continue
            if pct != shown:
                shown = pct
                sys.stdout.write(f"\r      {label}: {pct:3d}%")
                sys.stdout.flush()
        elif key == "progress" and value == "end":
            break
        elif key != "out_time_us":
            last_line = line
    proc.stdout.close()
    code = proc.wait()
    if shown >= 0:
        sys.stdout.write("\r" + " " * 40 + "\r")
    if code != 0:
        raise RuntimeError(f"ffmpeg failed with exit code {code}")
    return code


#endregion


def convert_file(path, args, encoders):
    """Convert one file. Returns one of 'converted', 'copied', 'skipped', 'failed'."""
    path = path.resolve()
    out = path.with_name(path.stem + SUFFIX + ".mp4")

    try:
        info = probe(path)
    except Exception as exc:
        print(f"  [FAIL] {path.name}: {exc}")
        return "failed"

    video = info["video"]
    audio = info["audio"]
    vcodec = (video.get("codec_name") or "?").lower()
    acodec = (audio.get("codec_name") or "").lower() if audio else ""
    height = int(video.get("height") or 0)
    width = int(video.get("width") or 0)
    fps = video.get("avg_frame_rate") or "?"
    hdr = is_hdr(video)
    ten_bit = is_10bit(video)

    print(f"[i] {path.name}")
    print(f"      source: {vcodec} {width}x{height} {fps} fps, audio={acodec or 'none'}"
          + (", HDR" if hdr else "") + (", 10-bit" if ten_bit else ""))

    # Already a widely supported combination in a supported container?
    if vcodec in COMPAT_VIDEO and acodec in ("", "aac") and path.suffix.lower() in MP4_FAMILY:
        print("      already in a compatible format -> skipped")
        return "skipped"

    if out.exists() and not args.force:
        print(f"      {out.name} already exists -> skipped (use --force to rebuild)")
        return "skipped"

    encode_video = vcodec not in COMPAT_VIDEO
    encode_audio = bool(audio) and acodec != "aac"

    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
           "-i", str(path), "-map", "0:v:0", "-map", "0:a:0?", "-sn", "-dn"]

    warnings = []
    if encode_video:
        kind = choose_codec(video, args.codec)
        encoder, extra, is_hw = pick_encoder(kind, encoders, args.no_hw)
        cmd += ["-c:v", encoder] + extra

        # Pixel format / bit depth
        if ten_bit or hdr:
            if kind == "hevc":
                cmd += ["-profile:v", "main10", "-pix_fmt", "p010le" if is_hw else "yuv420p10le"]
            else:
                cmd += ["-profile:v", "high", "-pix_fmt", "yuv420p"]
                warnings.append("10-bit/HDR source encoded to 8-bit H.264")
        else:
            cmd += ["-pix_fmt", "yuv420p"]

        if hdr:
            # Keep HDR signalling with HEVC; H.264 output will look flat.
            if kind == "hevc":
                cmd += ["-color_primaries", video.get("color_primaries", "bt2020"),
                        "-color_trc", video.get("color_transfer", "smpte2084"),
                        "-colorspace", video.get("color_space", "bt2020nc")]
                warnings.append("HDR source kept as HDR HEVC (no tone-mapping)")
            else:
                warnings.append("HDR source -> SDR H.264; colours will look washed out")

        if args.height:
            target = args.height
            if height > target:
                cmd += ["-vf", f"scale=-2:{target}:flags=lanczos"]
            else:
                warnings.append(f"--height {target} ignored (source is {height}p)")

        action = f"transcode video -> {encoder}"
    else:
        cmd += ["-c:v", "copy"]
        action = "copy video stream"

    if encode_audio:
        cmd += ["-c:a", "aac", "-b:a", AUDIO_BITRATE]
        action += f", audio {acodec} -> aac"
    elif audio:
        cmd += ["-c:a", "copy"]
    else:
        action += ", no audio"

    cmd += ["-movflags", "+faststart", str(out)]

    print(f"      {action}")

    if not encode_video:
        res = run(cmd)
        if res.returncode != 0:
            print(f"  [FAIL] {path.name}: {res.stdout.strip()}")
            return "failed"
    else:
        try:
            # -progress reports out_time_us, compared against the source duration.
            run_ffmpeg_with_progress(cmd, info["duration"], "converting")
        except Exception as exc:
            print(f"  [FAIL] {path.name}: {exc}")
            if out.exists():
                out.unlink(missing_ok=True)
            return "failed"

    for w in warnings:
        print(f"      note: {w}")

    if not out.exists() or out.stat().st_size == 0:
        print(f"  [FAIL] {path.name}: no output produced")
        return "failed"

    size_mb = out.stat().st_size / 1_048_576
    print(f"      -> {out.name} ({size_mb:.0f} MB)")
    return "copied" if not encode_video else "converted"


def collect_inputs(paths):
    files = []
    for raw in paths:
        p = Path(raw)
        if p.is_dir():
            files += [q for q in sorted(p.rglob("*")) if q.is_file()
                      and q.suffix.lower() in VIDEO_EXTENSIONS
                      and not q.stem.endswith(SUFFIX)
                      and not q.name.endswith(".live_chat.json")]
        elif p.is_file():
            files.append(p)
        else:
            print(f"[!] not found: {p}")
    # De-duplicate, keep order
    seen = set()
    unique = []
    for f in files:
        key = str(f.resolve())
        if key not in seen:
            seen.add(key)
            unique.append(f)
    return unique


def parse_args(argv):
    import argparse
    parser = argparse.ArgumentParser(
        description="Convert videos to editor-compatible MP4s (H.264/HEVC + AAC).",
    )
    parser.add_argument("paths", nargs="*", help="video files and/or folders (or drag and drop onto this script)")
    parser.add_argument("--codec", choices=["auto", "h264", "hevc"], default="auto",
                        help="video codec for transcodes (default: auto = HEVC above 1080p, else H.264)")
    parser.add_argument("--height", type=int, default=DEFAULT_HEIGHT,
                        help="downscale output to at most this height (e.g. 1080)")
    parser.add_argument("--no-hw", action="store_true",
                        help="use software encoders (libx264/libx265) instead of GPU encoders")
    parser.add_argument("--force", action="store_true",
                        help="rebuild even if the output file already exists")
    return parser.parse_args(argv)


def main(argv=None):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

    args = parse_args(argv if argv is not None else sys.argv[1:])
    if not args.paths:
        print(__doc__)
        print("Usage: python compatibility_encode.py <video files or folders>")
        try:
            input("Press Enter to exit...")
        except EOFError:
            pass
        return 1

    require_tools()
    encoders = available_encoders()
    files = collect_inputs(args.paths)
    if not files:
        print("No video files found in the given paths.")
        return 1

    counts = {"converted": 0, "copied": 0, "skipped": 0, "failed": 0}
    for i, f in enumerate(files, 1):
        print(f"\n=== ({i}/{len(files)}) ===")
        result = convert_file(f, args, encoders)
        counts[result] += 1

    print("\nDone. " + ", ".join(f"{k}: {v}" for k, v in counts.items()))
    return 0 if counts["failed"] == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
