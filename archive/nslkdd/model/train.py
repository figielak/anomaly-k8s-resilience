"""Train the autoencoder (AE) on NORMAL NSL-KDD traffic and evaluate it.

The model is only the test payload of the project: no tuning, fixed hyperparameters,
fixed seed. Outputs:

  model/preprocess.json              scaling + one-hot parameters (used by the service)
  model/threshold.json               anomaly threshold = percentile of val-normal error
  model/ae.pt                        PyTorch weights (input to export_onnx.py)
  results/processed/model_eval.json  metrics on KDDTest+, training curve
  results/plots/model_score_hist.pdf histogram of scores, normal vs attack

Usage (from repo root, in model/.venv):
    python model/train.py
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402
import torch  # noqa: E402
from sklearn.metrics import precision_recall_fscore_support, roc_auc_score  # noqa: E402
from torch import nn  # noqa: E402

ROOT = Path(__file__).resolve().parents[3]  # repo root (moved to archive/nslkdd/model/)
sys.path.insert(0, str(ROOT))
from analysis.dataset_stats import (  # noqa: E402
    ATTACK_CATEGORY,
    CATEGORICAL,
    COLUMNS,
    NUMERIC,
    load,
)
from preprocess import fit, transform  # noqa: E402  (model/ is on sys.path as script dir)


def build_ae(n: int) -> nn.Sequential:
    """N -> 64 -> 16 -> 64 -> N. Linear output: targets are scaled values, not probabilities."""
    return nn.Sequential(
        nn.Linear(n, 64), nn.ReLU(),
        nn.Linear(64, 16), nn.ReLU(),
        nn.Linear(16, 64), nn.ReLU(),
        nn.Linear(64, n),
    )


def scores(model: nn.Module, x: np.ndarray) -> np.ndarray:
    """Per-record reconstruction error (MSE over features) = anomaly score."""
    model.eval()
    with torch.no_grad():
        t = torch.from_numpy(x)
        return ((model(t) - t) ** 2).mean(dim=1).numpy()


def metrics_at(y: np.ndarray, s: np.ndarray, thr: float) -> dict:
    pred = s > thr
    p, r, f1, _ = precision_recall_fscore_support(y, pred, average="binary", zero_division=0)
    fpr = float(pred[y == 0].mean())
    return {"threshold": float(thr), "precision": float(p), "recall": float(r),
            "f1": float(f1), "fpr": fpr, "accuracy": float((pred == y).mean())}


def main() -> None:
    ap = argparse.ArgumentParser(description="Train AE on normal NSL-KDD traffic.")
    ap.add_argument("--data", type=Path, default=ROOT / "data")
    ap.add_argument("--out", type=Path, default=ROOT / "model")
    ap.add_argument("--eval-out", type=Path, default=ROOT / "results/processed/model_eval.json")
    ap.add_argument("--plots", type=Path, default=ROOT / "results/plots")
    ap.add_argument("--epochs", type=int, default=20)
    ap.add_argument("--batch-size", type=int, default=256)
    ap.add_argument("--lr", type=float, default=1e-3)
    ap.add_argument("--val-frac", type=float, default=0.2)
    ap.add_argument("--percentile", type=float, default=95.0,
                    help="threshold percentile written to threshold.json")
    ap.add_argument("--seed", type=int, default=42)
    args = ap.parse_args()

    np.random.seed(args.seed)
    torch.manual_seed(args.seed)

    # --- data -------------------------------------------------------------------
    def records(path: Path) -> list[dict]:
        return [dict(zip(COLUMNS, row)) for row in load(path)]

    train_all = records(args.data / "KDDTrain+.txt")
    test = records(args.data / "KDDTest+.txt")

    normal = [r for r in train_all if r["label"] == "normal"]
    perm = np.random.permutation(len(normal))
    n_val = int(len(normal) * args.val_frac)
    val_rows = [normal[i] for i in perm[:n_val]]
    tr_rows = [normal[i] for i in perm[n_val:]]

    # Scaling fitted only on the training part of normal traffic (val stays unseen);
    # category vocabulary from the whole KDDTrain+ (it defines the valid input domain).
    params = fit(tr_rows, train_all, NUMERIC, CATEGORICAL)
    x_tr = transform(tr_rows, params)
    x_val = transform(val_rows, params)
    x_test = transform(test, params)
    y_test = np.array([r["label"] != "normal" for r in test], dtype=int)
    n = params["input_dim"]
    print(f"input_dim={n}  train={len(x_tr)}  val={len(x_val)}  test={len(x_test)} "
          f"(attack {y_test.sum()})")
    print(f"log1p on {len(params['log1p'])} features, "
          f"constant in fit data: {params['constant_in_fit']}")

    # --- training ---------------------------------------------------------------
    model = build_ae(n)
    opt = torch.optim.Adam(model.parameters(), lr=args.lr)
    loss_fn = nn.MSELoss()
    t_tr = torch.from_numpy(x_tr)
    curve = []
    t0 = time.perf_counter()
    for epoch in range(1, args.epochs + 1):
        model.train()
        order = torch.randperm(len(t_tr))
        total = 0.0
        for i in range(0, len(t_tr), args.batch_size):
            batch = t_tr[order[i:i + args.batch_size]]
            opt.zero_grad()
            loss = loss_fn(model(batch), batch)
            loss.backward()
            opt.step()
            total += loss.item() * len(batch)
        tr_loss = total / len(t_tr)
        val_loss = float(scores(model, x_val).mean())
        curve.append({"epoch": epoch, "train_loss": tr_loss, "val_loss": val_loss})
        print(f"epoch {epoch:2d}  train {tr_loss:.6f}  val {val_loss:.6f}")
    train_seconds = time.perf_counter() - t0

    # --- threshold (from normal validation data only) ---------------------------
    s_val = scores(model, x_val)
    thresholds = {f"p{p:g}": float(np.percentile(s_val, p)) for p in (95, 99, args.percentile)}
    chosen_key = f"p{args.percentile:g}"

    # --- evaluation on KDDTest+ -------------------------------------------------
    s_test = scores(model, x_test)
    labels = np.array([r["label"] for r in test])
    train_labels = {r["label"] for r in train_all}
    thr = thresholds[chosen_key]
    flagged = s_test > thr
    per_category = {}
    for cat in ("DoS", "Probe", "R2L", "U2R"):
        mask = np.array([ATTACK_CATEGORY.get(lab) == cat for lab in labels])
        per_category[cat] = {"n": int(mask.sum()), "recall": float(flagged[mask].mean())}
    unseen = np.array([lab != "normal" and lab not in train_labels for lab in labels])

    eval_ = {
        "seed": args.seed,
        "hyperparameters": {"arch": f"{n}-64-16-64-{n}", "activation": "ReLU",
                            "loss": "MSE", "optimizer": "Adam", "lr": args.lr,
                            "epochs": args.epochs, "batch_size": args.batch_size,
                            "val_frac": args.val_frac},
        "n_train_normal": len(x_tr), "n_val_normal": len(x_val), "n_test": len(x_test),
        "train_seconds": round(train_seconds, 1),
        "roc_auc": float(roc_auc_score(y_test, s_test)),
        "chosen_threshold": chosen_key,
        "at_threshold": {k: metrics_at(y_test, s_test, v) for k, v in thresholds.items()},
        "recall_per_category": per_category,
        "recall_unseen_attack_types": {"n": int(unseen.sum()),
                                       "recall": float(flagged[unseen].mean())},
        "training_curve": curve,
    }

    # --- save artifacts ---------------------------------------------------------
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "preprocess.json").write_text(json.dumps(params, indent=2) + "\n")
    (args.out / "threshold.json").write_text(json.dumps({
        "percentile": args.percentile,
        "value": thr,
        "score": "mean squared reconstruction error over input features",
        "fitted_on": f"normal validation split of KDDTrain+ (n={len(x_val)}, seed={args.seed})",
        "alternatives": thresholds,
    }, indent=2) + "\n")
    torch.save(model.state_dict(), args.out / "ae.pt")
    args.eval_out.parent.mkdir(parents=True, exist_ok=True)
    args.eval_out.write_text(json.dumps(eval_, indent=2) + "\n")

    # --- plot -------------------------------------------------------------------
    args.plots.mkdir(parents=True, exist_ok=True)
    fig, ax = plt.subplots(figsize=(6, 3.5))
    bins = np.logspace(np.log10(max(s_test.min(), 1e-8)), np.log10(s_test.max()), 80)
    ax.hist(s_test[y_test == 0], bins=bins, alpha=0.6, label="normal")
    ax.hist(s_test[y_test == 1], bins=bins, alpha=0.6, label="atak")
    for key, style in (("p95", "--"), ("p99", ":")):
        ax.axvline(thresholds[key], color="k", linestyle=style, linewidth=1, label=f"próg {key}")
    ax.set_xscale("log")
    ax.set_xlabel("błąd rekonstrukcji (MSE) [–]")
    ax.set_ylabel("liczba rekordów [–]")
    ax.set_title("KDDTest+: rozkład błędu rekonstrukcji")
    ax.legend()
    fig.tight_layout()
    fig.savefig(args.plots / "model_score_hist.pdf")

    m = eval_["at_threshold"][chosen_key]
    print(f"\ntrain time {train_seconds:.1f} s   ROC-AUC {eval_['roc_auc']:.4f}")
    for k, v in eval_["at_threshold"].items():
        print(f"{k}: thr={v['threshold']:.6f}  P={v['precision']:.3f}  R={v['recall']:.3f}  "
              f"F1={v['f1']:.3f}  FPR={v['fpr']:.3f}")
    print(f"chosen {chosen_key}: F1={m['f1']:.3f}")
    print("recall per category:", {k: round(v["recall"], 3) for k, v in per_category.items()})
    print(f"recall on attack types unseen in training: "
          f"{eval_['recall_unseen_attack_types']['recall']:.3f}")
    print(f"-> {args.out}/{{preprocess,threshold}}.json, ae.pt, {args.eval_out}, "
          f"{args.plots}/model_score_hist.pdf")


if __name__ == "__main__":
    main()
