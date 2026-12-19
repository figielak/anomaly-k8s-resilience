"""Service behaviour: B without a model, loading over FTP, fallback, watchdogs, input."""

from __future__ import annotations

import json
import math
import time

import numpy as np
import pytest
from app.schemas import FEATURES, RANGES, valid_rows
from conftest import ROOT, damage_on_server, record, wait_for

from model import snapshot_io

# --------------------------------------------------------------------------- B: no model


def test_waiting_b_is_alive_but_not_ready(cfg, make_client):
    c = make_client(cfg)
    assert c.get("/healthz").json() == {"status": "waiting for model"}
    r = c.get("/readyz")
    assert r.status_code == 503 and r.json()["status"] == "no model"
    assert c.post("/predict", json=record()).status_code == 503


def test_admin_load_model_makes_b_ready(cfg, make_client):
    c = make_client(cfg)
    r = c.post("/admin/load-model")
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["version"] == "ae-v2" and out["fallback"] is False  # LATEST
    assert {"fetch_download", "verify_sha", "load_weights", "canary"} <= set(
        out["timings_ms"]
    )
    assert c.get("/readyz").json() == {"status": "ready", "model_version": "ae-v2"}
    p = c.post("/predict", json=record()).json()
    assert p["model_version"] == "ae-v2" and p["anomaly"] is False
    assert c.post("/predict", json=record(attack=True)).json()["anomaly"] is True


def test_load_on_start_becomes_ready_by_itself(cfg, make_client):
    c = make_client(cfg, role="a", load_on_start=True)
    wait_for(lambda: c.get("/readyz").status_code == 200)
    stats = c.get("/stats").json()
    assert stats["model"]["version"] == "ae-v2"
    assert stats["startup"]["mode"] == "load"


def test_swap_to_another_version_without_restart(cfg, make_client):
    c = make_client(cfg)
    uptime_before = None
    for v in ("ae-v1", "ae-v2", "ae-v1"):
        r = c.post(
            "/admin/load-model", json={"uri": f"{cfg.model_uri.rsplit('/', 1)[0]}/{v}"}
        )
        assert r.json()["version"] == v
        assert c.post("/predict", json=record()).json()["model_version"] == v
        s = c.get("/stats").json()
        assert uptime_before is None or s["uptime_s"] >= uptime_before  # same process
        uptime_before = s["uptime_s"]
    assert c.get("/stats").json()["loads"] == {"ok": 3, "failed": 0}


# --------------------------------------------------------------------------- bad snapshots


def test_damaged_latest_falls_back_to_previous_version(cfg, store, make_client):
    damage_on_server(store, "ae-v2")
    c = make_client(cfg)
    out = c.post("/admin/load-model").json()
    assert out["version"] == "ae-v1" and out["fallback"] is True
    assert (
        out["rejected"][0]["reason"] == "sha"
        and out["rejected"][0]["version"] == "ae-v2"
    )


def test_incompatible_snapshot_falls_back_reason_version(cfg, store, make_client):
    d = store["root"] / "ae-v2"
    meta = json.loads((d / "meta.json").read_text())
    meta["env"]["torch_version"] = "1.13.1+cpu"
    (d / "meta.json").write_text(json.dumps(meta))
    snapshot_io.write_sums(d)  # consistent files: only the version check can catch it
    c = make_client(cfg)
    out = c.post("/admin/load-model").json()
    assert out["version"] == "ae-v1"
    assert out["rejected"][0]["reason"] == "version"


def test_no_fallback_when_disabled(cfg, store, make_client):
    damage_on_server(store, "ae-v2")
    c = make_client(cfg, snapshot_fallback=False)
    r = c.post("/admin/load-model")
    assert r.status_code == 503
    assert r.json()["attempts"][0]["reason"] == "sha"
    assert c.get("/readyz").status_code == 503


def test_all_versions_damaged_keeps_b_not_ready(cfg, store, make_client):
    damage_on_server(store, "ae-v1")
    damage_on_server(store, "ae-v2")
    c = make_client(cfg)
    r = c.post("/admin/load-model")
    assert r.status_code == 503
    assert [a["version"] for a in r.json()["attempts"]] == ["ae-v2", "ae-v1"]
    assert c.get("/readyz").status_code == 503
    assert c.get("/healthz").status_code == 200  # idle standby must not be restarted


def test_failed_load_keeps_the_current_model(cfg, store, make_client):
    c = make_client(cfg)
    c.post("/admin/load-model")
    r = c.post(
        "/admin/load-model", json={"uri": f"{cfg.model_uri.rsplit('/', 1)[0]}/ae-v9"}
    )
    assert r.status_code == 503
    assert c.get("/readyz").json()["model_version"] == "ae-v2"


def test_store_down_b_stays_not_ready(cfg, make_client):
    c = make_client(cfg, model_uri="ftp://127.0.0.1:1/snapshots/LATEST")
    r = c.post("/admin/load-model")
    assert r.status_code == 503
    assert r.json()["attempts"][0]["reason"] == "connect"
    assert c.get("/readyz").status_code == 503


def test_load_on_start_retries_until_the_store_works(cfg, store, make_client):
    good = cfg.model_uri
    c = make_client(cfg, load_on_start=True, model_uri="ftp://127.0.0.1:1/snapshots/LATEST",
                    start_retry_s=0.05, start_retry_max_s=0.1)  # fmt: skip
    time.sleep(0.3)
    assert c.get("/readyz").status_code == 503
    assert c.get("/healthz").status_code == 200
    # the pod does not crash-loop while the store is down: it keeps retrying in place
    assert c.post("/admin/load-model", json={"uri": good}).status_code == 200


# --------------------------------------------------------------------------- watchdogs


def test_hung_model_fails_readiness_then_liveness(cfg, make_client):
    c = make_client(cfg)
    c.post("/admin/load-model")
    assert c.post("/debug/hang-model", params={"seconds": 3}).status_code == 202
    wait_for(lambda: c.get("/readyz").status_code == 503, timeout=3)
    assert c.get("/readyz").json()["status"] == "selftest failing"
    wait_for(lambda: c.get("/healthz").status_code == 503, timeout=3)
    assert c.post("/predict", json=record()).status_code == 503


def test_bad_input_raises_alarm_but_pod_stays_in_traffic(cfg, make_client):
    c = make_client(cfg)
    c.post("/admin/load-model")
    for _ in range(10):
        assert c.post("/predict", json={"Rate": "fast"}).status_code == 422
    s = c.get("/stats").json()
    assert s["bad_input"]["alarm"] is True and s["counters"]["rejected_422"] == 10
    assert c.get("/readyz").status_code == 200
    assert c.get("/healthz").status_code == 200


# --------------------------------------------------------------------------- input


@pytest.mark.parametrize(
    "change",
    [
        lambda r: r.pop("Rate"),  # missing feature
        lambda r: r.update(Label="BENIGN"),  # unknown key
        lambda r: r.update(TCP=1.5),  # fraction above 1
        lambda r: r.update(Number=0),  # no packets in a window
        lambda r: r.update(Rate=-1),  # negative rate
        lambda r: r.update({"Time_To_Live": 300}),  # TTL above 255
        lambda r: r.update(IAT="0.1"),  # string
        lambda r: r.update(HTTP=True),  # boolean
    ],
)
def test_invalid_record_is_422(cfg, make_client, change):
    c = make_client(cfg)
    c.post("/admin/load-model")
    r = record()
    change(r)
    assert c.post("/predict", json=r).status_code == 422


def test_nan_and_garbage_are_422_not_500(cfg, make_client):
    c = make_client(cfg)
    c.post("/admin/load-model")
    body = json.dumps(record()).replace('"Rate": ', '"Rate": NaN, "x": ', 1)
    assert (
        c.post(
            "/predict", content=body, headers={"content-type": "application/json"}
        ).status_code
        == 422
    )
    assert (
        c.post(
            "/predict",
            content=b"\xff\xfe\x00",
            headers={"content-type": "application/json"},
        ).status_code
        == 422
    )


def test_unusual_but_possible_value_reaches_the_model(cfg, make_client):
    c = make_client(cfg)
    c.post("/admin/load-model")
    r = record()
    r["Rate"] = 1e9  # huge but physically possible: an anomaly, not invalid input
    p = c.post("/predict", json=r)
    assert p.status_code == 200 and p.json()["anomaly"] is True


def test_list_of_records(cfg, make_client):
    c = make_client(cfg)
    c.post("/admin/load-model")
    out = c.post("/predict", json=[record(1), record(2, attack=True)]).json()
    assert [x["anomaly"] for x in out["results"]] == [False, True]


def test_batch_scores_csv_from_data_dir(cfg, make_client):
    sub = cfg.data_dir / "ciciot2023"
    sub.mkdir()
    rows = [record(i) for i in range(5)] + [record(9, attack=True)]
    lines = [",".join([*FEATURES, "Label"])]
    lines += [",".join([*(str(r[f]) for f in FEATURES), "BENIGN"]) for r in rows[:5]]
    lines.append(",".join([*(str(rows[5][f]) for f in FEATURES), "DDOS-X"]))
    lines.append(",".join(["-1"] * len(FEATURES) + ["BENIGN"]))  # invalid row
    (sub / "test.csv").write_text("\n".join(lines) + "\n")
    c = make_client(cfg)
    c.post("/admin/load-model")
    out = c.post("/batch", params={"file": "ciciot2023/test.csv"}).json()
    assert out["valid"] == 6 and out["invalid"] == 1
    assert out["vs_labels"]["tp"] == 1
    assert c.post("/batch", params={"file": "../etc/passwd"}).status_code == 400


# --------------------------------------------------------------------------- schema vs data


def test_feature_order_matches_dataset():
    stats = json.loads((ROOT / "data" / "stats.json").read_text())
    assert stats["features"] == FEATURES


def test_validation_accepts_every_real_record():
    test_csv = ROOT / "data" / "ciciot2023" / "test.csv"
    if not test_csv.is_file():
        pytest.skip("data/ciciot2023/test.csv not prepared")
    pd = pytest.importorskip("pandas")
    x = pd.read_csv(test_csv, usecols=FEATURES)[FEATURES].to_numpy(np.float64)
    assert valid_rows(x).all(), f"{int((~valid_rows(x)).sum())} real rows rejected"


def test_ranges_are_semantic():
    assert set(RANGES) == set(FEATURES)
    assert all(lo >= 0 for lo, _ in RANGES.values())
    assert math.isinf(RANGES["Rate"][1])  # no artificial cap: huge rates are anomalies
