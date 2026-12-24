#!/usr/bin/env bash
set -euo pipefail

# Static FFmpeg 9.0.3 CLI for Android arm64-v8a (LGPL-2.1+, 16 KB aligned).
# Built with NDK r28c/API 28 and libmp3lame 3.100 so `-c:a libmp3lame` works
# (required for Music/Downloader MP3 and audio conversion).
# Only depends on Android system libraries (no libc++_shared.so).
URL="${SCRAPIX_FFMPEG_URL:-https://github.com/cielvontheodore/Scrapix/releases/download/ffmpeg-android-9.0.3/libffmpeg.so}"
SHA256="3bbf1db7f65e4ccd56c2144961d89718052c7f3666f88d0bdcd7dbf797d9f677"
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
DEST="$ROOT/app/src/main/jniLibs/arm64-v8a/libffmpeg.so"

mkdir -p "$(dirname "$DEST")"
TMP="$(mktemp)"
trap 'rm -f "$TMP"' EXIT

echo "Downloading Scrapix Android FFmpeg 9.0.3 + libmp3lame (arm64)..."
curl -fsSL "$URL" -o "$TMP"
ACTUAL="$(sha256sum "$TMP" | awk '{print $1}')"
if [ "$ACTUAL" != "$SHA256" ]; then
  echo "Checksum mismatch: expected $SHA256, got $ACTUAL" >&2
  exit 1
fi
if ! grep -aq -- "--enable-libmp3lame" "$TMP"; then
  echo "FFmpeg binary is missing libmp3lame MP3 encoder support." >&2
  exit 1
fi
install -m 0755 "$TMP" "$DEST"
echo "Installed $DEST"
