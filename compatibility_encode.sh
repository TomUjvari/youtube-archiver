#!/usr/bin/env sh
# Convert videos (passed as arguments) into editor-compatible copies on Linux / macOS.
# Example: ./compatibility_encode.sh video.mp4 folder/
cd "$(dirname "$0")" || exit 1
if command -v python3 >/dev/null 2>&1; then
    exec python3 compatibility_encode.py "$@"
else
    exec python compatibility_encode.py "$@"
fi
