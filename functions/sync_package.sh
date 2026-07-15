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

# Refresh the manifest cache seed from this machine's parsed-manifest cache, so
# a function cold start reads it locally instead of re-downloading Bungie's raw
# tables (~150 MB). The cache files are named by manifest version and the
# runtime version-checks them, so a stale seed only means a re-download — never
# stale data. Only the cache families the current code reads are shipped.
CACHE="$HOME/.ghostgpt/manifest"
SEED="$SCRIPT_DIR/manifest_seed"
if [[ -d "$CACHE" ]]; then
  mkdir -p "$SEED"
  rm -f "$SEED"/*.json
  for pattern in 'items3-*.json' 'activitymodes4-*.json' 'modifierdefs-*.json' 'equipsets2-*.json'; do
    cp -f "$CACHE"/$pattern "$SEED"/ 2>/dev/null || true
  done
  echo "Manifest seed refreshed ($(ls -1 "$SEED" | wc -l) files)."
fi

echo "Done."
