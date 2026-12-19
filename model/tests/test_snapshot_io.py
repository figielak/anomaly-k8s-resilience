"""FTP publish/fetch against a real pyftpdlib server on 127.0.0.1 (no cluster needed).

Run from the repo root:  pytest model/tests
"""

from __future__ import annotations

import json
import os
import sys
import threading
from pathlib import Path

import pytest

pyftpdlib = pytest.importorskip("pyftpdlib")
from pyftpdlib.authorizers import DummyAuthorizer
from pyftpdlib.handlers import FTPHandler
from pyftpdlib.servers import FTPServer

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from model import snapshot_io as sio

PUB, READ = ("publisher", "pub-pass"), ("reader", "read-pass")


@pytest.fixture
def server(tmp_path):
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
    yield {"root": root, "port": srv.address[1]}
    srv.close_all()
    thread.join(timeout=2)


def target(server, who=PUB) -> sio.Target:
    return sio.Target("127.0.0.1", server["port"], "/snapshots", *who, timeout=2)


def fake_snapshot(base: Path, version: str) -> Path:
    d = base / version
    d.mkdir(parents=True)
    for name in sio.FILES:
        if name != "meta.json":
            (d / name).write_bytes(os.urandom(2048))
    (d / "meta.json").write_text(json.dumps({"version": version}))
    sio.write_sums(d)
    return d


def test_publish_then_fetch_latest_is_identical(server, tmp_path):
    src = fake_snapshot(tmp_path / "local", "ae-v1")
    out = sio.publish(src, target(server))
    assert out["version"] == "ae-v1" and out["bytes"] > 8000
    got = sio.fetch(target(server, READ), sio.LATEST, tmp_path / "dest")
    assert got["version"] == "ae-v1" and got["attempts"] == 1
    for name in (*sio.FILES, sio.SUMS):
        assert (Path(got["path"]) / name).read_bytes() == (src / name).read_bytes()
    assert set(got["timings_ms"]) == {"connect", "resolve", "download", "verify_sha"}
    assert not list((tmp_path / "dest").glob(".tmp-*"))


def test_published_version_is_immutable(server, tmp_path):
    src = fake_snapshot(tmp_path / "local", "ae-v1")
    sio.publish(src, target(server))
    with pytest.raises(sio.TransferError) as e:
        sio.publish(src, target(server))
    assert e.value.reason == "exists"


def test_reader_cannot_publish(server, tmp_path):
    src = fake_snapshot(tmp_path / "local", "ae-v1")
    with pytest.raises(sio.TransferError) as e:
        sio.publish(src, target(server, READ))
    assert e.value.reason == "denied"
    assert sio.versions(target(server, READ)) == []


def test_latest_follows_newest_and_old_versions_stay(server, tmp_path):
    for v in ("ae-v1", "ae-v2", "ae-v10"):
        sio.publish(fake_snapshot(tmp_path / "local", v), target(server))
    assert (server["root"] / "snapshots" / "LATEST").read_text().strip() == "ae-v10"
    assert sio.versions(target(server, READ)) == ["ae-v1", "ae-v2", "ae-v10"]
    got = sio.fetch(target(server, READ), "ae-v1", tmp_path / "dest")
    assert got["version"] == "ae-v1"


def test_no_latest_option_keeps_pointer(server, tmp_path):
    sio.publish(fake_snapshot(tmp_path / "local", "ae-v1"), target(server))
    sio.publish(
        fake_snapshot(tmp_path / "local", "ae-v2"), target(server), update_latest=False
    )
    assert (server["root"] / "snapshots" / "LATEST").read_text().strip() == "ae-v1"


def test_missing_version_is_not_found_without_retries(server, tmp_path):
    with pytest.raises(sio.TransferError) as e:
        sio.fetch(
            target(server, READ), "ae-v9", tmp_path / "dest", retries=3, backoff_s=5
        )
    assert (
        e.value.reason == "not_found"
    )  # returned at once: backoff of 5 s would time out


def test_damaged_file_on_server_is_rejected(server, tmp_path):
    sio.publish(fake_snapshot(tmp_path / "local", "ae-v1"), target(server))
    weights = server["root"] / "snapshots" / "ae-v1" / "model.pt"
    data = bytearray(weights.read_bytes())
    data[100] ^= 0xFF
    weights.write_bytes(bytes(data))
    with pytest.raises(sio.IntegrityError):
        sio.fetch(target(server, READ), sio.LATEST, tmp_path / "dest")
    assert not (tmp_path / "dest" / "ae-v1").exists()


def test_server_down_gives_connect_error_after_retries(tmp_path):
    t = sio.Target(
        "127.0.0.1", 1, "/snapshots", *READ, timeout=0.5
    )  # nothing listens on port 1
    with pytest.raises(sio.TransferError) as e:
        sio.fetch(t, sio.LATEST, tmp_path / "dest", retries=2, backoff_s=0.01)
    assert e.value.reason == "connect"


def test_leftover_of_interrupted_upload_is_cleaned(server, tmp_path):
    leftover = server["root"] / "snapshots" / ".tmp-ae-v1"
    leftover.mkdir()
    (leftover / "model.pt").write_bytes(b"half")
    sio.publish(fake_snapshot(tmp_path / "local", "ae-v1"), target(server))
    assert not leftover.exists()
    assert (server["root"] / "snapshots" / "ae-v1" / "SHA256SUMS").is_file()


def test_refuses_to_publish_damaged_local_snapshot(server, tmp_path):
    src = fake_snapshot(tmp_path / "local", "ae-v1")
    (src / "threshold.json").write_bytes(b"changed")
    with pytest.raises(sio.IntegrityError):
        sio.publish(src, target(server))
    assert sio.versions(target(server)) == []


def test_parse_uri_reads_credentials_from_env(monkeypatch):
    monkeypatch.setenv("FTP_USER", "reader")
    monkeypatch.setenv("FTP_PASSWORD", "secret")
    t, ref = sio.parse_uri("ftp://model-store:21/snapshots/LATEST")
    assert (t.host, t.port, t.root, t.user, t.password, ref) == (
        "model-store",
        21,
        "/snapshots",
        "reader",
        "secret",
        "LATEST",
    )
    assert sio.parse_uri("ftp://model-store/snapshots")[1] is None
