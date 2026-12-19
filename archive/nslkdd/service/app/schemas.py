"""Input validation: one NSL-KDD connection record (41 features).

Rule: validation answers "is this a well-formed record at all?", the model answers
"is it suspicious?". So the ranges here are SEMANTIC (what the feature can physically
be), not the range seen in training: an unusual but possible value (e.g. huge
src_bytes) must reach the model and be scored as an anomaly, not rejected with 422.

Ranges checked on KDDTrain+ and KDDTest+ (no real record is rejected). Note:
su_attempted is documented as binary, but NSL-KDD contains the value 2, so it is a
non-negative count here.

Anything that fails here -> FastAPI answers 422 and the request is counted as bad
input by the watchdog (see watchdog.BadInputMonitor).
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, field_validator

# Allowed categorical values come from preprocess.json - the same file the model was
# trained with, so validation and the model can never disagree about the vocabulary.
_PARAMS_PATH = Path(os.getenv("MODEL_DIR", "/srv/model")) / "preprocess.json"
CATEGORIES: dict[str, frozenset[str]] = {
    name: frozenset(values)
    for name, values in json.loads(_PARAMS_PATH.read_text())["categorical"].items()
}

Count = Annotated[int, Field(ge=0)]  # counters, bytes, seconds
Flag = Annotated[int, Field(ge=0, le=1)]  # binary flags (strict int: true/false rejected)
Rate = Annotated[float, Field(ge=0.0, le=1.0, allow_inf_nan=False)]  # fractions
Count2s = Annotated[int, Field(ge=0, le=511)]  # connections in the last 2 s (capped at 511)
HostCount = Annotated[int, Field(ge=0, le=255)]  # connections among the last 100/255 to the host


class Record(BaseModel):
    # strict: no silent coercion ("5" -> 5, true -> 1, 2.0 -> 2 are rejected);
    # forbid: unknown fields (typos, schema drift, a leftover "label") are rejected.
    model_config = ConfigDict(strict=True, extra="forbid")

    # Field order = column order of the NSL-KDD files (used by /batch).
    duration: Count
    protocol_type: str
    service: str
    flag: str
    src_bytes: Count
    dst_bytes: Count
    land: Flag
    wrong_fragment: Count
    urgent: Count
    hot: Count
    num_failed_logins: Count
    logged_in: Flag
    num_compromised: Count
    root_shell: Flag
    su_attempted: Count
    num_root: Count
    num_file_creations: Count
    num_shells: Count
    num_access_files: Count
    num_outbound_cmds: Count
    is_host_login: Flag
    is_guest_login: Flag
    count: Count2s
    srv_count: Count2s
    serror_rate: Rate
    srv_serror_rate: Rate
    rerror_rate: Rate
    srv_rerror_rate: Rate
    same_srv_rate: Rate
    diff_srv_rate: Rate
    srv_diff_host_rate: Rate
    dst_host_count: HostCount
    dst_host_srv_count: HostCount
    dst_host_same_srv_rate: Rate
    dst_host_diff_srv_rate: Rate
    dst_host_same_src_port_rate: Rate
    dst_host_srv_diff_host_rate: Rate
    dst_host_serror_rate: Rate
    dst_host_srv_serror_rate: Rate
    dst_host_rerror_rate: Rate
    dst_host_srv_rerror_rate: Rate

    @field_validator("protocol_type", "service", "flag")
    @classmethod
    def _known_category(cls, v: str, info) -> str:
        if v not in CATEGORIES[info.field_name]:
            raise ValueError(f"unknown {info.field_name} {v!r}")
        return v


FEATURES: list[str] = list(Record.model_fields)
INT_FEATURES: frozenset[str] = frozenset(
    name for name, f in Record.model_fields.items() if f.annotation is int
)
FLOAT_FEATURES: frozenset[str] = frozenset(
    name for name, f in Record.model_fields.items() if f.annotation is float
)


class Prediction(BaseModel):
    anomaly: bool
    score: float


class PredictOne(Prediction):
    threshold: float
    pod: str


class PredictMany(BaseModel):
    results: list[Prediction]
    threshold: float
    pod: str
