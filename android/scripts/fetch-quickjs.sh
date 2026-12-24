#!/usr/bin/env bash
set -euo pipefail

# QuickJS-ng 0.19.0 CLI for Android arm64-v8a (16 KB aligned).
# Used by yt-dlp EJS to solve YouTube JS challenges on Android.
URL="${SCRAPIX_QUICKJS_URL:-https://github.com/cielvontheodore/Scrapix/releases/download/quickjs-android-0.19.0/libquickjs.so}"
SHA256="a03884e2ec6cbbd3aac64b46c3d617f6586210f9fa8fc594447906085a08e9e7"
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
DEST="$ROOT/app/src/main/jniLibs/arm64-v8a/libquickjs.so"

mkdir -p "$(dirname "$DEST")"
TMP="$(mktemp)"
trap 'rm -f "$TMP"' EXIT

echo "Downloading Scrapix Android QuickJS-ng 0.19.0 (arm64)..."
curl -fsSL "$URL" -o "$TMP"
ACTUAL="$(sha256sum "$TMP" | awk '{print $1}')"
if [ "$ACTUAL" != "$SHA256" ]; then
  echo "Checksum mismatch: expected $SHA256, got $ACTUAL" >&2
  exit 1
fi
if ! grep -aq "QuickJS-ng version" "$TMP"; then
  echo "QuickJS binary does not look valid." >&2
  exit 1
fi
install -m 0755 "$TMP" "$DEST"
echo "Installed $DEST"
