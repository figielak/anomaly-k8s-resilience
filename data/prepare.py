"""Prepare the CIC-IoT2023 fragment: merge, check, split 80/20 (stratified), describe.

Reads the files listed in data/manifest.txt from data/ciciot2023/raw/ and writes:
  data/ciciot2023/train.csv, data/ciciot2023/test.csv   (not committed)
  data/stats.json                                       (committed: evidence for the report)

Rows with NaN/Inf in any feature are dropped (an autoencoder cannot train on them) and
counted. Duplicates are only counted, not removed. Feature statistics are computed on the
training split only; overall min/max (train + test) is given as input for validation ranges.

Usage: python data/prepare.py [--seed 42] [--test-size 0.2]
"""

from __future__ import annotations

import argparse
import hashlib
import json
import platform
import time
from pathlib import Path

import numpy as np
import pandas as pd

DATA_DIR = Path(__file__).resolve().parent
RAW_DIR = DATA_DIR / "ciciot2023" / "raw"
OUT_DIR = DATA_DIR / "ciciot2023"
MANIFEST = DATA_DIR / "manifest.txt"
STATS = DATA_DIR / "stats.json"
LABEL = "Label"
QUANTILES = {"p01": 0.01, "p50": 0.50, "p99": 0.99}


def read_manifest() -> tuple[str, list[dict]]:
    revision, files = "", []
    for line in MANIFEST.read_text().splitlines():
        line = line.strip()
        if line.startswith("# revision:"):
            revision = line.split(":", 1)[1].strip()
        elif line and not line.startswith("#"):
            sha, size, name = line.split()
            files.append({"name": name, "sha256": sha, "size": int(size)})
    return revision, files


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def load(files: list[dict]) -> tuple[pd.DataFrame, list[str]]:
    frames, header = [], None
    for f in files:
        path = RAW_DIR / f["name"]
        cols = list(pd.read_csv(path, nrows=0).columns)
        if header is None:
            header = cols
        elif cols != header:
            raise SystemExit(f"{f['name']}: header differs from {files[0]['name']}")
        features = [c for c in cols if c != LABEL]
        df = pd.read_csv(path, dtype={c: "float64" for c in features})
        print(f"read {f['name']}: {len(df):,} rows")
        frames.append(df)
    df = pd.concat(frames, ignore_index=True)
    df[LABEL] = df[LABEL].astype("category")
    return df, [c for c in header if c != LABEL]


def find_benign(labels: list[str], override: str | None) -> str:
    if override:
        if override not in labels:
            raise SystemExit(f"--benign-label {override!r} not in labels: {labels}")
        return override
    hits = [lab for lab in labels if "BENIGN" in lab.upper()]
    if len(hits) != 1:
        raise SystemExit(
            f"cannot identify the benign label (candidates: {hits}); use --benign-label"
        )
    return hits[0]


def stratified_split(labels: pd.Series, test_size: float, seed: int) -> np.ndarray:
    """Return a boolean mask: True = test. Each class is split separately."""
    rng = np.random.default_rng(seed)
    is_test = np.zeros(len(labels), dtype=bool)
    codes = labels.cat.codes.to_numpy()
    for code in np.unique(codes):
        idx = np.flatnonzero(codes == code)
        rng.shuffle(idx)
        n_test = round(len(idx) * test_size)
        is_test[idx[:n_test]] = True
    return is_test


def describe(x: pd.DataFrame) -> dict:
    q = x.quantile(list(QUANTILES.values()))
    out = {}
    for c in x.columns:
        out[c] = {
            "min": float(x[c].min()),
            **{k: float(q.loc[v, c]) for k, v in QUANTILES.items()},
            "max": float(x[c].max()),
            "mean": float(x[c].mean()),
            "std": float(x[c].std()),
        }
    return out


def main() -> None:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--test-size", type=float, default=0.2)
    ap.add_argument("--benign-label", default=None, help="override automatic detection")
    args = ap.parse_args()

    t0 = time.perf_counter()
    revision, files = read_manifest()
    df, features = load(files)
    t_read = time.perf_counter() - t0
    rows_raw = len(df)

    finite = np.isfinite(df[features].to_numpy())
    nonfinite_per_feature = {
        c: int((~finite[:, i]).sum())
        for i, c in enumerate(features)
        if (~finite[:, i]).any()
    }
    df = df[finite.all(axis=1)].reset_index(drop=True)
    df[LABEL] = df[LABEL].cat.remove_unused_categories()
    duplicates = int(df.duplicated().sum())

    labels = sorted(df[LABEL].cat.categories)
    benign = find_benign(labels, args.benign_label)
    is_test = stratified_split(df[LABEL], args.test_size, args.seed)
    train, test = df[~is_test], df[is_test]

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    t1 = time.perf_counter()
    outputs = {}
    for name, part in (("train.csv", train), ("test.csv", test)):
        path = OUT_DIR / name
        part.to_csv(path, index=False)
        outputs[name] = {
            "rows": len(part),
            "bytes": path.stat().st_size,
            "sha256": sha256(path),
        }
    t_write = time.perf_counter() - t1

    train_benign = train.loc[train[LABEL] == benign, features]
    counts = pd.DataFrame(
        {
            "all": df[LABEL].value_counts(),
            "train": train[LABEL].value_counts(),
            "test": test[LABEL].value_counts(),
        }
    ).sort_values("all", ascending=False)

    stats = {
        "dataset": "CIC-IoT2023",
        "source": {
            "mirror": "huggingface.co/datasets/bencorn/CIC-IoT-2023",
            "folder": "CSV/MERGED_CSV",
            "revision": revision,
            "files": files,
        },
        "split": {
            "method": "stratified by Label",
            "test_size": args.test_size,
            "seed": args.seed,
        },
        "rows": {
            "raw": rows_raw,
            "dropped_nonfinite": rows_raw - len(df),
            "kept": len(df),
            "duplicates_kept": duplicates,
            "train": len(train),
            "test": len(test),
        },
        "nonfinite_per_feature": nonfinite_per_feature,
        "benign_label": benign,
        "benign_share": float((df[LABEL] == benign).mean()),
        "n_features": len(features),
        "features": features,
        "label_counts": {
            lab: {k: int(v) for k, v in row.items()} for lab, row in counts.iterrows()
        },
        "constant_in_train_benign": [c for c in features if train_benign[c].std() == 0],
        "feature_stats_train_benign": describe(train_benign),
        "feature_stats_train_all": describe(train[features]),
        "feature_range_all": {
            c: [float(df[c].min()), float(df[c].max())] for c in features
        },
        "outputs": outputs,
        "timing_s": {
            "read": round(t_read, 1),
            "write": round(t_write, 1),
            "total": round(time.perf_counter() - t0, 1),
        },
        "env": {
            "python": platform.python_version(),
            "numpy": np.__version__,
            "pandas": pd.__version__,
        },
    }
    STATS.write_text(json.dumps(stats, indent=2) + "\n")

    print(
        f"\nrows: {rows_raw:,} raw, {rows_raw - len(df):,} dropped (NaN/Inf), "
        f"{duplicates:,} duplicates kept; train {len(train):,}, test {len(test):,}"
    )
    print(
        f"features: {len(features)}; benign label: {benign!r} "
        f"({stats['benign_share']:.2%}, train {int(counts.loc[benign, 'train']):,})"
    )
    print(f"constant in benign train: {stats['constant_in_train_benign']}")
    print(f"\n{'label':<28}{'all':>12}{'train':>12}{'test':>10}")
    for lab, row in counts.iterrows():
        print(f"{lab:<28}{row['all']:>12,}{row['train']:>12,}{row['test']:>10,}")
    print(
        f"\nwritten: {', '.join(outputs)} -> {OUT_DIR}, {STATS.name}; {stats['timing_s']}"
    )


if __name__ == "__main__":
    main()
