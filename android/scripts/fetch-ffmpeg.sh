#!/usr/bin/env bash
set -euo pipefail

VERSION="${FFMPEGBIN_VERSION:-9.1}"
URL="https://github.com/Tyrrrz/FFmpegBin/releases/download/${VERSION}/ffmpeg-android-arm64.zip"
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
DEST="$ROOT/app/src/main/jniLibs/arm64-v8a/libffmpeg.so"

mkdir -p "$(dirname "$DEST")"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

echo "Downloading FFmpegBin ${VERSION} (android arm64)..."
curl -fsSL "$URL" -o "$TMP/ffmpeg.zip"
unzip -q "$TMP/ffmpeg.zip" -d "$TMP"
install -m 0755 "$TMP/ffmpeg" "$DEST"
echo "Installed $DEST"
