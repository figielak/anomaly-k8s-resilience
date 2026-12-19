"""Service configuration, read from environment variables.

Every timing and threshold of the application watchdog is an experiment variable,
so it is set explicitly in the Kubernetes manifest (env), not hidden in code.
The defaults below are only the fallback for local runs and tests.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


def _env_float(name: str, default: float) -> float:
    return float(os.getenv(name, str(default)))


def _env_int(name: str, default: int) -> int:
    return int(os.getenv(name, str(default)))


def _env_bool(name: str, default: bool) -> bool:
    return os.getenv(name, "1" if default else "0").strip().lower() in ("1", "true", "yes")


@dataclass(frozen=True)
class Config:
    # --- artifacts ---
    model_dir: Path = field(default_factory=lambda: Path(os.getenv("MODEL_DIR", "/srv/model")))
    data_dir: Path = field(default_factory=lambda: Path(os.getenv("DATA_DIR", "/data")))

    # --- startup ---
    # Artificial delay AFTER the model is loaded [s]. 0 = real model (~10 ms load).
    # > 0 simulates a heavy model, to show the role of readiness/startupProbe.
    startup_delay_s: float = field(default_factory=lambda: _env_float("STARTUP_DELAY", 0.0))

    # --- application watchdog: model self-test (canary) ---
    selftest_interval_s: float = field(default_factory=lambda: _env_float("SELFTEST_INTERVAL_S", 5.0))
    # Max time to get the model lock + run the canary; longer = failed self-test.
    selftest_timeout_s: float = field(default_factory=lambda: _env_float("SELFTEST_TIMEOUT_S", 1.0))
    # /healthz -> 503 when the last SUCCESSFUL self-test is older than this.
    selftest_max_age_s: float = field(default_factory=lambda: _env_float("SELFTEST_MAX_AGE_S", 15.0))
    # 1: /readyz -> 503 as soon as the last self-test failed (traffic moves to other
    #    replicas before liveness restarts the container). 0: /readyz depends only on
    #    the model being loaded (original plan). Compared in experiments (F4b).
    ready_requires_selftest: bool = field(
        default_factory=lambda: _env_bool("READY_REQUIRES_SELFTEST", True)
    )

    # --- /predict ---
    # How long a request waits for the model lock before answering 503.
    predict_lock_timeout_s: float = field(
        default_factory=lambda: _env_float("PREDICT_LOCK_TIMEOUT_S", 1.0)
    )
    max_records_per_request: int = field(
        default_factory=lambda: _env_int("MAX_RECORDS_PER_REQUEST", 1000)
    )

    # --- application watchdog: bad input data (sliding window over /predict) ---
    bad_input_window_s: float = field(default_factory=lambda: _env_float("BAD_INPUT_WINDOW_S", 30.0))
    bad_input_alarm_ratio: float = field(
        default_factory=lambda: _env_float("BAD_INPUT_ALARM_RATIO", 0.2)
    )
    # No alarm below this many requests in the window (1 bad of 1 is not a trend).
    bad_input_min_requests: int = field(
        default_factory=lambda: _env_int("BAD_INPUT_MIN_REQUESTS", 20)
    )

    # --- fault injection (/debug/*) ---
    debug_faults: bool = field(default_factory=lambda: _env_bool("DEBUG_FAULTS", False))
