"""Application watchdog (layer 2 of 3: Kubernetes probes / this / external prober).

Two independent mechanisms with deliberately different reactions:

1. SelfTest - "is the loaded model still working?"
   A background thread re-scores the snapshot's canary records (the results the model
   gave when the snapshot was created) every SELFTEST_INTERVAL_S, through the same
   locked model path as /predict. It is a dead man's switch: it records the time of
   the last SUCCESSFUL run. /healthz turns 503 when that is older than
   SELFTEST_MAX_AGE_S, so any way of getting stuck is detected - a held model lock,
   an inference that never returns, the thread dying - without anticipating the cause.
   A pod WITHOUT a model (B waiting in "warm") is not tested and stays alive:
   it is idle on purpose, killing it would destroy the warm standby.
   Reaction: liveness fails -> restart (and readiness fails first, see main.py).

2. BadInputMonitor - "is the incoming data broken?"
   Sliding window over /predict; when the share of rejected (422) requests exceeds
   BAD_INPUT_ALARM_RATIO -> log "ALARM bad_input_ratio" + event + flag in /stats.
   Reaction: NONE on the pod - no restart, no removal from traffic, no model transfer.
   None of them repairs the data source, and taking the IDS out of traffic would blind
   it exactly when someone may be feeding it garbage on purpose.
"""

from __future__ import annotations

import logging
import math
import threading
import time
from collections import deque

import numpy as np

from .events import event
from .holder import ModelHolder

log = logging.getLogger("ad.watchdog")


class SelfTest:
    def __init__(
        self, holder: ModelHolder, interval_s: float, timeout_s: float, max_age_s: float
    ) -> None:
        self.holder = holder
        self.interval_s = interval_s
        self.timeout_s = timeout_s
        self.max_age_s = max_age_s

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

    def mark_ok(self) -> None:
        """A freshly loaded snapshot has just passed its canary inside snapshot.load()."""
        with self._state_lock:
            self.last_run_ok = True
            self.last_error = None
            self.last_ok_mono = time.monotonic()
            self.last_ok_wall = time.time()

    def run_once(self) -> bool | None:
        snap = self.holder.snap
        if snap is None:
            return None  # nothing to test yet
        t0 = time.monotonic()
        error: str | None = None
        try:
            c = snap.canary
            scores, used = self.holder.score(
                np.asarray(c["rows"], dtype=np.float64), timeout=self.timeout_s
            )
            duration = time.monotonic() - t0
            if used is not snap:
                return (
                    None  # model swapped during the test: the new one passed its canary
                )
            exp = np.asarray(c["expected_score"])
            if not np.isfinite(scores).all():
                error = "non-finite canary score"
            elif not np.allclose(scores, exp, rtol=c["rtol"], atol=c["atol"]):
                error = f"canary scores changed (max diff {np.max(np.abs(scores - exp)):.3g})"
            elif ((scores > snap.threshold) != np.asarray(c["expected_anomaly"])).any():
                error = "canary decisions changed"
            elif duration > self.timeout_s:
                error = f"too slow: {duration * 1000:.0f} ms"
        except Exception as e:  # noqa: BLE001 - any failure of the model path = failed test
            error = f"{type(e).__name__}: {e}"

        with self._state_lock:
            was_ok = self.last_run_ok
            self.runs += 1
            self.last_duration_ms = round((time.monotonic() - t0) * 1000, 3)
            self.last_run_ok = error is None
            self.last_error = error
            if error is None:
                self.last_ok_mono = time.monotonic()
                self.last_ok_wall = time.time()
            else:
                self.failures += 1

        if error is not None:
            log.warning(
                "selftest FAILED (%s); last success %.1f s ago", error, self.age_s()
            )
            if was_ok is not False:
                event("selftest_failed", error=error, version=snap.version)
        elif was_ok is False:
            log.info("selftest recovered")
            event("selftest_recovered", version=snap.version)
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
        """For /healthz: no model -> alive (idle standby); model -> recent success."""
        if self.holder.snap is None:
            return True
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
            event("bad_input_alarm", ratio=round(ratio, 4), bad=self._bad, total=total)
            log.error(
                "ALARM bad_input_ratio=%.2f (%d/%d requests in %.0f s) - "
                "no restart, service stays in traffic",
                ratio,
                self._bad,
                total,
                self.window_s,
            )
        elif self.alarm and not alarm:
            log.warning(
                "alarm cleared: bad_input_ratio=%.2f (%d/%d)", ratio, self._bad, total
            )
        self.alarm = alarm
