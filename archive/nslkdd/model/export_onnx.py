"""Export the trained AE to ONNX and check it against PyTorch.

The exported graph outputs the anomaly SCORE directly (MSE between input and its
reconstruction), so the service only does: score = session.run(x); anomaly = score > thr.
The service image then needs onnxruntime + numpy only, no PyTorch.

  input  "x":     float32 [batch, input_dim]  (output of preprocess.transform)
  output "score": float32 [batch]

Usage (from repo root, after model/train.py):
    python model/export_onnx.py
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
from pathlib import Path

import numpy as np
import onnxruntime as ort
import torch
from torch import nn

ROOT = Path(__file__).resolve().parents[3]  # repo root (moved to archive/nslkdd/model/)
sys.path.insert(0, str(ROOT))
from analysis.dataset_stats import COLUMNS, load  # noqa: E402
from preprocess import transform  # noqa: E402
from train import build_ae  # noqa: E402


class ScoreModel(nn.Module):
    def __init__(self, ae: nn.Module) -> None:
        super().__init__()
        self.ae = ae

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        return ((self.ae(x) - x) ** 2).mean(dim=1)


def main() -> None:
    ap = argparse.ArgumentParser(description="Export AE to ONNX.")
    ap.add_argument("--model-dir", type=Path, default=ROOT / "model")
    ap.add_argument("--data", type=Path, default=ROOT / "data")
    args = ap.parse_args()

    params = json.loads((args.model_dir / "preprocess.json").read_text())
    thr = json.loads((args.model_dir / "threshold.json").read_text())["value"]
    ae = build_ae(params["input_dim"])
    ae.load_state_dict(torch.load(args.model_dir / "ae.pt", weights_only=True))
    model = ScoreModel(ae).eval()

    out = args.model_dir / "model.onnx"
    example = torch.zeros(2, params["input_dim"])
    torch.onnx.export(
        model, (example,), out,
        input_names=["x"], output_names=["score"],
        dynamo=True,
        dynamic_shapes={"x": {0: torch.export.Dim.DYNAMIC}},
        external_data=False,  # one self-contained file = one artifact in the image
    )

    # --- verify: ONNX Runtime must give the same scores and decisions as PyTorch ---
    t0 = time.perf_counter()
    sess = ort.InferenceSession(str(out), providers=["CPUExecutionProvider"])
    load_ms = (time.perf_counter() - t0) * 1000

    test = [dict(zip(COLUMNS, row)) for row in load(args.data / "KDDTest+.txt")]
    x = transform(test, params)
    with torch.no_grad():
        s_torch = model(torch.from_numpy(x)).numpy()
    t0 = time.perf_counter()
    (s_onnx,) = sess.run(["score"], {"x": x})
    infer_ms = (time.perf_counter() - t0) * 1000
    (s_one,) = sess.run(["score"], {"x": x[:1]})  # batch of 1 must work too

    max_diff = float(np.abs(s_torch - s_onnx).max())
    same_decisions = int(((s_torch > thr) == (s_onnx > thr)).sum())
    digest = hashlib.sha256(out.read_bytes()).hexdigest()

    print(f"{out}  {out.stat().st_size / 1024:.1f} KiB  sha256={digest}")
    print(f"ORT session load {load_ms:.1f} ms; {len(x)} records in {infer_ms:.1f} ms; "
          f"batch=1 shape {s_one.shape}")
    print(f"max |torch - onnx| = {max_diff:.2e}; "
          f"same decisions: {same_decisions}/{len(x)}")
    if max_diff > 1e-4 or same_decisions != len(x):
        sys.exit("FAIL: ONNX output differs from PyTorch")
    print("OK")


if __name__ == "__main__":
    main()
