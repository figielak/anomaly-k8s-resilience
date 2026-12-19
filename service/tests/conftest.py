"""Test setup: a real FTP model-store on 127.0.0.1 with two small snapshots.

ae-v1 and ae-v2 are trained for a few epochs on synthetic data with the 39 real
CIC-IoT2023 feature names, published with the publisher account; the service reads
them as `reader`, exactly like container B. Run from the repo root:
    pytest service/tests
"""

from __future__ import annotations

import os
import sys
import threading
import time
from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "service"))
os.environ["AD_NO_AUTOCREATE"] = "1"  # tests build their own app

from app.config import Config
from app.main import create_app
from app.schemas import FEATURES, RANGES
from fastapi.testclient import TestClient
from pyftpdlib.authorizers import DummyAuthorizer
from pyftpdlib.handlers import FTPHandler
from pyftpdlib.servers import FTPServer

from model import ae, preprocess, snapshot, snapshot_io
from model.train import train_ae

PUB, READ = ("publisher", "pub-pass"), ("reader", "read-pass")


def synthetic(n: int, seed: int, attack: bool = False) -> np.ndarray:
    rng = np.random.default_rng(seed)
    cols = []
    for name in FEATURES:
        _, hi = RANGES[name]
        if hi == 1.0:
            col = rng.uniform(0, 0.3, n)
        elif hi == 255.0:
            col = rng.uniform(5, 120, n)
        elif name == "Number":
            col = np.full(n, 10.0)
        else:
            col = rng.lognormal(3, 1, n)
        cols.append(col)
    x = np.column_stack(cols)
    if attack:
        x[:, [FEATURES.index(c) for c in ("Rate", "Tot sum", "Variance")]] *= 50
        x[:, FEATURES.index("Number")] = 100.0
    return x


def build_snapshot(base: Path, version: str, seed: int) -> Path:
    raw = synthetic(600, seed)
    params = preprocess.fit(raw[:500], FEATURES)
    a = ae.arch(len(FEATURES))
    model, _ = train_ae(
        preprocess.transform(raw[:500], params),
        preprocess.transform(raw[500:], params),
        a["layers"],
        epochs=3,
        batch_size=64,
        lr=1e-3,
        seed=seed,
    )
    s_val = ae.scores(model, preprocess.transform(raw[500:], params))
    thr = float(np.percentile(s_val, 99))
    candidates = np.vstack([raw[500:], synthetic(100, seed + 1, attack=True)])
    canary = snapshot.make_canary(model, params, thr, candidates, 64, seed)
    import torch

    meta = {
        "version": version,
        "arch": a,
        "data": {"benign_label": "BENIGN"},
        "env": {"torch_version": torch.__version__, "python_version": "test"},
    }
    d = base / version
    snapshot.save(
        d,
        state_dict=model.state_dict(),
        params=params,
        threshold={"value": thr},
        canary=canary,
        meta=meta,
    )
    return d


@pytest.fixture(scope="session")
def built(tmp_path_factory) -> dict[str, Path]:
    base = tmp_path_factory.mktemp("built")
    return {
        v: build_snapshot(base, v, seed) for v, seed in (("ae-v1", 1), ("ae-v2", 2))
    }


@pytest.fixture
def store(tmp_path, built):
    """FTP server with ae-v1 and ae-v2 published (LATEST = ae-v2)."""
    root = tmp_path / "ftp"
    (root / "snapshots").mkdir(parents=True)
    auth = DummyAuthorizer()
    auth.add_user(*PUB, str(root), "elradfmw")
    auth.add_user(*READ, str(root), "elr")
    handler = type("Handler", (FTPHandler,), {"authorizer": auth})
    srv = FTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(
        target=srv.serve_forever, kwargs={"timeout": 0.05}, daemon=True
    )
    thread.start()
    port = srv.address[1]
    target = snapshot_io.Target("127.0.0.1", port, "/snapshots", *PUB, timeout=2)
    for v in ("ae-v1", "ae-v2"):
        snapshot_io.publish(built[v], target)
    yield {
        "root": root / "snapshots",
        "port": port,
        "uri": f"ftp://127.0.0.1:{port}/snapshots",
    }
    srv.close_all()
    thread.join(timeout=2)


@pytest.fixture
def cfg(tmp_path, store, monkeypatch) -> Config:
    monkeypatch.setenv("FTP_USER", READ[0])
    monkeypatch.setenv("FTP_PASSWORD", READ[1])
    data = tmp_path / "data"
    data.mkdir()
    return Config(
        role="b",
        train_on_start=False,
        load_on_start=False,
        model_uri=f"{store['uri']}/LATEST",
        snapshot_dir=tmp_path / "snapshots",
        data_dir=data,
        fetch_retries=1,
        fetch_timeout_s=2.0,
        selftest_interval_s=0.2,
        selftest_timeout_s=0.5,
        selftest_max_age_s=1.0,
        bad_input_min_requests=5,
        torch_threads=1,
        debug_faults=True,
    )


@pytest.fixture
def make_client():
    clients = []

    def _make(cfg: Config, **overrides) -> TestClient:
        c = TestClient(create_app(replace(cfg, **overrides)))
        c.__enter__()  # runs the lifespan (start-up task)
        clients.append(c)
        return c

    yield _make
    for c in clients:
        c.__exit__(None, None, None)


def wait_for(fn, timeout: float = 10.0, interval: float = 0.05):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        result = fn()
        if result:
            return result
        time.sleep(interval)
    raise AssertionError("condition not met in time")


def record(seed: int = 0, attack: bool = False) -> dict:
    return dict(zip(FEATURES, synthetic(1, seed, attack)[0].tolist(), strict=True))


def damage_on_server(store, version: str, name: str = "model.pt") -> None:
    p = store["root"] / version / name
    data = bytearray(p.read_bytes())
    data[len(data) // 2] ^= 0xFF
    p.write_bytes(bytes(data))
