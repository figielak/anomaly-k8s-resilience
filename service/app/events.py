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
from pathlib import Path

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


def memory_kb() -> dict[str, int]:
    """Current and peak resident memory of this process (VmRSS, VmHWM) in kB."""
    out = {}
    try:
        for line in Path("/proc/self/status").read_text().splitlines():
            key = line.split(":", 1)[0]
            if key in ("VmRSS", "VmHWM"):
                out[key.lower() + "_kb"] = int(line.split()[1])
    except OSError:
        pass
    return out


def release_memory() -> None:
    """Hand freed heap memory back to the OS (glibc keeps it otherwise).

    After training, pandas/numpy buffers are freed but stay in the process; without
    this, container A would look several hundred MB heavier than B serving the same model.
    """
    try:
        import ctypes

        ctypes.CDLL("libc.so.6").malloc_trim(0)
    except (OSError, AttributeError):
        pass
