"""Snapshot round trip and rejection reasons, on a small synthetic dataset.

No CIC-IoT2023 needed: the tests build a tiny snapshot in a temp directory.
Run from the repo root:  pytest model/tests
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pytest
import torch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from model import ae, preprocess, snapshot
from model.train import train_ae

FEATURES = ["Rate", "Telnet", "ack_flag_number", "Tot sum", "IAT", "Number"]


def make_data(n: int, seed: int) -> np.ndarray:
    rng = np.random.default_rng(seed)
    return np.column_stack(
        [
            rng.lognormal(5, 1, n),  # Rate: heavy tail -> log1p
            np.zeros(n),  # Telnet: constant on benign data
            rng.uniform(0.5, 1.0, n),  # fraction in [0, 1] -> linear
            rng.lognormal(8, 1, n),  # Tot sum
            rng.exponential(0.01, n),  # IAT
            np.full(n, 10.0),  # Number: constant
        ]
    )


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    torch.manual_seed(0)
    raw = make_data(600, seed=1)
    raw_fit, raw_val = raw[:500], raw[500:]
    params = preprocess.fit(raw_fit, FEATURES)
    a = ae.arch(len(FEATURES))
    model, _ = train_ae(
        preprocess.transform(raw_fit, params),
        preprocess.transform(raw_val, params),
        a["layers"],
        epochs=3,
        batch_size=64,
        lr=1e-3,
        seed=42,
    )
    s_val = ae.scores(model, preprocess.transform(raw_val, params))
    thr = float(np.percentile(s_val, 99))
    attacks = make_data(100, seed=2) * np.array([50, 1, 0.1, 5, 1, 10])
    attacks[:, 1] = 1.0  # Telnet appears: never seen on benign data
    canary = snapshot.make_canary(
        model, params, thr, np.vstack([raw_val, attacks]), 64, seed=42
    )
    meta = {
        "version": "ae-test",
        "arch": a,
        "env": {"torch_version": torch.__version__, "python_version": "test"},
    }
    d = tmp_path_factory.mktemp("snapshots") / "ae-test"
    sizes = snapshot.save(
        d,
        state_dict=model.state_dict(),
        params=params,
        threshold={"value": thr},
        canary=canary,
        meta=meta,
    )
    return {
        "dir": d,
        "model": model,
        "params": params,
        "thr": thr,
        "raw": np.vstack([raw_val, attacks]),
        "sizes": sizes,
    }


def copy_of(built, tmp_path) -> Path:
    import shutil

    d = tmp_path / "copy"
    shutil.copytree(built["dir"], d)
    return d


def edit_json(d: Path, name: str, change) -> None:
    obj = json.loads((d / name).read_text())
    change(obj)
    (d / name).write_text(json.dumps(obj))
    snapshot.write_sums(d)  # a consistent but wrong snapshot: SHA alone cannot catch it


# --------------------------------------------------------------------------- happy path


def test_snapshot_has_all_files(built):
    assert sorted(p.name for p in built["dir"].iterdir()) == sorted(
        [*snapshot.FILES, snapshot.SUMS]
    )
    assert built["sizes"]["total"] < 1_000_000


def test_reload_gives_identical_scores(built):
    snap = snapshot.load(built["dir"])
    expected = ae.scores(
        built["model"], preprocess.transform(built["raw"], built["params"])
    )
    assert np.array_equal(snap.score(built["raw"]), expected)
    assert snap.threshold == built["thr"]
    assert set(snap.timings_ms) == {
        "verify_sha",
        "verify_version",
        "load_weights",
        "canary",
    }


def test_canary_contains_both_decisions(built):
    c = json.loads((built["dir"] / "canary.json").read_text())
    assert any(c["expected_anomaly"]) and not all(c["expected_anomaly"])


def test_save_never_overwrites(built):
    with pytest.raises(FileExistsError):
        snapshot.save(
            built["dir"], state_dict={}, params={}, threshold={}, canary={}, meta={}
        )


# --------------------------------------------------------------------------- preprocessing


def test_constant_features_do_not_divide_by_zero(built):
    p = built["params"]
    assert set(p["constant_in_fit"]) == {"Telnet", "Number"}
    z = preprocess.transform(built["raw"], p)
    assert np.isfinite(z).all()
    i = FEATURES.index("Telnet")
    assert p["range"][i] == 1.0
    assert z[-1, i] != 0.0  # a deviation from the constant stays visible


def test_log1p_only_for_values_above_one(built):
    assert set(built["params"]["log1p"]) == {"Rate", "Tot sum", "Number"}


# --------------------------------------------------------------------------- rejections


def test_flipped_byte_in_weights_is_rejected_sha(built, tmp_path):
    d = copy_of(built, tmp_path)
    data = bytearray((d / "model.pt").read_bytes())
    data[len(data) // 2] ^= 0xFF
    (d / "model.pt").write_bytes(bytes(data))
    with pytest.raises(snapshot.SnapshotError) as e:
        snapshot.load(d)
    assert e.value.reason == "sha"


def test_missing_file_is_rejected_sha(built, tmp_path):
    d = copy_of(built, tmp_path)
    (d / "canary.json").unlink()
    with pytest.raises(snapshot.SnapshotError) as e:
        snapshot.load(d)
    assert e.value.reason == "sha"


def test_other_torch_version_is_rejected_version(built, tmp_path):
    d = copy_of(built, tmp_path)
    edit_json(d, "meta.json", lambda m: m["env"].update(torch_version="1.13.1+cpu"))
    with pytest.raises(snapshot.SnapshotError) as e:
        snapshot.load(d)
    assert e.value.reason == "version"


def test_other_architecture_is_rejected_version(built, tmp_path):
    d = copy_of(built, tmp_path)
    edit_json(d, "meta.json", lambda m: m["arch"].update(layers=[7, 64, 16, 64, 7]))
    with pytest.raises(snapshot.SnapshotError) as e:
        snapshot.load(d)
    assert e.value.reason == "version"


def test_wrong_canary_expectation_is_rejected_canary(built, tmp_path):
    d = copy_of(built, tmp_path)
    edit_json(d, "canary.json", lambda c: c["expected_score"].__setitem__(0, 123.0))
    with pytest.raises(snapshot.SnapshotError) as e:
        snapshot.load(d)
    assert e.value.reason == "canary"


def test_changed_scaling_is_rejected_canary(built, tmp_path):
    """preprocess.json from another training would pass SHA and version, not the canary."""
    d = copy_of(built, tmp_path)
    edit_json(
        d, "preprocess.json", lambda p: p["range"].__setitem__(0, p["range"][0] * 2)
    )
    with pytest.raises(snapshot.SnapshotError) as e:
        snapshot.load(d)
    assert e.value.reason == "canary"


def test_broken_json_is_rejected_format(built, tmp_path):
    d = copy_of(built, tmp_path)
    (d / "threshold.json").write_text("{not json")
    snapshot.write_sums(d)
    with pytest.raises(snapshot.SnapshotError) as e:
        snapshot.load(d)
    assert e.value.reason == "format"
