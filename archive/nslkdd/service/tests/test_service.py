import json
import socket

import pytest
from conftest import ATTACK, NORMAL, make_client, wait_for

from app.schemas import FEATURES

JSON = {"Content-Type": "application/json"}


# ------------------------------------------------------------------ startup / probes
def test_readyz_only_after_model_loaded():
    with make_client(startup_delay_s=0.5) as c:
        assert c.get("/readyz").status_code == 503  # still loading
        assert c.get("/healthz").status_code == 200  # but alive: no reason to restart
        assert c.post("/predict", json=NORMAL).status_code == 503
        wait_for(c, "/readyz", 200)
        assert c.get("/stats").json()["startup"]["model_load_ms"] is not None


# ------------------------------------------------------------------ predict
def test_predict_normal(client):
    r = client.post("/predict", json=NORMAL)
    assert r.status_code == 200
    body = r.json()
    assert body["anomaly"] is False
    assert body["score"] < body["threshold"]
    assert body["pod"] == socket.gethostname()


def test_predict_attack(client):
    body = client.post("/predict", json=ATTACK).json()
    assert body["anomaly"] is True
    assert body["score"] > body["threshold"]


def test_predict_list(client):
    body = client.post("/predict", json=[NORMAL, ATTACK]).json()
    assert [r["anomaly"] for r in body["results"]] == [False, True]
    assert body["pod"] == socket.gethostname()


# ------------------------------------------------------------------ invalid input -> 422
def _with(**changes) -> bytes:
    return json.dumps({**NORMAL, **changes}).encode()  # json.dumps writes NaN/Infinity


def _without(field: str) -> bytes:
    return json.dumps({k: v for k, v in NORMAL.items() if k != field}).encode()


BAD_INPUTS = {
    "missing field": _without("src_bytes"),
    "NaN": _with(serror_rate=float("nan")),
    "Infinity": _with(serror_rate=float("inf")),
    "string instead of number": _with(src_bytes="491"),
    "bool instead of flag": _with(land=True),
    "fraction in integer field": _with(src_bytes=491.5),
    "negative count": _with(duration=-1),
    "rate above 1": _with(serror_rate=1.5),
    "count above 511": _with(count=600),
    "unknown category": _with(service="quic"),
    "extra field": _with(label="normal"),
    "random bytes": b"\x8f\x00\xffgarbage{",
    "empty list": b"[]",
    "too many records": json.dumps([NORMAL] * 1001).encode(),
}


@pytest.mark.parametrize("payload", BAD_INPUTS.values(), ids=BAD_INPUTS.keys())
def test_invalid_input_rejected(client, payload):
    r = client.post("/predict", content=payload, headers=JSON)
    assert r.status_code == 422
    assert all("input" not in e for e in r.json()["detail"])  # no echo of the bad data
    stats = client.get("/stats").json()
    assert stats["counters"]["rejected_422"] == 1
    assert stats["bad_input"]["bad_in_window"] == 1  # every kind reaches the watchdog


def test_bad_input_alarm_without_restart_or_unready():
    with make_client(bad_input_min_requests=10, bad_input_alarm_ratio=0.2) as c:
        wait_for(c, "/readyz", 200)
        for _ in range(5):
            assert c.post("/predict", json=NORMAL).status_code == 200
        for _ in range(10):
            c.post("/predict", content=_with(serror_rate=7), headers=JSON)
        bad = c.get("/stats").json()["bad_input"]
        assert bad["alarm"] is True and bad["alarms_raised"] == 1
        # The rule: bad data -> alarm only. Still alive, still in traffic, still scoring.
        assert c.get("/healthz").status_code == 200
        assert c.get("/readyz").status_code == 200
        assert c.post("/predict", json=ATTACK).json()["anomaly"] is True


# ------------------------------------------------------------------ application watchdog
FAST_WATCHDOG = dict(
    debug_faults=True,
    selftest_interval_s=0.1,
    selftest_timeout_s=0.1,
    selftest_max_age_s=0.5,
    predict_lock_timeout_s=0.1,
)


def test_hung_model_detected_by_selftest():
    """F4b: HTTP answers, the model does not. Only the self-test can notice."""
    with make_client(**FAST_WATCHDOG) as c:
        wait_for(c, "/readyz", 200)
        assert c.post("/debug/hang-model?seconds=1.5").status_code == 202
        assert c.get("/").status_code == 200  # HTTP itself is fine
        assert c.post("/predict", json=NORMAL).status_code == 503  # model lock timeout
        wait_for(c, "/readyz", 503, timeout=1)  # first failed self-test -> out of traffic
        wait_for(c, "/healthz", 503, timeout=2)  # stale self-test -> liveness would restart
        # The hang ends after 1.5 s: a shorter hang than the liveness budget heals itself.
        wait_for(c, "/healthz", 200, timeout=3)
        wait_for(c, "/readyz", 200, timeout=1)
        assert c.get("/stats").json()["selftest"]["failures"] > 0


def test_readiness_ignores_selftest_when_disabled():
    with make_client(**FAST_WATCHDOG, ready_requires_selftest=False) as c:
        wait_for(c, "/readyz", 200)
        c.post("/debug/hang-model?seconds=1")
        wait_for(c, "/healthz", 503, timeout=2)
        assert c.get("/readyz").status_code == 200  # original plan: only liveness reacts


def test_debug_endpoints_off_by_default(client):
    assert client.post("/debug/leak?mb=1").status_code == 404


# ------------------------------------------------------------------ batch (/data volume)
def _csv_row(rec: dict, label: str) -> str:
    return ",".join(str(rec[f]) for f in FEATURES) + f",{label},21"


def test_batch_scores_file_from_data_dir(tmp_path):
    (tmp_path / "sample.txt").write_text(
        "\n".join([_csv_row(NORMAL, "normal"), _csv_row(ATTACK, "neptune"), "1,2,broken"]) + "\n"
    )
    with make_client(data_dir=tmp_path) as c:
        wait_for(c, "/readyz", 200)
        body = c.post("/batch?file=sample.txt").json()
        assert (body["rows"], body["valid"], body["invalid"], body["anomalies"]) == (3, 2, 1, 1)
        assert body["vs_labels"] == {
            "tp": 1, "fp": 0, "tn": 1, "fn": 0, "precision": 1.0, "recall": 1.0,
        }
        assert c.post("/batch?file=../etc/passwd").status_code == 400  # only files in /data
        assert c.post("/batch?file=missing.txt").status_code == 404
