"""Autoencoder definition and anomaly score.

The snapshot stores only the weights (state_dict), never the class: the class lives
here, in the environment image. The architecture is described by a plain dict that is
written to meta.json, so a loader can refuse a snapshot built for another network.
"""

from __future__ import annotations

import numpy as np
import torch
from torch import nn

ARCH_NAME = "ae-mlp"


def arch(n_features: int, hidden: int = 64, bottleneck: int = 16) -> dict:
    """Architecture description stored in meta.json."""
    return {
        "name": ARCH_NAME,
        "layers": [n_features, hidden, bottleneck, hidden, n_features],
        "activation": "relu",
    }


class AE(nn.Module):
    """N -> 64 -> 16 -> 64 -> N, ReLU. Linear output: targets are scaled values."""

    def __init__(self, layers: list[int]) -> None:
        super().__init__()
        n, h, b, h2, out = layers
        self.net = nn.Sequential(
            nn.Linear(n, h),
            nn.ReLU(),
            nn.Linear(h, b),
            nn.ReLU(),
            nn.Linear(b, h2),
            nn.ReLU(),
            nn.Linear(h2, out),
        )

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        return self.net(x)


def build(a: dict) -> AE:
    if a.get("name") != ARCH_NAME:
        raise ValueError(f"unknown architecture {a.get('name')!r}")
    return AE(a["layers"])


def scores(model: nn.Module, x: np.ndarray) -> np.ndarray:
    """Anomaly score per record = mean squared reconstruction error over features."""
    model.eval()
    with torch.no_grad():
        t = torch.from_numpy(np.ascontiguousarray(x, dtype=np.float32))
        return ((model(t) - t) ** 2).mean(dim=1).numpy()
