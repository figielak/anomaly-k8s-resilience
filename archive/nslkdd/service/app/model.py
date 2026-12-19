"""The anomaly model: ONNX autoencoder + preprocessing + threshold.

All inference goes through one lock. The lock serves two purposes:
- onnxruntime calls are serialized (simple and predictable under load),
- it is the single "model path" that /debug/hang-model blocks (fault F4b): HTTP
  keeps answering, but nothing can use the model, including the self-test.
Callers wait at most `timeout` seconds for the lock and then get ModelUnavailable
(-> HTTP 503), so a hung model never piles up blocked worker threads.
"""

from __future__ import annotations

import hashlib
import json
import threading
import time
from collections.abc import Mapping, Sequence
from pathlib import Path

import numpy as np
import onnxruntime as ort
from preprocess import transform  # model/preprocess.py (PYTHONPATH), shared with training


class ModelUnavailable(RuntimeError):
    """The model lock could not be acquired in time (model hung or overloaded)."""


class AnomalyModel:
    def __init__(self, model_dir: Path) -> None:
        t0 = time.perf_counter()
        self.params = json.loads((model_dir / "preprocess.json").read_text())
        self.threshold = float(json.loads((model_dir / "threshold.json").read_text())["value"])
        onnx_path = model_dir / "model.onnx"
        self.onnx_sha256 = hashlib.sha256(onnx_path.read_bytes()).hexdigest()
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = 1  # container has a CPU limit; avoid oversubscription
        opts.inter_op_num_threads = 1
        self._session = ort.InferenceSession(
            str(onnx_path), sess_options=opts, providers=["CPUExecutionProvider"]
        )
        self.load_ms = (time.perf_counter() - t0) * 1000
        self.lock = threading.Lock()

    def score(self, records: Sequence[Mapping[str, object]], timeout: float) -> np.ndarray:
        """Anomaly scores (mean squared reconstruction error), one per record."""
        x = transform(records, self.params)  # outside the lock: pure numpy, no shared state
        if not self.lock.acquire(timeout=timeout):
            raise ModelUnavailable(f"model lock not acquired within {timeout} s")
        try:
            (scores,) = self._session.run(["score"], {"x": x})
        finally:
            self.lock.release()
        return scores
