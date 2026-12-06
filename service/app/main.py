"""Anomaly detection service: NSL-KDD record -> autoencoder (ONNX) -> anomaly yes/no.

Endpoints
  POST /predict   one record or a list -> {anomaly, score, threshold, pod}
  POST /batch     score a file from the mounted /data volume -> statistics
  GET  /stats     counters, self-test state, bad-input alarm
  GET  /healthz   liveness: 503 when the model self-test is stale (-> restart)
  GET  /readyz    readiness: 200 only after the model is loaded (and, with
                  READY_REQUIRES_SELFTEST=1, while the last self-test passed)
  /debug/*        fault injection, only with DEBUG_FAULTS=1 (see debug.py)

Concurrency model (matters for the faults): ONE uvicorn process, ONE event loop.
/healthz and /readyz are `async def` -> run on the loop, never wait for threads.
/predict and /batch are `def` -> run in the thread pool, wait for the model lock
at most PREDICT_LOCK_TIMEOUT_S and answer 503 instead of hanging.
"""

import asyncio
import csv
import json
import logging
import os
import socket
import time
from contextlib import asynccontextmanager
from pathlib import Path
from threading import Lock
from typing import Annotated

from fastapi import Body, FastAPI, HTTPException, Query, Request, Response, status
from fastapi.exception_handlers import http_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import Field, ValidationError
from starlette.exceptions import HTTPException as StarletteHTTPException

from .config import Config
from .model import AnomalyModel, ModelUnavailable
from .schemas import (
    FEATURES,
    FLOAT_FEATURES,
    INT_FEATURES,
    Prediction,
    PredictMany,
    PredictOne,
    Record,
)
from .watchdog import BadInputMonitor, SelfTest

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("ad.service")

def _process_start_unix() -> float:
    """Wall-clock time the PROCESS started, from the kernel (/proc/self/stat).

    time.time() at module import would miss the interpreter start and the heavy
    imports (numpy, onnxruntime, FastAPI) - a real part of a cold start (RQ1).
    """
    try:
        stat = Path("/proc/self/stat").read_text()
        start_ticks = int(stat.rsplit(")", 1)[1].split()[19])  # field 22: starttime
        uptime_s = float(Path("/proc/uptime").read_text().split()[0])
        return time.time() - uptime_s + start_ticks / os.sysconf("SC_CLK_TCK")
    except (OSError, ValueError, IndexError):  # not Linux: fall back to import time
        return time.time()


POD_NAME = socket.gethostname()  # in Kubernetes the container hostname = pod name
PROCESS_START = _process_start_unix()
CANARY = json.loads((Path(__file__).parent / "canary.json").read_text())
BATCH_CHUNK = 1000  # records scored per model-lock acquisition in /batch


class Counters:
    """Thread-safe counters for /stats (handlers run in several threads)."""

    def __init__(self) -> None:
        self._lock = Lock()
        self._c = dict.fromkeys(
            [
                "predict_requests",  # all POST /predict, whatever the outcome
                "predict_ok",
                "rejected_422",  # invalid input (validation, broken JSON, too many records)
                "model_unavailable_503",  # model lock timeout or model not loaded yet
                "records_scored",
                "anomalies",
                "batch_runs",
                "batch_records_scored",
            ],
            0,
        )

    def add(self, name: str, n: int = 1) -> None:
        with self._lock:
            self._c[name] += n

    def snapshot(self) -> dict:
        with self._lock:
            return dict(self._c)


def create_app(cfg: Config | None = None) -> FastAPI:
    cfg = cfg or Config()
    counters = Counters()
    bad_input = BadInputMonitor(
        cfg.bad_input_window_s, cfg.bad_input_alarm_ratio, cfg.bad_input_min_requests
    )
    startup: dict = {"model_load_ms": None, "ready_after_s": None}

    async def load(app: FastAPI) -> None:
        try:
            model = await asyncio.to_thread(AnomalyModel, cfg.model_dir)
            selftest = SelfTest(
                model, CANARY, cfg.selftest_interval_s, cfg.selftest_timeout_s,
                cfg.selftest_max_age_s,
            )
            # First self-test = sanity check of the image + baseline canary score.
            if not await asyncio.to_thread(selftest.run_once):
                raise RuntimeError(f"initial self-test failed: {selftest.last_error}")
        except Exception:
            # Fail fast: a model that cannot load will not fix itself. Exiting lets
            # Kubernetes see it at once (restart -> CrashLoopBackOff; with a new image
            # the rollout stops and the old pods keep serving - fault F8).
            log.exception("model load FAILED - exiting")
            logging.shutdown()
            os._exit(1)

        app.state.model = model
        app.state.selftest = selftest
        startup["model_load_ms"] = round(model.load_ms, 2)
        log.info(
            "model loaded in %.1f ms (onnx sha256=%s…, threshold=%.6f, canary score=%.6f)",
            model.load_ms, model.onnx_sha256[:12], model.threshold, selftest.baseline,
        )
        if cfg.startup_delay_s > 0:
            log.info("STARTUP_DELAY: waiting %.1f s before ready", cfg.startup_delay_s)
            await asyncio.sleep(cfg.startup_delay_s)
        selftest.start()
        app.state.ready = True
        startup["ready_after_s"] = round(time.time() - PROCESS_START, 3)
        log.info("READY %.3f s after process start", startup["ready_after_s"])

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        # Load in the background: the process accepts connections at once
        # (/healthz = 200 "loading"), /readyz = 503 until the model is loaded.
        task = asyncio.create_task(load(app))
        yield
        task.cancel()
        if app.state.selftest is not None:
            app.state.selftest.stop()

    app = FastAPI(title="ad-service", lifespan=lifespan)
    app.state.cfg = cfg
    app.state.model = None
    app.state.selftest = None
    app.state.ready = False

    # ---------------------------------------------------------------- input errors
    # Every kind of bad input to /predict ends as ONE outcome: 422 + counter + the
    # bad-input window (-> possible ALARM, but no restart and the pod stays in traffic).
    # The 422 body says WHAT is wrong and WHERE, but does not echo the input back:
    # the echo cannot be serialized when it contains NaN/Infinity (-> 500), and for a
    # huge payload it would send the whole garbage back on every bad request.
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
        # FastAPI answers 400 "error parsing the body" when the body is not even
        # UTF-8 (random bytes) - that bypasses validation. On /predict it is bad
        # input like any other, so it gets the same 422 and is counted.
        if request.url.path == "/predict" and exc.status_code == status.HTTP_400_BAD_REQUEST:
            return reject_bad_input(
                request, [{"type": "body_unparsable", "loc": ["body"], "msg": str(exc.detail)}]
            )
        return await http_exception_handler(request, exc)

    def get_model() -> AnomalyModel:
        if app.state.model is None:
            counters.add("model_unavailable_503")
            raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "model not loaded yet")
        return app.state.model

    # ---------------------------------------------------------------- predict
    Records = Annotated[
        list[Record], Field(min_length=1, max_length=cfg.max_records_per_request)
    ]

    @app.post("/predict", response_model=PredictOne | PredictMany)
    def predict(body: Annotated[Record | Records, Body()]):
        counters.add("predict_requests")
        model = get_model()
        single = isinstance(body, Record)
        records = [body] if single else body
        try:
            scores = model.score(
                [r.model_dump() for r in records], timeout=cfg.predict_lock_timeout_s
            )
        except ModelUnavailable as e:
            counters.add("model_unavailable_503")
            raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, str(e)) from e

        bad_input.record(bad=False)
        flags = scores > model.threshold
        counters.add("predict_ok")
        counters.add("records_scored", len(records))
        counters.add("anomalies", int(flags.sum()))

        results = [Prediction(anomaly=bool(a), score=float(s)) for a, s in zip(flags, scores)]
        if single:
            return PredictOne(**results[0].model_dump(), threshold=model.threshold, pod=POD_NAME)
        return PredictMany(results=results, threshold=model.threshold, pod=POD_NAME)

    # ---------------------------------------------------------------- batch
    @app.post("/batch")
    def batch(
        file: str = Query(..., description="file name inside the data volume, e.g. KDDTest+.txt"),
        limit: int = Query(0, ge=0, description="score at most this many rows (0 = all)"),
    ) -> dict:
        """Score a whole NSL-KDD file from the mounted data volume (/data).

        Rows that fail validation are counted as `invalid` and skipped (they do not
        feed the bad-input alarm, which watches live /predict traffic). If the file
        has the label column, detection quality against it is reported too.
        """
        data_dir = cfg.data_dir.resolve()
        path = (data_dir / file).resolve()
        if path.parent != data_dir:  # no "../", no absolute paths: only files in /data
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "file must be a name inside the data dir")
        if not path.is_file():
            raise HTTPException(status.HTTP_404_NOT_FOUND, f"{file} not found in {cfg.data_dir}")
        model = get_model()

        t0 = time.perf_counter()
        records, labels, rows, invalid = [], [], 0, 0
        with path.open(newline="") as f:
            for row in csv.reader(f):
                if limit and rows >= limit:
                    break
                rows += 1
                try:
                    raw = dict(zip(FEATURES, row[: len(FEATURES)], strict=True))
                    typed = {
                        k: int(v) if k in INT_FEATURES else float(v) if k in FLOAT_FEATURES else v
                        for k, v in raw.items()
                    }
                    records.append(Record.model_validate(typed).model_dump())
                except (ValueError, ValidationError):  # ValidationError is a ValueError too
                    invalid += 1
                    continue
                labels.append(row[len(FEATURES)] if len(row) > len(FEATURES) else None)

        flags: list[bool] = []
        try:
            for i in range(0, len(records), BATCH_CHUNK):
                # Lock per chunk: /predict and the self-test can run between chunks.
                scores = model.score(records[i : i + BATCH_CHUNK], cfg.predict_lock_timeout_s)
                flags.extend(bool(s > model.threshold) for s in scores)
        except ModelUnavailable as e:
            raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, str(e)) from e

        counters.add("batch_runs")
        counters.add("batch_records_scored", len(flags))
        n_anom = sum(flags)
        out = {
            "file": file,
            "rows": rows,
            "valid": len(records),
            "invalid": invalid,
            "anomalies": n_anom,
            "anomaly_ratio": round(n_anom / len(flags), 4) if flags else 0.0,
            "duration_ms": round((time.perf_counter() - t0) * 1000, 1),
            "threshold": model.threshold,
            "pod": POD_NAME,
        }
        if flags and all(lab is not None for lab in labels):
            attack = [lab != "normal" for lab in labels]
            tp = sum(a and p for a, p in zip(attack, flags))
            fp = sum(not a and p for a, p in zip(attack, flags))
            fn = sum(a and not p for a, p in zip(attack, flags))
            tn = len(flags) - tp - fp - fn
            out["vs_labels"] = {
                "tp": tp, "fp": fp, "tn": tn, "fn": fn,
                "precision": round(tp / (tp + fp), 4) if tp + fp else None,
                "recall": round(tp / (tp + fn), 4) if tp + fn else None,
            }
        return out

    # ---------------------------------------------------------------- probes
    @app.get("/healthz")
    async def healthz(response: Response) -> dict:
        """Liveness. Only the model self-test can make it fail - never bad input."""
        st: SelfTest | None = app.state.selftest
        if not app.state.ready or st is None:
            return {"status": "loading"}  # alive; startup is readiness' business
        if not st.alive():
            response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
            return {"status": "selftest stale", "seconds_since_success": round(st.age_s(), 1)}
        return {"status": "alive"}

    @app.get("/readyz")
    async def readyz(response: Response) -> dict:
        """Readiness: should this pod receive traffic (be in the EndpointSlice)?"""
        st: SelfTest | None = app.state.selftest
        if not app.state.ready or st is None:
            response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
            return {"status": "loading"}
        if cfg.ready_requires_selftest and st.last_run_ok is False:
            response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
            return {"status": "selftest failing", "error": st.last_error}
        return {"status": "ready"}

    # ---------------------------------------------------------------- stats
    @app.get("/stats")
    async def stats() -> dict:
        model: AnomalyModel | None = app.state.model
        st: SelfTest | None = app.state.selftest
        return {
            "pod": POD_NAME,
            "uptime_s": round(time.time() - PROCESS_START, 1),
            "ready": app.state.ready,
            "startup": startup,
            "counters": counters.snapshot(),
            "selftest": st.snapshot() if st else None,
            "bad_input": bad_input.snapshot(),
            "model": None if model is None else {
                "threshold": model.threshold,
                "onnx_sha256": model.onnx_sha256,
                "input_dim": model.params["input_dim"],
            },
            "config": {k: str(v) for k, v in vars(cfg).items()},
            "debug_faults": cfg.debug_faults,
        }

    @app.get("/")
    async def root() -> dict:
        return {"service": "ad-service", "pod": POD_NAME}

    if cfg.debug_faults:
        from .debug import router

        app.include_router(router)
        log.warning("DEBUG_FAULTS=1: fault injection endpoints /debug/* are ENABLED")

    return app


app = create_app()
