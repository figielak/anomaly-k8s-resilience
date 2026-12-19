"""Train the autoencoder on BENIGN CIC-IoT2023 traffic and write a model snapshot.

The model is only the test payload of the project: fixed hyperparameters, fixed seed,
no tuning. Input: data/ciciot2023/{train,test}.csv from data/prepare.py (80/20 split).

    BENIGN rows of train.csv -> fit part (scaling + training) and val part (threshold)
    test.csv (20%, all classes) -> metrics written to meta.json

Output: <out>/<version>/ (see model/snapshot.py). Run from the repo root:
    python -m model.train [--version ae-v1] [--epochs 20] [--threads 2]
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import time
from datetime import UTC, datetime
from pathlib import Path

import numpy as np
import pandas as pd
import torch
from sklearn.metrics import precision_recall_fscore_support, roc_auc_score
from torch import nn

from model import ae, preprocess, snapshot

ROOT = Path(__file__).resolve().parent.parent
LABEL = "Label"


def train_ae(
    x_fit: np.ndarray,
    x_val: np.ndarray,
    layers: list[int],
    *,
    epochs: int,
    batch_size: int,
    lr: float,
    seed: int,
) -> tuple[ae.AE, list[dict]]:
    """Plain MSE training with Adam; returns the model and the loss curve per epoch."""
    torch.manual_seed(seed)
    model = ae.AE(layers)
    opt = torch.optim.Adam(model.parameters(), lr=lr)
    loss_fn = nn.MSELoss()
    gen = torch.Generator().manual_seed(seed)
    t_fit, t_val = torch.from_numpy(x_fit), torch.from_numpy(x_val)
    curve = []
    for epoch in range(1, epochs + 1):
        model.train()
        perm = torch.randperm(len(t_fit), generator=gen)
        total = 0.0
        for i in range(0, len(perm), batch_size):
            xb = t_fit[perm[i : i + batch_size]]
            opt.zero_grad()
            loss = loss_fn(model(xb), xb)
            loss.backward()
            opt.step()
            total += loss.item() * len(xb)
        model.eval()
        with torch.no_grad():
            val = loss_fn(model(t_val), t_val).item()
        curve.append(
            {"epoch": epoch, "train_loss": total / len(t_fit), "val_loss": val}
        )
    return model, curve


def metrics_at(y: np.ndarray, s: np.ndarray, thr: float) -> dict:
    pred = s > thr
    p, r, f1, _ = precision_recall_fscore_support(
        y, pred, average="binary", zero_division=0
    )
    return {
        "threshold": float(thr),
        "precision": float(p),
        "recall": float(r),
        "f1": float(f1),
        "fpr": float(pred[y == 0].mean()),
    }


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--data-dir", type=Path, default=ROOT / "data" / "ciciot2023")
    ap.add_argument("--stats", type=Path, default=ROOT / "data" / "stats.json")
    ap.add_argument("--out", type=Path, default=ROOT / "model" / "snapshots")
    ap.add_argument("--version", default="ae-v1")
    ap.add_argument("--epochs", type=int, default=20)
    ap.add_argument("--batch-size", type=int, default=256)
    ap.add_argument("--lr", type=float, default=1e-3)
    ap.add_argument(
        "--val-frac", type=float, default=0.2, help="part of BENIGN train for threshold"
    )
    ap.add_argument(
        "--percentile", type=float, default=99.0, help="threshold percentile"
    )
    ap.add_argument("--canary-size", type=int, default=256)
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument(
        "--threads", type=int, default=int(os.getenv("TORCH_NUM_THREADS", "2"))
    )
    return ap


def run(args: argparse.Namespace) -> dict:
    """Train, write the snapshot <out>/<version>/ and return a summary.

    Used by the CLI (main) and by the service in container A (TRAIN_ON_START=1):
        run(build_parser().parse_args(["--out", "/tmp/x", "--version", "ae-v2"]))
    """
    torch.set_num_threads(args.threads)
    torch.use_deterministic_algorithms(True)
    t_start = time.perf_counter()

    # --- data: must be exactly the split described in data/stats.json -------------
    t0 = time.perf_counter()
    stats = json.loads(args.stats.read_text())
    for name in ("train.csv", "test.csv"):
        if sha256(args.data_dir / name) != stats["outputs"][name]["sha256"]:
            raise RuntimeError(
                f"{name} differs from data/stats.json - rerun data/prepare.py"
            )
    features, benign = stats["features"], stats["benign_label"]
    # Only BENIGN rows of train.csv are used (about 2% of it): read in chunks and keep
    # those, so peak memory does not depend on the size of the whole training split.
    cols = [*features, LABEL]
    chunks = pd.read_csv(args.data_dir / "train.csv", usecols=cols, chunksize=200_000)
    x_benign = np.concatenate(
        [c.loc[c[LABEL] == benign, features].to_numpy(np.float64) for c in chunks]
    )
    test = pd.read_csv(args.data_dir / "test.csv", usecols=cols)
    x_test = test[features].to_numpy(np.float64)
    y_test = (test[LABEL] != benign).to_numpy(int)
    t_data = time.perf_counter() - t0

    rng = np.random.default_rng(args.seed)
    perm = rng.permutation(len(x_benign))
    n_val = round(len(x_benign) * args.val_frac)
    raw_val, raw_fit = x_benign[perm[:n_val]], x_benign[perm[n_val:]]

    params = preprocess.fit(raw_fit, features)
    x_fit, x_val = (
        preprocess.transform(raw_fit, params),
        preprocess.transform(raw_val, params),
    )
    a = ae.arch(len(features))
    print(
        f"features={len(features)} fit={len(x_fit)} val={len(x_val)} test={len(x_test)} "
        f"(attack {y_test.sum()}); log1p on {len(params['log1p'])}; "
        f"constant: {params['constant_in_fit']}; threads={args.threads}"
    )

    # --- training -------------------------------------------------------------------
    t0 = time.perf_counter()
    model, curve = train_ae(
        x_fit,
        x_val,
        a["layers"],
        epochs=args.epochs,
        batch_size=args.batch_size,
        lr=args.lr,
        seed=args.seed,
    )
    t_train = time.perf_counter() - t0
    for c in curve[:: max(1, len(curve) // 5)] + [curve[-1]]:
        print(
            f"  epoch {c['epoch']:>3}  train {c['train_loss']:.6f}  val {c['val_loss']:.6f}"
        )

    # --- threshold and evaluation on the 20% test split -----------------------------
    s_val = ae.scores(model, x_val)
    pct = {p: float(np.percentile(s_val, p)) for p in (95.0, 99.0, 99.9)}
    thr = float(np.percentile(s_val, args.percentile))
    t0 = time.perf_counter()
    s_test = ae.scores(model, preprocess.transform(x_test, params))
    t_eval = time.perf_counter() - t0
    at_thr = metrics_at(y_test, s_test, thr)
    labels = test[LABEL].to_numpy()
    recall_per_label = {
        lab: float((s_test[labels == lab] > thr).mean()) for lab in sorted(set(labels))
    }

    # --- snapshot -------------------------------------------------------------------
    # Canary candidates: half benign (val), half attacks (test), so both decisions are checked.
    x_attack = x_test[y_test == 1]
    k = 2 * args.canary_size
    candidates = np.concatenate(
        [
            raw_val[rng.choice(len(raw_val), k, replace=False)],
            x_attack[rng.choice(len(x_attack), k, replace=False)],
        ]
    )
    canary = snapshot.make_canary(
        model, params, thr, candidates, args.canary_size, args.seed
    )
    meta = {
        "version": args.version,
        "created_utc": datetime.now(UTC).isoformat(timespec="seconds"),
        "arch": a,
        "data": {
            "dataset": "CIC-IoT2023",
            "source": stats["source"]["mirror"],
            "revision": stats["source"]["revision"],
            "files": [f["name"] for f in stats["source"]["files"]],
            "train_csv_sha256": stats["outputs"]["train.csv"]["sha256"],
            "test_csv_sha256": stats["outputs"]["test.csv"]["sha256"],
            "benign_label": benign,
        },
        "split": {
            "train_test": stats["split"],
            "val_frac_of_benign_train": args.val_frac,
            "seed": args.seed,
            "rows": {
                "fit": len(x_fit),
                "val": len(x_val),
                "test": len(x_test),
                "test_attack": int(y_test.sum()),
            },
        },
        "training": {
            "optimizer": "Adam",
            "loss": "MSE",
            "epochs": args.epochs,
            "batch_size": args.batch_size,
            "lr": args.lr,
            "threads": args.threads,
            "seconds": round(t_train, 2),
            "curve": curve,
        },
        "threshold": {"percentile": args.percentile, "value": thr},
        "metrics_test": {
            "roc_auc": float(roc_auc_score(y_test, s_test)),
            "at_threshold": at_thr,
            "at_p95": metrics_at(y_test, s_test, pct[95.0]),
            "recall_per_label": recall_per_label,
            "eval_seconds": round(t_eval, 2),
        },
        "env": {
            "python_version": platform.python_version(),
            "torch_version": torch.__version__,
            "numpy_version": np.__version__,
            "torch_num_threads": args.threads,
            "machine": platform.machine(),
        },
    }
    threshold = {
        "value": thr,
        "percentile": args.percentile,
        "score": "mean squared reconstruction error over scaled features",
        "fitted_on": f"BENIGN validation part of train.csv (n={len(x_val)}, seed={args.seed})",
        "percentiles": {f"p{p:g}": v for p, v in pct.items()},
    }
    sizes = snapshot.save(
        args.out / args.version,
        state_dict=model.state_dict(),
        params=params,
        threshold=threshold,
        canary=canary,
        meta=meta,
    )

    # --- the snapshot must load back and give the same results ----------------------
    snap = snapshot.load(args.out / args.version)
    same = np.array_equal(snap.score(x_test), s_test)

    m = meta["metrics_test"]
    print(f"\nthreshold p{args.percentile:g} = {thr:.6g}")
    print(
        f"test: ROC-AUC {m['roc_auc']:.4f}  F1 {at_thr['f1']:.4f}  precision "
        f"{at_thr['precision']:.4f}  recall {at_thr['recall']:.4f}  FPR {at_thr['fpr']:.4f}"
    )
    low = sorted(recall_per_label.items(), key=lambda kv: kv[1])[:5]
    print("lowest recall: " + ", ".join(f"{k} {v:.2f}" for k, v in low if k != benign))
    print(
        f"snapshot {args.out / args.version}: "
        + ", ".join(f"{k} {v:,} B" for k, v in sizes.items())
    )
    print(f"reload: {snap.timings_ms} ms, identical scores on test: {same}")
    print(
        f"time: data {t_data:.1f} s, training {t_train:.1f} s, "
        f"total {time.perf_counter() - t_start:.1f} s"
    )
    if not same:
        raise RuntimeError("reloaded snapshot gives different scores")
    return {
        "version": args.version,
        "path": str(args.out / args.version),
        "bytes": sizes["total"],
        "seconds_data": round(t_data, 2),
        "seconds_train": round(t_train, 2),
        "seconds_total": round(time.perf_counter() - t_start, 2),
        "roc_auc": m["roc_auc"],
        "f1": at_thr["f1"],
    }


def main() -> None:
    try:
        run(build_parser().parse_args())
    except RuntimeError as e:
        raise SystemExit(str(e)) from e


if __name__ == "__main__":
    main()
