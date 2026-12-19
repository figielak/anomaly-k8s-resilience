"""Input validation: one CIC-IoT2023 record (39 numeric features).

Rule: validation answers "is this a well-formed record at all?", the model answers
"is it suspicious?". So the ranges are SEMANTIC (what the feature can physically be),
not the range seen in training: an unusual but possible value (e.g. a huge Rate) must
reach the model and be scored as an anomaly, not rejected with 422.

    fractions of packets in the window (flags, protocols)   0 .. 1
    IP protocol number, TTL                                  0 .. 255
    Number (packets in the window)                           >= 1
    everything else (sizes, counts, rates, times)            >= 0
plus: every value must be a finite number (no NaN/Infinity, no strings, no booleans).

One table (RANGES) drives both the pydantic model used by /predict and the vectorised
check used by /batch, so the two can never disagree. A request that fails here -> 422,
counted by the bad-input watchdog: no restart, the pod stays in traffic.
"""

from __future__ import annotations

import math
import re
from typing import Annotated

import numpy as np
from pydantic import BaseModel, ConfigDict, Field, create_model

INF = math.inf
_FRACTIONS = [
    "fin_flag_number", "syn_flag_number", "rst_flag_number", "psh_flag_number",
    "ack_flag_number", "ece_flag_number", "cwr_flag_number",
    "HTTP", "HTTPS", "DNS", "Telnet", "SMTP", "SSH", "IRC", "TCP", "UDP",
    "DHCP", "ARP", "ICMP", "IGMP", "IPv", "LLC",
]  # fmt: skip

# Column order of data/ciciot2023/*.csv = feature order of the model (checked at load).
FEATURES: list[str] = [
    "Header_Length", "Protocol Type", "Time_To_Live", "Rate",
    "fin_flag_number", "syn_flag_number", "rst_flag_number", "psh_flag_number",
    "ack_flag_number", "ece_flag_number", "cwr_flag_number",
    "ack_count", "syn_count", "fin_count", "rst_count",
    "HTTP", "HTTPS", "DNS", "Telnet", "SMTP", "SSH", "IRC", "TCP", "UDP",
    "DHCP", "ARP", "ICMP", "IGMP", "IPv", "LLC",
    "Tot sum", "Min", "Max", "AVG", "Std", "Tot size", "IAT", "Number", "Variance",
]  # fmt: skip

RANGES: dict[str, tuple[float, float]] = {
    name: (0.0, 1.0) if name in _FRACTIONS
    else (0.0, 255.0) if name in ("Protocol Type", "Time_To_Live")
    else (1.0, INF) if name == "Number"
    else (0.0, INF)
    for name in FEATURES
}  # fmt: skip
LOW = np.array([RANGES[f][0] for f in FEATURES])
HIGH = np.array([RANGES[f][1] for f in FEATURES])


def _attr(name: str) -> str:
    """'Protocol Type' -> 'protocol_type' (Python attribute; JSON keys stay as in the CSV)."""
    return re.sub(r"\W+", "_", name).strip("_").lower()


ATTRS: list[str] = [_attr(f) for f in FEATURES]

# strict: "5" and true are rejected (ints are fine for floats); forbid: unknown keys
# (typos, a leftover "Label", schema drift) are rejected.
Record: type[BaseModel] = create_model(
    "Record",
    __config__=ConfigDict(strict=True, extra="forbid", populate_by_name=False),
    **{
        attr: (
            Annotated[
                float,
                Field(
                    alias=name,
                    ge=RANGES[name][0],
                    le=None if math.isinf(RANGES[name][1]) else RANGES[name][1],
                    allow_inf_nan=False,
                ),
            ],
            ...,
        )
        for attr, name in zip(ATTRS, FEATURES, strict=True)
    },
)


def to_matrix(records: list[BaseModel]) -> np.ndarray:
    return np.array([[getattr(r, a) for a in ATTRS] for r in records], dtype=np.float64)


def valid_rows(x: np.ndarray) -> np.ndarray:
    """Vectorised version of the same rules, for /batch: boolean mask of valid rows."""
    return np.isfinite(x).all(axis=1) & (x >= LOW).all(axis=1) & (x <= HIGH).all(axis=1)


class Prediction(BaseModel):
    anomaly: bool
    score: float


class PredictOne(Prediction):
    threshold: float
    model_version: str
    pod: str


class PredictMany(BaseModel):
    results: list[Prediction]
    threshold: float
    model_version: str
    pod: str
