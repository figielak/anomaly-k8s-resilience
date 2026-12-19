"""Timed events: one JSON object per line on stdout, for the stage breakdown (RQ2).

    {"t_wall": 1766140000.123, "t_mono": 81234.567, "event": "download_done",
     "pod": "ad-b-...", "role": "b", "bytes": 146431, ...}

t_wall  wall clock (comparable with the prober and the watcher on the host)
t_mono  CLOCK_MONOTONIC: kind nodes are containers on one kernel, so it is comparable
        across pods and with the host as well, and it never jumps
Ordinary logs go to stderr (logging), so `kubectl logs <pod> | grep '^{'` gives only events.
"""

from __future__ import annotations

import json
import socket
import sys
import threading
import time

POD = socket.gethostname()  # in Kubernetes the container hostname = pod name
_role = "?"
_lock = threading.Lock()


def set_role(role: str) -> None:
    global _role
    _role = role


def event(name: str, **fields: object) -> dict:
    rec = {
        "t_wall": round(time.time(), 6),
        "t_mono": round(time.monotonic(), 6),
        "event": name,
        "pod": POD,
        "role": _role,
        **fields,
    }
    line = json.dumps(rec, default=str)
    with _lock:
        sys.stdout.write(line + "\n")
        sys.stdout.flush()
    return rec
