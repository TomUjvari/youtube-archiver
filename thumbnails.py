#!/usr/bin/env python3
"""Crop solid-color bars from the embedded cover art of MP3/FLAC files.

YouTube music thumbnails are usually square, so YouTube pads them to 16:9
with solid colored bars before embedding them in the downloaded audio file.
This module trims those bars from the cover art already embedded in the file.

Can also be run on its own to fix a folder of existing files:

    python thumbnails.py [folder]

Requires: pip install mutagen pillow numpy
"""
from __future__ import annotations

import io
from pathlib import Path

import numpy as np
from mutagen.flac import FLAC
from mutagen.id3 import ID3, ID3NoHeaderError
from PIL import Image

TOLERANCE = 12  # max per-channel difference for a pixel to count as the bar color
COVERAGE = 0.9  # share of a line's pixels that must match the bar color

AUDIO_SUFFIXES = (".mp3", ".flac")


def solid_lines(arr, axis, bar_color):
    """Boolean mask of the lines along `axis` that belong to a solid bar of
    `bar_color` (column for axis=0, row for axis=1).

    A line counts when most of its pixels are that color. The per-pixel check
    keeps flat stretches inside the artwork from being mistaken for padding,
    and the coverage threshold tolerates JPEG ringing near the bar edge.
    """
    dev = np.abs(arr - bar_color).max(axis=-1)  # (h, w)
    return (dev <= TOLERANCE).mean(axis=axis) >= COVERAGE


def leading_run(mask):
    """Number of consecutive True values from the start."""
    n = 0
    for v in mask:
        if not v:
            break
        n += 1
    return n


def crop_solid_borders(img):
    """Return (cropped_image, changed). Crops solid left/right/top/bottom bars."""
    arr = np.asarray(img.convert("RGB")).astype(int)
    h, w = arr.shape[:2]

    # Already (nearly) square: square artwork is what removing the bars yields,
    # so a second pass over an already cropped cover must not nibble its edges
    if abs(w - h) <= max(2, round(0.01 * max(w, h))):
        return img, False

    left = leading_run(solid_lines(arr, axis=0, bar_color=arr[:, 0].mean(axis=0)))
    right = leading_run(solid_lines(arr[:, ::-1], axis=0, bar_color=arr[:, -1].mean(axis=0)))
    top = leading_run(solid_lines(arr, axis=1, bar_color=arr[0].mean(axis=0)))
    bottom = leading_run(solid_lines(arr[::-1], axis=1, bar_color=arr[-1].mean(axis=0)))

    # Image is entirely solid or nothing to crop
    if left + right >= w or top + bottom >= h:
        return img, False
    if not (left or right or top or bottom):
        return img, False

    return img.crop((left, top, w - right, h - bottom)), True


def encode(img, mime):
    """Return (image bytes, mime type) for a cropped cover image."""
    buf = io.BytesIO()
    if mime and "png" in mime.lower():
        img.save(buf, "PNG")
        return buf.getvalue(), mime
    img.convert("RGB").save(buf, "JPEG", quality=95)
    return buf.getvalue(), "image/jpeg"


def _resize_note(old_size, new_size):
    return f"{old_size[0]}x{old_size[1]} -> {new_size[0]}x{new_size[1]}"


def process_mp3(path):
    """Crop the APIC (ID3v2) pictures of one MP3. Returns a status message."""
    try:
        tags = ID3(path)
    except ID3NoHeaderError:
        return "no tags"
    frames = tags.getall("APIC")
    if not frames:
        return "no cover art"
    notes = []
    for frame in frames:
        img = Image.open(io.BytesIO(frame.data))
        new, changed = crop_solid_borders(img)
        if changed:
            notes.append(_resize_note(img.size, new.size))
            frame.data, frame.mime = encode(new, frame.mime)
    if not notes:
        return "no solid bars"
    # Keep the file's existing ID3v2 version (Windows Explorer cannot read 2.4)
    version = tags.version[1] if tags.version and tags.version[1] in (3, 4) else 4
    tags.save(path, v2_version=version)
    return "cropped " + ", ".join(notes)


def process_flac(path):
    """Crop the PICTURE blocks of one FLAC file. Returns a status message."""
    audio = FLAC(path)
    if not audio.pictures:
        return "no cover art"
    changed_any = False
    notes = []
    pictures = list(audio.pictures)
    for pic in pictures:
        img = Image.open(io.BytesIO(pic.data))
        new, changed = crop_solid_borders(img)
        if changed:
            notes.append(_resize_note(img.size, new.size))
            pic.data, pic.mime = encode(new, pic.mime)
            pic.width, pic.height = new.size
            changed_any = True
    if not changed_any:
        return "no solid bars"
    audio.clear_pictures()
    for pic in pictures:
        audio.add_picture(pic)
    audio.save()
    return "cropped " + ", ".join(notes)


def crop_cover_art(path):
    """Crop solid bars from the cover art embedded in one MP3/FLAC file.

    Returns a short status string suitable for a log. Never raises: one bad
    file should not stop a batch of downloads.
    """
    path = Path(path)
    handler = {".mp3": process_mp3, ".flac": process_flac}.get(path.suffix.lower())
    if handler is None:
        return f"unsupported format {path.suffix or '(none)'}"
    try:
        return handler(path)
    except Exception as e:  # noqa: BLE001
        return f"error: {e}"


def crop_folder(folder):
    """Process every MP3/FLAC file directly inside folder. Returns {name: status}."""
    folder = Path(folder)
    return {
        p.name: crop_cover_art(p)
        for p in sorted(folder.iterdir())
        if p.is_file() and p.suffix.lower() in AUDIO_SUFFIXES
    }


if __name__ == "__main__":
    import sys

    target = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).resolve().parent
    results = crop_folder(target)
    if not results:
        print(f"No MP3/FLAC files found in {target}")
    for name, status in results.items():
        print(f"{name}: {status}")
