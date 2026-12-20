"""Anomaly detection service: CIC-IoT2023 record -> autoencoder (PyTorch) -> anomaly yes/no.

The image holds the ENVIRONMENT only (Python, torch, code). The model comes from a
snapshot on the FTP model-store (or is trained here, in container A).

Endpoints
  POST /predict           one record or a list -> {anomaly, score, threshold, model_version, pod}
  POST /batch             score a CSV file from the mounted /data volume -> statistics
  POST /admin/load-model  fetch + verify + swap a snapshot without restarting (body: {"uri": ...})
  GET  /healthz           liveness: 503 only when a LOADED model fails its self-test for too long
  GET  /readyz            readiness: 200 only with a loaded, verified model whose self-test passes
  GET  /stats             counters, model, last load with stage timings, watchdog state
  /debug/*                fault injection, only with DEBUG_FAULTS=1 (debug.py)

Start-up by role (config.py): TRAIN_ON_START -> train, publish, serve; LOAD_ON_START ->
fetch MODEL_URI (retry with backoff until it works); otherwise wait for /admin/load-model.
The process accepts connections at once; /readyz stays 503 until a model is in place.

Concurrency: ONE uvicorn process, ONE event loop. /healthz and /readyz are `async def`
(never wait for threads); /predict, /batch, /admin/load-model are `def` (thread pool).
"""

import asyncio
import csv
import logging
import os
import shutil
import time
from contextlib import asynccontextmanager
from pathlib import Path
from threading import Lock
from typing import Annotated

import numpy as np
import torch
from fastapi import Body, FastAPI, HTTPException, Query, Request, Response, status
from fastapi.exception_handlers import http_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from starlette.exceptions import HTTPException as StarletteHTTPException

from model import snapshot_io
from model.snapshot_io import IntegrityError, TransferError

from .config import Config
from .events import POD, event, memory_kb, release_memory, set_role
from .holder import LoadFailed, ModelHolder, ModelUnavailable
from .schemas import (
    FEATURES,
    Prediction,
    PredictMany,
    PredictOne,
    Record,
    to_matrix,
    valid_rows,
)
from .watchdog import BadInputMonitor, SelfTest

logging.basicConfig(
    level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
)
log = logging.getLogger("ad.service")
BATCH_CHUNK = 1000  # records scored per model-lock acquisition in /batch


def _process_start_unix() -> float:
    """Wall-clock time the PROCESS started, from the kernel (/proc/self/stat).

    time.time() at import would miss the interpreter start and the heavy imports
    (torch alone takes seconds) - a real part of a cold start.
    """
    try:
        stat = Path("/proc/self/stat").read_text()
        start_ticks = int(stat.rsplit(")", 1)[1].split()[19])  # field 22: starttime
        uptime_s = float(Path("/proc/uptime").read_text().split()[0])
        return time.time() - uptime_s + start_ticks / os.sysconf("SC_CLK_TCK")
    except (OSError, ValueError, IndexError):
        return time.time()


PROCESS_START = _process_start_unix()


class Counters:
    """Thread-safe counters for /stats (handlers run in several threads)."""

    NAMES = (
        "predict_requests",  # all POST /predict, whatever the outcome
        "predict_ok",
        "rejected_422",  # invalid input (validation, broken JSON, too many records)
        "model_unavailable_503",  # no model yet, or model lock timeout
        "records_scored",
        "anomalies",
        "batch_runs",
        "batch_records_scored",
    )

    def __init__(self) -> None:
        self._lock = Lock()
        self._c = dict.fromkeys(self.NAMES, 0)

    def add(self, name: str, n: int = 1) -> None:
        with self._lock:
            self._c[name] += n

    def snapshot(self) -> dict:
        with self._lock:
            return dict(self._c)


class LoadRequest(BaseModel):
    uri: str | None = None  # default: MODEL_URI


def create_app(cfg: Config | None = None) -> FastAPI:
    cfg = cfg or Config()
    set_role(cfg.role)
    torch.set_num_threads(cfg.torch_threads)
    holder = ModelHolder(cfg)
    selftest = SelfTest(
        holder, cfg.selftest_interval_s, cfg.selftest_timeout_s, cfg.selftest_max_age_s
    )
    counters = Counters()
    bad_input = BadInputMonitor(
        cfg.bad_input_window_s, cfg.bad_input_alarm_ratio, cfg.bad_input_min_requests
    )
    mode = "train" if cfg.train_on_start else "load" if cfg.load_on_start else "wait"
    startup: dict = {
        "mode": mode,
        "process_start_unix": PROCESS_START,
        "phase": "starting",  # starting -> training | loading | waiting -> serving
        "model_ready_after_s": None,
    }
    event("process_start", process_start_unix=PROCESS_START, mode=mode)

    def after_load(out: dict) -> None:
        selftest.mark_ok()  # the snapshot has just passed its canary in snapshot.load()
        startup["phase"] = "serving"
        if startup["model_ready_after_s"] is None:
            startup["model_ready_after_s"] = round(time.time() - PROCESS_START, 3)
        event(
            "model_ready",
            version=out["version"],
            total_ms=out.get("total_ms"),
            since_process_start_s=round(time.time() - PROCESS_START, 3),
            **memory_kb(),
        )

    # ---------------------------------------------------------------- start-up
    def train_and_publish() -> None:
        from model import train  # pandas/sklearn only needed here

        target, _ = snapshot_io.parse_uri(cfg.model_uri, timeout=cfg.fetch_timeout_s)
        try:
            published = snapshot_io.versions(target)
        except TransferError as e:
            log.warning("cannot list versions (%s), naming the snapshot ae-v1", e)
            published = []
        n = max((snapshot_io.version_key(v)[0] for v in published), default=0)
        version = f"ae-v{max(n, 0) + 1}"
        out_dir = cfg.snapshot_dir / "local"
        shutil.rmtree(out_dir / version, ignore_errors=True)  # leftover of a restart

        event("train_start", version=version, epochs=cfg.train_epochs)
        summary = train.run(
            train.build_parser().parse_args(
                [
                    "--data-dir",
                    str(cfg.data_dir / "ciciot2023"),
                    "--stats",
                    str(cfg.data_dir / "stats.json"),
                    "--out",
                    str(out_dir),
                    "--version",
                    version,
                    "--epochs",
                    str(cfg.train_epochs),
                    "--threads",
                    str(cfg.torch_threads),
                ]
            )
        )
        peak = memory_kb()
        release_memory()
        event(
            "train_done", **summary, train_peak_kb=peak.get("vmhwm_kb"), **memory_kb()
        )
        after_load(holder.load_local(Path(summary["path"]), reason="trained"))
        try:
            pub = snapshot_io.publish(Path(summary["path"]), target)
            event("publish_done", **pub)
        except (TransferError, IntegrityError, ValueError) as e:
            # Keep serving the model we have; the store can be fixed independently.
            event("publish_failed", version=version, error=str(e))
            log.error("publishing %s failed: %s", version, e)

    async def boot() -> None:
        if cfg.train_on_start:
            startup["phase"] = "training"
            try:
                await asyncio.to_thread(train_and_publish)
            except Exception:
                # Fail fast: training that cannot run will not fix itself; Kubernetes
                # sees the exit at once (restart, CrashLoopBackOff).
                log.exception("training FAILED - exiting")
                logging.shutdown()
                os._exit(1)
        elif cfg.load_on_start:
            startup["phase"] = "loading"
            delay = cfg.start_retry_s
            while True:
                try:
                    after_load(await asyncio.to_thread(holder.load, None, "startup"))
                    break
                except LoadFailed as e:
                    # Stay up and not ready (FTP store down): retrying is cheap, a restart is not.
                    log.error("start-up load failed: %s - retry in %.1f s", e, delay)
                    event("start_retry", error=str(e), retry_in_s=delay)
                    await asyncio.sleep(delay)
                    delay = min(delay * 2, cfg.start_retry_max_s)
        else:
            startup["phase"] = "waiting"
            event("waiting_for_model")
            log.info("no model: waiting for POST /admin/load-model")
        selftest.start()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        task = asyncio.create_task(boot())
        yield
        task.cancel()
        selftest.stop()

    app = FastAPI(title="ad-service", lifespan=lifespan)
    app.state.cfg = cfg
    app.state.holder = holder
    app.state.selftest = selftest

    # ---------------------------------------------------------------- input errors
    # Every kind of bad input to /predict ends as ONE outcome: 422 + counter + the
    # bad-input window (-> possible ALARM, but no restart and the pod stays in traffic).
    # The 422 body says what and where, but does not echo the input (NaN cannot be
    # serialized, and a huge payload would be sent back on every bad request).
    def reject_bad_input(request: Request, errors: list[dict]) -> JSONResponse:
        if request.url.path == "/predict":
            counters.add("predict_requests")
            counters.add("rejected_422")
            bad_input.record(bad=True)
        detail = [
            {"type": e.get("type"), "loc": list(e.get("loc", ())), "msg": e.get("msg")}
            for e in errors
        ]
        return JSONResponse({"detail": detail}, status.HTTP_422_UNPROCESSABLE_CONTENT)

    @app.exception_handler(RequestValidationError)
    async def on_invalid_input(request: Request, exc: RequestValidationError):
        return reject_bad_input(request, list(exc.errors()))

    @app.exception_handler(StarletteHTTPException)
    async def on_http_error(request: Request, exc: StarletteHTTPException):
        # A body that is not even UTF-8 gives 400 before validation; on /predict it is
        # bad input like any other -> the same 422, counted.
        if (
            request.url.path == "/predict"
            and exc.status_code == status.HTTP_400_BAD_REQUEST
        ):
            return reject_bad_input(
                request,
                [{"type": "body_unparsable", "loc": ["body"], "msg": str(exc.detail)}],
            )
        return await http_exception_handler(request, exc)

    # ---------------------------------------------------------------- predict
    Records = Annotated[
        list[Record], Field(min_length=1, max_length=cfg.max_records_per_request)
    ]

    @app.post("/predict", response_model=PredictOne | PredictMany)
    def predict(body: Annotated[Record | Records, Body()]):
        counters.add("predict_requests")
        single = not isinstance(body, list)
        records = [body] if single else body
        try:
            scores, snap = holder.score(
                to_matrix(records), timeout=cfg.predict_lock_timeout_s
            )
        except ModelUnavailable as e:
            counters.add("model_unavailable_503")
            raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, str(e)) from e

        bad_input.record(bad=False)
        flags = scores > snap.threshold
        counters.add("predict_ok")
        counters.add("records_scored", len(records))
        counters.add("anomalies", int(flags.sum()))
        results = [
            Prediction(anomaly=bool(a), score=float(s)) for a, s in zip(flags, scores)
        ]
        common = {
            "threshold": snap.threshold,
            "model_version": snap.version,
            "pod": POD,
        }
        if single:
            return PredictOne(**results[0].model_dump(), **common)
        return PredictMany(results=results, **common)

    # ---------------------------------------------------------------- batch
    @app.post("/batch")
    def batch(
        file: str = Query(
            ..., description="CSV path inside the data volume, e.g. ciciot2023/test.csv"
        ),
        limit: int = Query(
            0, ge=0, description="score at most this many rows (0 = all)"
        ),
    ) -> dict:
        """Score a CSV file (header with the 39 features, optional Label) from /data.

        Rows breaking the validation rules are counted as `invalid` and skipped (they do
        not feed the bad-input alarm, which watches live /predict traffic). With a Label
        column, detection quality against it is reported too.
        """
        data_dir = cfg.data_dir.resolve()
        path = (data_dir / file).resolve()
        if not path.is_relative_to(data_dir):  # no "../", no absolute paths
            raise HTTPException(
                status.HTTP_400_BAD_REQUEST, "file must be inside the data dir"
            )
        if not path.is_file():
            raise HTTPException(
                status.HTTP_404_NOT_FOUND, f"{file} not found in {cfg.data_dir}"
            )
        if holder.snap is None:
            counters.add("model_unavailable_503")
            raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "no model loaded")

        t0 = time.perf_counter()
        with path.open(newline="") as f:
            reader = csv.reader(f)
            header = next(reader)
            missing = [c for c in FEATURES if c not in header]
            if missing:
                raise HTTPException(
                    status.HTTP_400_BAD_REQUEST, f"missing columns: {missing}"
                )
            idx = [header.index(c) for c in FEATURES]
            li = header.index("Label") if "Label" in header else None
            rows, labels, unparsable = [], [], 0
            for n, row in enumerate(reader):
                if limit and n >= limit:
                    break
                try:
                    rows.append([float(row[i]) for i in idx])
                    labels.append(row[li] if li is not None else None)
                except (ValueError, IndexError):
                    unparsable += 1
        x = np.array(rows, dtype=np.float64).reshape(-1, len(FEATURES))
        ok = valid_rows(x)
        x, labels = x[ok], [lab for lab, k in zip(labels, ok) if k]

        flags, snap = [], holder.snap
        try:
            for i in range(0, len(x), BATCH_CHUNK):
                # Lock per chunk: /predict and the self-test can run between chunks.
                s, snap = holder.score(
                    x[i : i + BATCH_CHUNK], cfg.predict_lock_timeout_s
                )
                flags.extend((s > snap.threshold).tolist())
        except ModelUnavailable as e:
            raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, str(e)) from e

        counters.add("batch_runs")
        counters.add("batch_records_scored", len(flags))
        n_anom = sum(flags)
        out = {
            "file": file,
            "rows": len(rows) + unparsable,
            "valid": len(flags),
            "invalid": unparsable + int((~ok).sum()),
            "anomalies": n_anom,
            "anomaly_ratio": round(n_anom / len(flags), 4) if flags else 0.0,
            "duration_ms": round((time.perf_counter() - t0) * 1000, 1),
            "threshold": snap.threshold,
            "model_version": snap.version,
            "pod": POD,
        }
        if flags and li is not None:
            benign = snap.meta.get("data", {}).get("benign_label", "BENIGN")
            attack = [lab != benign for lab in labels]
            tp = sum(a and p for a, p in zip(attack, flags))
            fp = sum(not a and p for a, p in zip(attack, flags))
            fn = sum(a and not p for a, p in zip(attack, flags))
            out["vs_labels"] = {
                "tp": tp,
                "fp": fp,
                "tn": len(flags) - tp - fp - fn,
                "fn": fn,
                "precision": round(tp / (tp + fp), 4) if tp + fp else None,
                "recall": round(tp / (tp + fn), 4) if tp + fn else None,
            }
        return out

    # ---------------------------------------------------------------- admin
    @app.post("/admin/load-model")
    def admin_load_model(body: Annotated[LoadRequest | None, Body()] = None):
        """Fetch, verify and swap in a snapshot; called by the failover-controller."""
        try:
            out = holder.load(body.uri if body else None, reason="admin")
        except LoadFailed as e:
            return JSONResponse(
                {"detail": str(e), "attempts": e.attempts},
                status.HTTP_503_SERVICE_UNAVAILABLE,
            )
        after_load(out)
        return out

    # ---------------------------------------------------------------- probes
    def _no_model_status() -> str:
        if holder.loading:
            return "loading"
        return "training" if startup["phase"] == "training" else "no model"

    @app.get("/healthz")
    async def healthz(response: Response) -> dict:
        """Liveness. Only a loaded model failing its self-test makes it fail."""
        if holder.snap is None:
            return {"status": _no_model_status()}
        if not selftest.alive():
            response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
            return {
                "status": "selftest stale",
                "seconds_since_success": round(selftest.age_s(), 1),
            }
        return {"status": "alive", "model_version": holder.snap.version}

    @app.get("/readyz")
    async def readyz(response: Response) -> dict:
        """Readiness: should this pod receive traffic (be in the EndpointSlice)?"""
        snap = holder.snap
        if snap is None:
            response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
            return {"status": _no_model_status()}
        if cfg.ready_requires_selftest and selftest.last_run_ok is False:
            response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
            return {"status": "selftest failing", "error": selftest.last_error}
        return {"status": "ready", "model_version": snap.version}

    # ---------------------------------------------------------------- stats
    @app.get("/stats")
    async def stats() -> dict:
        return {
            "pod": POD,
            "role": cfg.role,
            "uptime_s": round(time.time() - PROCESS_START, 1),
            "memory": memory_kb(),
            "ready": holder.snap is not None,
            "startup": startup,
            "model": holder.info(),
            "last_load": holder.last_load,
            "loads": {"ok": holder.loads_ok, "failed": holder.loads_failed},
            "counters": counters.snapshot(),
            "selftest": selftest.snapshot(),
            "bad_input": bad_input.snapshot(),
            "config": {k: str(v) for k, v in vars(cfg).items()},
        }

    @app.get("/")
    async def root() -> dict:
        return {"service": "ad-service", "pod": POD, "role": cfg.role}

    if cfg.debug_faults:
        from .debug import router

        app.include_router(router)
        log.warning("DEBUG_FAULTS=1: fault injection endpoints /debug/* are ENABLED")

    return app


app = create_app() if os.getenv("AD_NO_AUTOCREATE") != "1" else None
