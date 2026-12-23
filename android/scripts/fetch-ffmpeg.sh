#!/usr/bin/env bash
set -euo pipefail

# Static FFmpeg 9.0 CLI for Android arm64-v8a (LGPL-2.1 build, 16 KB aligned).
# Only depends on Android system libraries (no libc++_shared.so).
URL="${SCRAPIX_FFMPEG_URL:-https://raw.githubusercontent.com/hzw1199/Android-FFmpeg-Prebuilt/90231cc0105aef4f76926b911535f5eb73511b86/ffmpeg-9.0/bin/ffmpeg}"
SHA256="9085507b0dc32643b4d6d084a7e7d3469ef17907a7ba15c22d3997ed09c932aa"
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
DEST="$ROOT/app/src/main/jniLibs/arm64-v8a/libffmpeg.so"

mkdir -p "$(dirname "$DEST")"
TMP="$(mktemp)"
trap 'rm -f "$TMP"' EXIT

echo "Downloading Scrapix Android FFmpeg 9.0 (arm64)..."
curl -fsSL "$URL" -o "$TMP"
ACTUAL="$(sha256sum "$TMP" | awk '{print $1}')"
if [ "$ACTUAL" != "$SHA256" ]; then
  echo "Checksum mismatch: expected $SHA256, got $ACTUAL" >&2
  exit 1
fi
install -m 0755 "$TMP" "$DEST"
echo "Installed $DEST"
