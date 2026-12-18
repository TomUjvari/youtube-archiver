#!/usr/bin/env sh
# Launch the YouTube Archiver GUI on Linux / macOS.
cd "$(dirname "$0")" || exit 1
if command -v python3 >/dev/null 2>&1; then
    exec python3 gui.py "$@"
else
    exec python gui.py "$@"
fi
