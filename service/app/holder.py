"""The current model of this pod and how it gets one.

ModelHolder keeps the loaded Snapshot and serves inference through ONE lock:
    - torch calls are serialized (simple, predictable under load),
    - it is the single "model path" that /debug/hang-model blocks: HTTP still answers,
      only the self-test notices the model is stuck,
    - a new snapshot is swapped in under the same lock, so a request never sees half
      of an old model and half of a new one. No process restart is needed.

load() = fetch from FTP -> snapshot.load() (SHA, version, weights, canary) -> swap.
Each stage emits a timed event (events.py). If a snapshot is rejected (sha, version,
weights, canary, format) or missing, older published versions are tried, newest first.
If nothing can be loaded, the current model (if any) stays - B stays not ready, A keeps
serving the old model.
"""

from __future__ import annotations

import logging
import threading
import time
from pathlib import Path

import numpy as np

from model import ae, preprocess, snapshot, snapshot_io
from model.snapshot import Snapshot, SnapshotError
from model.snapshot_io import IntegrityError, TransferError

from .config import Config
from .events import event
from .schemas import FEATURES

log = logging.getLogger("ad.holder")


class ModelUnavailable(RuntimeError):
    """No model loaded, or the model lock was not acquired in time (hung/overloaded)."""


class LoadFailed(RuntimeError):
    def __init__(self, message: str, attempts: list[dict]) -> None:
        super().__init__(message)
        self.attempts = attempts


class ModelHolder:
    def __init__(self, cfg: Config) -> None:
        self.cfg = cfg
        self.snap: Snapshot | None = None
        self.lock = threading.Lock()  # inference + swap
        self._load_lock = threading.Lock()  # one load at a time
        self.loading = False
        self.loaded_at_unix: float | None = None
        self.source: str | None = None
        self.last_load: dict | None = None
        self.loads_ok = 0
        self.loads_failed = 0

    # ------------------------------------------------------------------ inference
    def score(self, raw: np.ndarray, timeout: float) -> tuple[np.ndarray, Snapshot]:
        snap = self.snap
        if snap is None:
            raise ModelUnavailable("no model loaded")
        x = preprocess.transform(raw, snap.params)  # outside the lock: pure numpy
        if not self.lock.acquire(timeout=timeout):
            raise ModelUnavailable(f"model lock not acquired within {timeout} s")
        try:
            snap = (
                self.snap
            )  # may have been swapped while we waited: use the current one
            return ae.scores(snap.model, x), snap
        finally:
            self.lock.release()

    # ------------------------------------------------------------------ loading
    def load_local(self, directory: Path, reason: str) -> dict:
        """Load a snapshot already on disk (container A right after training)."""
        with self._load_lock:
            t0 = time.perf_counter()
            event("load_requested", source=str(directory), reason=reason)
            snap = self._verify(Path(directory))
            self._swap(snap, str(directory))
            out = {
                "version": snap.version,
                "source": str(directory),
                "fallback": False,
                "rejected": [],
                "timings_ms": snap.timings_ms,
                "total_ms": round((time.perf_counter() - t0) * 1000, 3),
            }
            self.last_load = out
            return out

    def load(self, uri: str | None = None, reason: str = "admin") -> dict:
        """Fetch + verify + swap. Raises LoadFailed if no version could be loaded."""
        uri = uri or self.cfg.model_uri
        with self._load_lock:
            self.loading = True
            t0 = time.perf_counter()
            event("load_requested", uri=uri, reason=reason)
            try:
                out = self._load_with_fallback(uri)
            except LoadFailed as e:
                self.loads_failed += 1
                event("load_failed", uri=uri, reason=str(e), attempts=e.attempts)
                raise
            finally:
                self.loading = False
            out["total_ms"] = round((time.perf_counter() - t0) * 1000, 3)
            self.last_load = out
            return out

    def _load_with_fallback(self, uri: str) -> dict:
        target, ref = snapshot_io.parse_uri(uri, timeout=self.cfg.fetch_timeout_s)
        ref = ref or snapshot_io.LATEST
        attempts: list[dict] = []
        candidates = [ref]
        tried: set[str] = set()
        while candidates:
            ref_now = candidates.pop(0)
            try:
                return self._load_one(target, ref_now, attempts)
            except (IntegrityError, SnapshotError, TransferError) as e:
                reason = _reason(e)
                version = getattr(e, "version", ref_now)
                attempts.append(
                    {
                        "ref": ref_now,
                        "version": version,
                        "reason": reason,
                        "detail": str(e),
                    }
                )
                event(
                    "snapshot_rejected",
                    ref=ref_now,
                    version=version,
                    reason=reason,
                    detail=str(e),
                )
                tried.add(version)
                if reason in ("connect", "denied", "io"):
                    raise LoadFailed(f"model store unavailable: {e}", attempts) from e
                if not self.cfg.snapshot_fallback:
                    break
                if (
                    reason == "not_found"
                    and len(attempts) == 1
                    and ref != snapshot_io.LATEST
                ):
                    # An explicitly requested version that does not exist is the
                    # caller's mistake: loading some other version instead would hide it.
                    break
                if (
                    not candidates and len(attempts) == 1
                ):  # first failure: list older versions
                    try:
                        published = snapshot_io.versions(target)
                    except TransferError as e2:
                        raise LoadFailed(
                            f"cannot list versions: {e2}", attempts
                        ) from e2
                    candidates = [
                        v
                        for v in reversed(published)
                        if v not in tried and _older(v, version)
                    ]
        raise LoadFailed("no loadable snapshot", attempts)

    def _load_one(self, target, ref: str, attempts: list[dict]) -> dict:
        event("download_start", ref=ref)
        got = snapshot_io.fetch(
            target, ref, self.cfg.snapshot_dir, retries=self.cfg.fetch_retries
        )
        event(
            "download_done",
            version=got["version"],
            bytes=got["bytes"],
            attempts=got["attempts"],
            timings_ms=got["timings_ms"],
        )
        try:
            snap = self._verify(Path(got["path"]))
        except SnapshotError as e:
            e.version = got["version"]  # type: ignore[attr-defined]
            raise
        self._swap(snap, f"{target.host}:{target.port}{target.root}/{got['version']}")
        return {
            "version": snap.version,
            "source": self.source,
            "fallback": bool(attempts),
            "rejected": list(attempts),
            "bytes": got["bytes"],
            "timings_ms": {
                **{f"fetch_{k}": v for k, v in got["timings_ms"].items()},
                **snap.timings_ms,
            },
        }

    def _verify(self, directory: Path) -> Snapshot:
        def stage(name: str, ms: float) -> None:
            event(
                {
                    "verify_sha": "verify_sha_done",
                    "verify_version": "verify_version_done",
                    "load_weights": "weights_loaded",
                    "canary": "canary_ok",
                }[name],
                ms=ms,
            )

        snap = snapshot.load(directory, on_stage=stage)
        if snap.params["features"] != FEATURES:
            # The service validates input with its own feature list: must be the same.
            raise SnapshotError(
                "version", "snapshot features differ from the service schema"
            )
        return snap

    def _swap(self, snap: Snapshot, source: str) -> None:
        with self.lock:  # in-flight inference finishes first
            old = self.snap.version if self.snap else None
            self.snap = snap
        self.source = source
        self.loaded_at_unix = time.time()
        self.loads_ok += 1
        event(
            "model_swapped",
            version=snap.version,
            previous=old,
            source=source,
            threshold=snap.threshold,
        )
        log.info("model %s loaded from %s (previous: %s)", snap.version, source, old)

    def info(self) -> dict | None:
        snap = self.snap
        if snap is None:
            return None
        return {
            "version": snap.version,
            "threshold": snap.threshold,
            "source": self.source,
            "loaded_at_unix": self.loaded_at_unix,
            "created_utc": snap.meta.get("created_utc"),
            "torch_version": snap.meta.get("env", {}).get("torch_version"),
        }


def _reason(e: Exception) -> str:
    if isinstance(e, IntegrityError):
        return "sha"
    return e.reason  # SnapshotError / TransferError


def _older(candidate: str, failed: str) -> bool:
    key = snapshot_io.version_key  # same ordering as the store listing
    return failed == snapshot_io.LATEST or key(candidate) < key(failed)
