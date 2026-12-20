"""Fault injection endpoints, mounted only when DEBUG_FAULTS=1.

Each endpoint reproduces one fault from the catalogue in a repeatable way:

  POST /debug/leak?mb=50         F3  allocate and keep memory -> OOMKilled at limits.memory
  POST /debug/hang-model?seconds=N
                                     hold the model lock -> HTTP answers, model does not
  POST /debug/crash              F2  process exits with code 1 (alternative to kill 1)

/debug/hang-model is not a measured fault: it lets the tests show the application
watchdog at work. Holding only the model lock leaves the HTTP server free, so a plain
"is the process alive" check would say 200; only the canary self-test notices that the
model is dead (readiness, then liveness fail).
"""

from __future__ import annotations

import logging
import os
import threading
import time

from fastapi import APIRouter, Query, Request, status

log = logging.getLogger("ad.debug")
router = APIRouter(prefix="/debug", tags=["debug"])

_leaked: list[
    bytearray
] = []  # module-level: the memory stays referenced until the process dies
MIB = 1024 * 1024


@router.post("/leak")
def leak(mb: int = Query(50, ge=1, le=4096)) -> dict:
    # bytearray(b"\x01") * n writes every byte, so the pages are really allocated
    # (a zero-filled buffer could stay virtual and never count against the limit).
    _leaked.append(bytearray(b"\x01") * (mb * MIB))
    held = sum(len(b) for b in _leaked) // MIB
    log.warning("debug/leak: +%d MiB, holding %d MiB", mb, held)
    return {"allocated_mb": mb, "held_mb": held}


@router.post("/hang-model", status_code=status.HTTP_202_ACCEPTED)
def hang_model(request: Request, seconds: float = Query(3600.0, gt=0)) -> dict:
    holder = request.app.state.holder
    held = threading.Event()

    def hold() -> None:
        with holder.lock:
            held.set()
            log.warning("debug/hang-model: model lock held for %.0f s", seconds)
            time.sleep(seconds)
        log.warning("debug/hang-model: model lock released")

    threading.Thread(target=hold, name="hang-model", daemon=True).start()
    # Answer only once the fault is really in effect, so the injection timestamp
    # recorded by the fault script is the true start of the fault.
    held.wait()
    return {"model_hung_s": seconds}


@router.post("/crash")
def crash() -> None:
    log.error("debug/crash: os._exit(1)")
    logging.shutdown()
    os._exit(
        1
    )  # no cleanup, no graceful shutdown - like a segfault in a native library
