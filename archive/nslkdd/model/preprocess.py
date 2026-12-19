"""NSL-KDD record -> model input vector. numpy only, driven entirely by preprocess.json.

The same function is used in training (model/train.py) and in the service
(service/app, step 2.3), so training and serving cannot drift apart: the service
only needs preprocess.json, not this repo's training code or PyTorch.

Vector layout: [numeric features in params["numeric"] order] + [one-hot of each
categorical feature in params["categorical"] order, values sorted].

Numeric transform:  x -> log1p(x) (only for features in params["log1p"])
                      -> (x - min) / range           (min/range fitted on normal train data)
No clipping: a value above the training maximum gives a value > 1, the autoencoder
reconstructs it badly and the record scores as an anomaly - which is the point.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence

import numpy as np

PARAMS_VERSION = 1


def fit(
    normal_rows: Sequence[Mapping[str, object]],
    vocab_rows: Iterable[Mapping[str, object]],
    numeric: Sequence[str],
    categorical: Sequence[str],
) -> dict:
    """Fit scaling on `normal_rows`, category vocabulary on `vocab_rows`.

    log1p is applied to features whose max on normal data is > 1 (counts, bytes,
    durations). Features already in [0, 1] (rates, binary flags) are left linear.
    A constant feature gets range 1 instead of 0: on normal traffic it is 0 after
    scaling, and any deviation stays visible to the model (no division by zero).
    """
    raw = np.array([[float(r[c]) for c in numeric] for r in normal_rows], dtype=np.float64)
    use_log = [c for c, col in zip(numeric, raw.T) if col.max() > 1.0]
    x = _log1p_cols(raw, numeric, use_log)
    mins, maxs = x.min(axis=0), x.max(axis=0)
    ranges = np.where(maxs - mins > 0, maxs - mins, 1.0)

    vocab: dict[str, set[str]] = {c: set() for c in categorical}
    for r in vocab_rows:
        for c in categorical:
            vocab[c].add(str(r[c]))
    cats = {c: sorted(vocab[c]) for c in categorical}

    feature_names = list(numeric) + [f"{c}={v}" for c in categorical for v in cats[c]]
    return {
        "version": PARAMS_VERSION,
        "numeric": list(numeric),
        "log1p": use_log,
        "min": {c: float(v) for c, v in zip(numeric, mins)},
        "range": {c: float(v) for c, v in zip(numeric, ranges)},
        "constant_in_fit": [c for c, lo, hi in zip(numeric, mins, maxs) if hi == lo],
        "categorical": cats,
        "feature_names": feature_names,
        "input_dim": len(feature_names),
    }


def transform(records: Sequence[Mapping[str, object]], params: Mapping) -> np.ndarray:
    """Records (dicts: feature name -> value) -> float32 array [n, input_dim].

    Raises ValueError on an unknown categorical value. The service validates input
    before calling this, so here it means a bug, not bad user data.
    """
    numeric = params["numeric"]
    x = np.array([[float(r[c]) for c in numeric] for r in records], dtype=np.float64)
    x = _log1p_cols(x, numeric, params["log1p"])
    mins = np.array([params["min"][c] for c in numeric])
    ranges = np.array([params["range"][c] for c in numeric])
    x = (x - mins) / ranges

    blocks = [x]
    for cat, values in params["categorical"].items():
        index = {v: i for i, v in enumerate(values)}
        onehot = np.zeros((len(records), len(values)))
        for i, r in enumerate(records):
            v = str(r[cat])
            if v not in index:
                raise ValueError(f"unknown {cat}={v!r}")
            onehot[i, index[v]] = 1.0
        blocks.append(onehot)
    return np.hstack(blocks).astype(np.float32)


def _log1p_cols(x: np.ndarray, numeric: Sequence[str], log_cols: Iterable[str]) -> np.ndarray:
    x = x.copy()
    idx = [list(numeric).index(c) for c in log_cols]
    x[:, idx] = np.log1p(x[:, idx])
    return x
