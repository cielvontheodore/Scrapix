#!/usr/bin/env bash
set -euo pipefail

# Scrapix FM Rust 0.1.2 CLI for Android arm64-v8a (16 KB aligned).
# Read-only scan engine: list/search/duplicates/large/info/stats (JSON).
URL="${SCRAPIX_RUSTFM_URL:-https://github.com/cielvontheodore/Scrapix/releases/download/rustfm-android-0.1.2/libscrapix_fm.so}"
SHA256="015db3cf5f8aedaa3e308b73c2738bad1d9c211faa22a31820ddbf8d43ee52b4"
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
DEST="$ROOT/app/src/main/jniLibs/arm64-v8a/libscrapix_fm.so"

mkdir -p "$(dirname "$DEST")"
TMP="$(mktemp)"
trap 'rm -f "$TMP"' EXIT

echo "Downloading Scrapix FM Rust 0.1.2 (arm64)..."
curl -fsSL "$URL" -o "$TMP"
ACTUAL="$(sha256sum "$TMP" | awk '{print $1}')"
if [ "$ACTUAL" != "$SHA256" ]; then
  echo "Checksum mismatch: expected $SHA256, got $ACTUAL" >&2
  exit 1
fi
install -m 0755 "$TMP" "$DEST"
echo "Installed $DEST"
