"""Raw CIC-IoT2023 features -> model input. numpy only, driven by preprocess.json.

Used in training and in the service, so training and serving cannot drift apart.

Per feature, in params["features"] order:
    x -> log1p(x)          only for features in params["log1p"] (max > 1 on fit data:
                           counts, sizes, rates with heavy tails)
      -> (x - min) / range min/range fitted on BENIGN training data only
No clipping: a value outside the benign range gives a scaled value outside [0, 1],
the autoencoder reconstructs it badly and the record scores as an anomaly.
A feature constant on the fit data (e.g. Telnet, SMTP) gets range 1 instead of 0:
no division by zero, and any deviation from the constant stays visible.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

import numpy as np

PARAMS_VERSION = 1


def fit(x: np.ndarray, features: Sequence[str]) -> dict:
    """Fit scaling parameters on raw benign training rows `x` (n_rows x n_features)."""
    x = np.asarray(x, dtype=np.float64)
    if x.shape[1] != len(features):
        raise ValueError(f"x has {x.shape[1]} columns, expected {len(features)}")
    use_log = [c for c, col in zip(features, x.T, strict=True) if col.max() > 1.0]
    z = _log1p(x, features, use_log)
    mins, maxs = z.min(axis=0), z.max(axis=0)
    ranges = np.where(maxs > mins, maxs - mins, 1.0)
    return {
        "version": PARAMS_VERSION,
        "features": list(features),
        "log1p": use_log,
        "min": [float(v) for v in mins],
        "range": [float(v) for v in ranges],
        "constant_in_fit": [
            c for c, lo, hi in zip(features, mins, maxs, strict=True) if hi == lo
        ],
    }


def transform(x: np.ndarray, params: Mapping) -> np.ndarray:
    """Raw rows (n_rows x n_features, params order) -> float32 model input."""
    x = np.asarray(x, dtype=np.float64)
    features = params["features"]
    if x.ndim != 2 or x.shape[1] != len(features):
        raise ValueError(f"expected shape (n, {len(features)}), got {x.shape}")
    z = _log1p(x, features, params["log1p"])
    z = (z - np.asarray(params["min"])) / np.asarray(params["range"])
    return z.astype(np.float32)


def to_matrix(
    records: Sequence[Mapping[str, float]], features: Sequence[str]
) -> np.ndarray:
    """List of {feature: value} dicts -> raw matrix in the given feature order."""
    return np.array(
        [[float(r[c]) for c in features] for r in records], dtype=np.float64
    )


def _log1p(
    x: np.ndarray, features: Sequence[str], use_log: Sequence[str]
) -> np.ndarray:
    z = x.copy()
    idx = [i for i, c in enumerate(features) if c in set(use_log)]
    z[:, idx] = np.log1p(z[:, idx])
    return z
