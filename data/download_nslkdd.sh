#!/usr/bin/env bash
# Downloads NSL-KDD (KDDTrain+, KDDTest+) into the data/ directory.
# Official source: https://www.unb.ca/cic/datasets/nsl.html (behind a form),
# so we use a widely used GitHub mirror and verify row counts afterwards.
set -euo pipefail

DIR="$(cd "$(dirname "$0")" && pwd)"
BASE="https://raw.githubusercontent.com/defcom17/NSL_KDD/master"

for f in "KDDTrain+.txt" "KDDTest+.txt"; do
  if [[ -f "$DIR/$f" ]]; then
    echo "already present: $f"
    continue
  fi
  echo "downloading: $f"
  curl -fsSL "$BASE/${f//+/%2B}" -o "$DIR/$f.part"
  mv "$DIR/$f.part" "$DIR/$f"   # atomic: no half-downloaded file left on failure
done

wc -l "$DIR"/KDD*.txt
sha256sum "$DIR"/KDD*.txt
