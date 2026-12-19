"""Application watchdog (layer 2 of 3: Kubernetes probes / this / external prober).

Two independent mechanisms with deliberately different reactions:

1. SelfTest (canary) - "is the model still working?"
   A background thread runs the model on a fixed, known record every
   SELFTEST_INTERVAL_S. It is a dead man's switch: it only records the time of the
   last SUCCESSFUL run. /healthz turns 503 when that time is older than
   SELFTEST_MAX_AGE_S, so ANY way of getting stuck is detected - a held model lock
   (F4b), an inference that never returns, or the thread itself dying - without
   having to anticipate the cause. Reaction: liveness probe fails -> restart.

2. BadInputMonitor - "is the incoming data broken?"
   Sliding window over /predict requests; when the share of rejected (422)
   requests exceeds BAD_INPUT_ALARM_RATIO -> log "ALARM bad_input_ratio" and a flag
   in /stats. Reaction: NONE on the pod - no restart, no removal from traffic.
   A restart does not repair the data source, and taking the IDS out of traffic
   would blind it exactly when someone may be feeding it garbage on purpose.
"""

from __future__ import annotations

import logging
import math
import threading
import time
from collections import deque
from collections.abc import Mapping

from .model import AnomalyModel

log = logging.getLogger("ad.watchdog")


class SelfTest:
    def __init__(
        self,
        model: AnomalyModel,
        canary: Mapping[str, object],
        interval_s: float,
        timeout_s: float,
        max_age_s: float,
    ) -> None:
        self.model = model
        self.canary = canary
        self.interval_s = interval_s
        self.timeout_s = timeout_s
        self.max_age_s = max_age_s

        self.baseline: float | None = None  # canary score from the first run (at load)
        self.last_ok_mono: float | None = None
        self.last_ok_wall: float | None = None
        self.last_run_ok: bool | None = None
        self.last_error: str | None = None
        self.last_duration_ms: float | None = None
        self.runs = 0
        self.failures = 0

        self._state_lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def run_once(self) -> bool:
        t0 = time.monotonic()
        error: str | None = None
        try:
            score = float(self.model.score([self.canary], timeout=self.timeout_s)[0])
            duration = time.monotonic() - t0
            if not math.isfinite(score):
                error = f"non-finite score {score}"
            elif self.baseline is not None and abs(score - self.baseline) > 1e-6:
                # Same input, same model -> must give the same score.
                error = f"canary score changed: {score} != {self.baseline}"
            elif duration > self.timeout_s:
                error = f"too slow: {duration * 1000:.0f} ms"
            elif self.baseline is None:
                self.baseline = score
        except Exception as e:  # ModelUnavailable or anything unexpected
            error = f"{type(e).__name__}: {e}"

        with self._state_lock:
            was_ok = self.last_run_ok
            self.runs += 1
            self.last_duration_ms = (time.monotonic() - t0) * 1000
            self.last_run_ok = error is None
            self.last_error = error
            if error is None:
                self.last_ok_mono = time.monotonic()
                self.last_ok_wall = time.time()
            else:
                self.failures += 1

        if error is not None:
            log.warning("selftest FAILED (%s); last success %.1f s ago", error, self.age_s())
        elif was_ok is False:
            log.info("selftest recovered")
        return error is None

    def start(self) -> None:
        self._thread = threading.Thread(target=self._loop, name="selftest", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        while not self._stop.wait(self.interval_s):
            self.run_once()

    def age_s(self) -> float:
        """Seconds since the last successful self-test (inf if never)."""
        if self.last_ok_mono is None:
            return math.inf
        return time.monotonic() - self.last_ok_mono

    def alive(self) -> bool:
        """For /healthz: was there a successful self-test recently enough?"""
        return self.age_s() <= self.max_age_s

    def snapshot(self) -> dict:
        with self._state_lock:
            age = self.age_s()
            return {
                "last_ok": self.last_run_ok,
                "last_error": self.last_error,
                "last_duration_ms": self.last_duration_ms,
                "last_success_unix": self.last_ok_wall,
                "seconds_since_success": None if math.isinf(age) else round(age, 3),
                "runs": self.runs,
                "failures": self.failures,
                "baseline_score": self.baseline,
            }


class BadInputMonitor:
    def __init__(self, window_s: float, alarm_ratio: float, min_requests: int) -> None:
        self.window_s = window_s
        self.alarm_ratio = alarm_ratio
        self.min_requests = min_requests
        self._events: deque[tuple[float, bool]] = deque()  # (monotonic time, is_bad)
        self._bad = 0
        self.alarm = False
        self.alarms_raised = 0
        self._lock = threading.Lock()

    def record(self, bad: bool) -> None:
        with self._lock:
            self._events.append((time.monotonic(), bad))
            self._bad += bad
            self._evaluate()

    def snapshot(self) -> dict:
        with self._lock:
            self._evaluate()  # the window also moves when there is no traffic
            total = len(self._events)
            return {
                "window_s": self.window_s,
                "requests_in_window": total,
                "bad_in_window": self._bad,
                "ratio": round(self._bad / total, 4) if total else 0.0,
                "alarm_ratio": self.alarm_ratio,
                "alarm": self.alarm,
                "alarms_raised": self.alarms_raised,
            }

    def _evaluate(self) -> None:  # caller holds self._lock
        cutoff = time.monotonic() - self.window_s
        while self._events and self._events[0][0] < cutoff:
            _, bad = self._events.popleft()
            self._bad -= bad
        total = len(self._events)
        ratio = self._bad / total if total else 0.0
        alarm = total >= self.min_requests and ratio > self.alarm_ratio
        if alarm and not self.alarm:
            self.alarms_raised += 1
            log.error(
                "ALARM bad_input_ratio=%.2f (%d/%d requests in %.0f s) - "
                "no restart, service stays in traffic",
                ratio, self._bad, total, self.window_s,
            )
        elif self.alarm and not alarm:
            log.warning("alarm cleared: bad_input_ratio=%.2f (%d/%d)", ratio, self._bad, total)
        self.alarm = alarm
