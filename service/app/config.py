"""Service configuration, read from environment variables.

Every role switch, timing and threshold is an experiment variable, so it is set
explicitly in the Kubernetes manifest (env), not hidden in code. The defaults are
only the fallback for local runs and tests.

Roles (same image, different env):
    A, strategy "zero"   TRAIN_ON_START=1  train from /data, publish snapshot, serve
    A/cold/hot           LOAD_ON_START=1   fetch MODEL_URI at start, serve
    B in "warm"          LOAD_ON_START=0   no model, not ready, wait for POST /admin/load-model
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


def _f(name: str, default: float) -> float:
    return float(os.getenv(name, str(default)))


def _i(name: str, default: int) -> int:
    return int(os.getenv(name, str(default)))


def _b(name: str, default: bool) -> bool:
    return os.getenv(name, "1" if default else "0").strip().lower() in (
        "1",
        "true",
        "yes",
    )


def _s(name: str, default: str) -> str:
    return os.getenv(name, default)


@dataclass(frozen=True)
class Config:
    # --- role ---
    role: str = field(default_factory=lambda: _s("ROLE", "a"))
    train_on_start: bool = field(default_factory=lambda: _b("TRAIN_ON_START", False))
    load_on_start: bool = field(default_factory=lambda: _b("LOAD_ON_START", True))

    # --- snapshot source (credentials: FTP_USER / FTP_PASSWORD, read by snapshot_io) ---
    model_uri: str = field(
        default_factory=lambda: _s("MODEL_URI", "ftp://model-store:21/snapshots/LATEST")
    )
    snapshot_dir: Path = field(
        default_factory=lambda: Path(_s("SNAPSHOT_DIR", "/tmp/snapshots"))
    )
    # On a rejected snapshot (sha/version/canary) try older published versions.
    snapshot_fallback: bool = field(
        default_factory=lambda: _b("SNAPSHOT_FALLBACK", True)
    )
    fetch_retries: int = field(default_factory=lambda: _i("FETCH_RETRIES", 3))
    fetch_timeout_s: float = field(default_factory=lambda: _f("FETCH_TIMEOUT_S", 5.0))
    # LOAD_ON_START: if loading fails, retry forever with this backoff (first, max) [s].
    start_retry_s: float = field(default_factory=lambda: _f("START_RETRY_S", 1.0))
    start_retry_max_s: float = field(
        default_factory=lambda: _f("START_RETRY_MAX_S", 10.0)
    )

    # --- data and training (container A) ---
    data_dir: Path = field(default_factory=lambda: Path(_s("DATA_DIR", "/data")))
    train_epochs: int = field(default_factory=lambda: _i("TRAIN_EPOCHS", 20))
    torch_threads: int = field(default_factory=lambda: _i("TORCH_NUM_THREADS", 2))

    # --- application watchdog: self-test on the snapshot's canary ---
    selftest_interval_s: float = field(
        default_factory=lambda: _f("SELFTEST_INTERVAL_S", 5.0)
    )
    selftest_timeout_s: float = field(
        default_factory=lambda: _f("SELFTEST_TIMEOUT_S", 1.0)
    )
    selftest_max_age_s: float = field(
        default_factory=lambda: _f("SELFTEST_MAX_AGE_S", 15.0)
    )
    ready_requires_selftest: bool = field(
        default_factory=lambda: _b("READY_REQUIRES_SELFTEST", True)
    )

    # --- /predict ---
    predict_lock_timeout_s: float = field(
        default_factory=lambda: _f("PREDICT_LOCK_TIMEOUT_S", 1.0)
    )
    max_records_per_request: int = field(
        default_factory=lambda: _i("MAX_RECORDS_PER_REQUEST", 1000)
    )

    # --- application watchdog: bad input (sliding window over /predict) ---
    bad_input_window_s: float = field(
        default_factory=lambda: _f("BAD_INPUT_WINDOW_S", 30.0)
    )
    bad_input_alarm_ratio: float = field(
        default_factory=lambda: _f("BAD_INPUT_ALARM_RATIO", 0.2)
    )
    bad_input_min_requests: int = field(
        default_factory=lambda: _i("BAD_INPUT_MIN_REQUESTS", 20)
    )

    # --- fault injection (/debug/*) ---
    debug_faults: bool = field(default_factory=lambda: _b("DEBUG_FAULTS", False))
