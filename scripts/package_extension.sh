#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
EXT_DIR="$ROOT_DIR/extension"
OUT_DIR="$ROOT_DIR/frontend/public/downloads"
OUT_ZIP="$OUT_DIR/aema-copilot-extension-v2.1.0.zip"

mkdir -p "$OUT_DIR"
rm -f "$OUT_ZIP"

cd "$EXT_DIR"
zip -r "$OUT_ZIP" \
  manifest.json \
  sidepanel.html \
  sidepanel.js \
  popup.html \
  popup.js \
  background.js \
  content.js \
  icons

echo "Packaged extension to $OUT_ZIP"
