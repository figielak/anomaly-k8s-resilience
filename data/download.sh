#!/usr/bin/env bash
# Downloads the CIC-IoT2023 fragment listed in data/manifest.txt into data/ciciot2023/raw/
# and verifies every file against its SHA-256 sum.
# The official download (https://www.unb.ca/cic/datasets/iotdataset-2023.html) is behind a
# form, so we use the Hugging Face mirror bencorn/CIC-IoT-2023 pinned to one revision.
set -euo pipefail

DIR="$(cd "$(dirname "$0")" && pwd)"
MANIFEST="$DIR/manifest.txt"
OUT="$DIR/ciciot2023/raw"
REV="$(sed -n 's/^# revision: *//p' "$MANIFEST")"
BASE="https://huggingface.co/datasets/bencorn/CIC-IoT-2023/resolve/$REV/CSV/MERGED_CSV"

mkdir -p "$OUT"

grep -v '^\s*#' "$MANIFEST" | grep -v '^\s*$' | while read -r _sha size name; do
  if [[ -f "$OUT/$name" && "$(stat -c %s "$OUT/$name")" == "$size" ]]; then
    echo "already present: $name"
    continue
  fi
  echo "downloading: $name ($((size / 1024 / 1024)) MiB)"
  curl -fL --retry 3 --progress-bar "$BASE/$name" -o "$OUT/$name.part"
  mv "$OUT/$name.part" "$OUT/$name"   # atomic: no half-downloaded file left on failure
done

echo "verifying SHA-256:"
grep -v '^\s*#' "$MANIFEST" | grep -v '^\s*$' | awk '{print $1 "  " $3}' \
  | (cd "$OUT" && sha256sum -c -)
