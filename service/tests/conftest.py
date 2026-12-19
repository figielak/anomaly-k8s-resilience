"""Test setup: run the service in-process against the real model files in archive/nslkdd/model/.

Run from the repo root:  pytest service/tests
"""

import json
import os
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
# Same layout as in the image: MODEL_DIR has the artifacts, preprocess.py is importable.
os.environ.setdefault("MODEL_DIR", str(ROOT / "archive" / "nslkdd" / "model"))
sys.path.insert(0, str(ROOT / "archive" / "nslkdd" / "model"))
sys.path.insert(0, str(ROOT / "service"))

from fastapi.testclient import TestClient  # noqa: E402

from app.config import Config  # noqa: E402
from app.main import create_app  # noqa: E402

# First normal record of KDDTrain+ (score ~0.07 x threshold) - also the canary.
NORMAL = json.loads((ROOT / "service" / "app" / "canary.json").read_text())
# A "neptune" (SYN flood) record from KDDTrain+ (score ~11 x threshold).
ATTACK = {
    **NORMAL,
    "service": "private", "flag": "S0", "src_bytes": 0, "count": 123, "srv_count": 6,
    "serror_rate": 1.0, "srv_serror_rate": 1.0, "same_srv_rate": 0.05, "diff_srv_rate": 0.07,
    "dst_host_count": 255, "dst_host_srv_count": 26, "dst_host_same_srv_rate": 0.1,
    "dst_host_diff_srv_rate": 0.05, "dst_host_same_src_port_rate": 0.0,
    "dst_host_serror_rate": 1.0, "dst_host_srv_serror_rate": 1.0, "dst_host_rerror_rate": 0.0,
}


def make_client(**overrides) -> TestClient:
    return TestClient(create_app(Config(model_dir=ROOT / "archive" / "nslkdd" / "model", **overrides)))


def wait_for(client: TestClient, path: str, code: int, timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if client.get(path).status_code == code:
            return
        time.sleep(0.02)
    raise AssertionError(f"{path} did not return {code} within {timeout} s")


@pytest.fixture
def client():
    with make_client() as c:
        wait_for(c, "/readyz", 200)
        yield c
