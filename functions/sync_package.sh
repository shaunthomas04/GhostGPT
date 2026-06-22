#!/usr/bin/env bash
# Vendor the ghostgpt package into the functions directory before deploy.
#
# Cloud Build only uploads the functions source directory, so the sibling
# `ghostgpt` package isn't available unless we copy it in next to main.py.
# Run automatically via the firebase.json `predeploy` hook; safe to run by hand.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SRC="$(cd "$SCRIPT_DIR/.." && pwd)/ghostgpt"
DEST="$SCRIPT_DIR/ghostgpt"

if [[ ! -d "$SRC" ]]; then
  echo "error: source package not found at $SRC" >&2
  exit 1
fi

echo "Vendoring ghostgpt -> $DEST"
rm -rf "$DEST"
rsync -a \
  --exclude '__pycache__' \
  --exclude '*.pyc' \
  --exclude '.pytest_cache' \
  "$SRC/" "$DEST/"

echo "Done."
