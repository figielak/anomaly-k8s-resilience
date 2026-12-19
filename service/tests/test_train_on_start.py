"""Container A (TRAIN_ON_START=1): train from /data, publish to the store, serve.

The data is a small synthetic stand-in for data/ciciot2023/{train,test}.csv with a
matching stats.json (train.run refuses data whose sha256 differs from stats.json).
"""

import hashlib
import json
import logging
import os

import numpy as np
import pandas as pd
import pytest
from app.schemas import FEATURES
from conftest import PUB, READ, record, synthetic, wait_for

N_BENIGN_TRAIN = 3000  # 20% of it (600) is the validation part: >= 2 x canary size
N_ATTACK_TEST = 600  # canary candidates need 2 x 256 attacks


def _sha(p) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def _frame(x: np.ndarray, label: str) -> pd.DataFrame:
    df = pd.DataFrame(x, columns=FEATURES)
    df["Label"] = label
    return df


@pytest.fixture
def data_dir(cfg):
    sub = cfg.data_dir / "ciciot2023"
    sub.mkdir()
    train = pd.concat(
        [
            _frame(synthetic(N_BENIGN_TRAIN, 10), "BENIGN"),
            _frame(synthetic(200, 11, attack=True), "DDOS-X"),
        ]
    )
    test = pd.concat(
        [
            _frame(synthetic(300, 12), "BENIGN"),
            _frame(synthetic(N_ATTACK_TEST, 13, attack=True), "DDOS-X"),
        ]
    )
    train.to_csv(sub / "train.csv", index=False)
    test.to_csv(sub / "test.csv", index=False)
    stats = {
        "features": FEATURES,
        "benign_label": "BENIGN",
        "source": {
            "mirror": "synthetic",
            "revision": "test",
            "files": [{"name": "none"}],
        },
        "split": {"method": "synthetic", "test_size": 0.2, "seed": 42},
        "outputs": {n: {"sha256": _sha(sub / n)} for n in ("train.csv", "test.csv")},
    }
    (cfg.data_dir / "stats.json").write_text(json.dumps(stats))
    return cfg.data_dir


def test_a_trains_publishes_and_b_loads_the_same_model(
    cfg, store, data_dir, make_client, monkeypatch
):
    monkeypatch.setenv("FTP_USER", PUB[0])
    monkeypatch.setenv("FTP_PASSWORD", PUB[1])
    a = make_client(cfg, role="a", train_on_start=True, train_epochs=2)
    wait_for(lambda: a.get("/readyz").status_code == 200, timeout=60)

    s = a.get("/stats").json()
    assert s["startup"]["mode"] == "train" and s["startup"]["phase"] == "serving"
    assert s["model"]["version"] == "ae-v3"  # store had ae-v1, ae-v2
    assert (store["root"] / "LATEST").read_text().strip() == "ae-v3"
    assert (store["root"] / "ae-v3" / "model.pt").is_file()

    # B: same image, reader account, no training -> the very same decisions and scores
    monkeypatch.setenv("FTP_USER", READ[0])
    monkeypatch.setenv("FTP_PASSWORD", READ[1])
    b = make_client(cfg, role="b")
    assert b.post("/admin/load-model").json()["version"] == "ae-v3"
    batch = [record(i) for i in range(20)] + [record(i, attack=True) for i in range(20)]
    ra = a.post("/predict", json=batch).json()
    rb = b.post("/predict", json=batch).json()
    assert ra["threshold"] == rb["threshold"]
    assert [r["anomaly"] for r in ra["results"]] == [
        r["anomaly"] for r in rb["results"]
    ]
    np.testing.assert_allclose(
        [r["score"] for r in ra["results"]],
        [r["score"] for r in rb["results"]],
        atol=1e-6,
    )


def test_publish_failure_does_not_stop_serving(cfg, store, data_dir, make_client):
    # cfg uses the reader account: the upload is refused, the trained model still serves
    a = make_client(cfg, role="a", train_on_start=True, train_epochs=2)
    wait_for(lambda: a.get("/readyz").status_code == 200, timeout=60)
    assert a.get("/stats").json()["model"]["version"] == "ae-v3"
    assert (store["root"] / "LATEST").read_text().strip() == "ae-v2"
    assert not (store["root"] / "ae-v3").exists()


def test_training_without_data_exits_the_process(cfg, store, make_client, monkeypatch):
    exits = []
    monkeypatch.setattr(os, "_exit", exits.append)  # instead of killing pytest
    monkeypatch.setattr(logging, "shutdown", lambda: None)
    a = make_client(cfg, role="a", train_on_start=True, train_epochs=2)
    wait_for(lambda: exits, timeout=10)
    assert exits == [1]
    assert a.get("/readyz").status_code == 503
