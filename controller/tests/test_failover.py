"""Unit tests of the failover-controller: decision logic and the call to B (no cluster)."""

import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from controller.failover import (
    ClusterView,
    Config,
    Detector,
    Failover,
    PodView,
    pick_standby,
)

NODES = {"w1": True, "w2": True}


def a(name="ad-a-1", ready=True, deleting=False, node="w1"):
    return PodView(name=name, ready=ready, deleting=deleting, node=node)


def names(events):
    return [e for e, _ in events]


# ---------------------------------------------------------------------- Detector
def test_not_armed_before_a_was_healthy():
    d = Detector(grace_s=1.0)
    ev, fire = d.update([a(ready=False)], NODES, now=0.0)
    assert (ev, fire) == ([], False)
    ev, fire = d.update([a(ready=False)], NODES, now=10.0)
    assert not fire  # a fresh deployment never triggers a failover


def test_deleted_pod_triggers_at_once():
    d = Detector(grace_s=1.0)
    assert names(d.update([a()], NODES, 0.0)[0]) == ["a_healthy"]
    ev, fire = d.update([a(deleting=True), a("ad-a-2", ready=False)], NODES, 5.0)
    assert fire
    assert names(ev) == ["a_unhealthy", "failover_detected"]
    assert ev[1][1]["reason"] == "a_deleted"


def test_pod_gone_from_the_list_counts_as_deleted():
    d = Detector(grace_s=1.0)
    d.update([a()], NODES, 0.0)
    ev, fire = d.update([], NODES, 1.0)
    assert fire and ev[-1][1]["reason"] == "a_deleted"


def test_not_ready_waits_for_grace():
    d = Detector(grace_s=1.0)
    d.update([a()], NODES, 0.0)
    ev, fire = d.update([a(ready=False)], NODES, 10.0)
    assert names(ev) == ["a_unhealthy"] and not fire
    assert d.update([a(ready=False)], NODES, 10.5) == ([], False)
    ev, fire = d.update([a(ready=False)], NODES, 11.0)
    assert fire and ev[0][1]["reason"] == "a_not_ready"
    assert ev[0][1]["since_unhealthy_ms"] == 1000.0


def test_short_blip_does_not_trigger():
    d = Detector(grace_s=1.0)
    d.update([a()], NODES, 0.0)
    d.update([a(ready=False)], NODES, 1.0)
    ev, fire = d.update([a()], NODES, 1.5)  # back within the grace period
    assert not fire and names(ev) == ["a_healthy"]
    assert ev[0][1]["after_outage_ms"] == 500.0


def test_node_not_ready_triggers_at_once():
    d = Detector(grace_s=1.0)
    d.update([a()], NODES, 0.0)
    # the kubelet is gone: the pod may still look Ready, the node does not
    ev, fire = d.update([a()], {"w1": False, "w2": True}, 2.0)
    assert fire and ev[-1][1]["reason"] == "a_node_not_ready"


def test_escalation_from_not_ready_to_deleted():
    d = Detector(grace_s=5.0)
    d.update([a()], NODES, 0.0)
    assert d.update([a(ready=False)], NODES, 1.0)[1] is False
    ev, fire = d.update([a(ready=False, deleting=True)], NODES, 1.2)
    assert fire and ev[-1][1]["reason"] == "a_deleted"


def test_one_failover_per_outage_then_rearm():
    d = Detector(grace_s=1.0)
    d.update([a()], NODES, 0.0)
    assert d.update([], NODES, 1.0)[1] is True
    assert d.update([], NODES, 2.0) == ([], False)  # still down: no second trigger
    assert d.update([a("ad-a-2")], NODES, 9.0)[1] is False  # A is back: re-armed
    assert d.update([], NODES, 20.0)[1] is True  # next failure triggers again


def test_any_healthy_replica_is_enough():
    d = Detector(grace_s=1.0)
    d.update([a()], NODES, 0.0)
    ev, fire = d.update([a(deleting=True), a("ad-a-2", node="w2")], NODES, 1.0)
    assert not fire and ev == []


# ---------------------------------------------------------------------- choosing B
def test_pick_standby_skips_unusable_pods():
    pods = [
        PodView("b-3", False, False, "w2", ip=None, started=False),  # pending
        PodView("b-2", False, True, "w2", ip="10.0.0.2", started=True),  # deleting
        PodView("b-1", False, False, "w2", ip="10.0.0.1", started=True),
    ]
    assert pick_standby(pods).name == "b-1"
    assert pick_standby(pods[:2]) is None


# ---------------------------------------------------------------------- calling B
class FakeB:
    """Minimal container B: /readyz 503 until /admin/load-model succeeds."""

    def __init__(self, fail_loads: int = 0) -> None:
        self.fail_loads = fail_loads
        self.loaded = False
        self.load_bodies: list[dict] = []
        fake = self

        class H(BaseHTTPRequestHandler):
            def _reply(self, code: int, body: dict) -> None:
                data = json.dumps(body).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                if fake.loaded:
                    self._reply(200, {"status": "ready", "model_version": "ae-v1"})
                else:
                    self._reply(503, {"status": "no model"})

            def do_POST(self):
                n = int(self.headers.get("Content-Length", 0))
                fake.load_bodies.append(json.loads(self.rfile.read(n) or b"{}"))
                if fake.fail_loads > 0:
                    fake.fail_loads -= 1
                    self._reply(503, {"detail": "model store unavailable"})
                    return
                fake.loaded = True
                self._reply(200, {"version": "ae-v1", "total_ms": 170.0})

            def log_message(self, *args):
                pass

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.srv.shutdown()


@pytest.fixture
def fake_b():
    b = FakeB()
    yield b
    b.close()


def setup(b: FakeB, **cfg):
    c = Config(b_port=b.port, retry_s=0.01, retry_max_s=0.02, **cfg)
    view = ClusterView()
    view.b["ad-b-1"] = PodView("ad-b-1", False, False, "w2", "127.0.0.1", True)
    det = Detector(1.0)
    det.update([a()], NODES, 0.0)
    det.update([], NODES, 1.0)  # A deleted -> fired
    return Failover(c, view, det), det


def test_failover_loads_b(fake_b, capsys):
    f, _ = setup(fake_b)
    f.run()
    assert fake_b.loaded
    assert fake_b.load_bodies == [{"uri": None}]  # B uses its own MODEL_URI
    out = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert [e["event"] for e in out] == ["failover_triggered", "failover_done"]
    assert out[1]["version"] == "ae-v1" and out[1]["b_total_ms"] == 170.0


def test_failover_retries_until_b_loads(capsys):
    b = FakeB(fail_loads=2)
    try:
        f, _ = setup(b, model_uri="ftp://model-store:21/snapshots/ae-v1")
        f.run()
        assert b.loaded and len(b.load_bodies) == 3
        assert b.load_bodies[0] == {"uri": "ftp://model-store:21/snapshots/ae-v1"}
        evs = [json.loads(x)["event"] for x in capsys.readouterr().out.splitlines()]
        assert evs.count("failover_load_failed") == 2 and evs[-1] == "failover_done"
    finally:
        b.close()


def test_b_already_ready_is_not_reloaded(fake_b, capsys):
    fake_b.loaded = True
    f, _ = setup(fake_b)
    f.run()
    assert fake_b.load_bodies == []
    assert '"standby_already_ready"' in capsys.readouterr().out


def test_failover_cancelled_when_a_is_back(capsys):
    b = FakeB(fail_loads=10**6)
    try:
        f, det = setup(b)
        t = threading.Thread(target=f.run)
        t.start()
        det.update([a("ad-a-2")], NODES, 5.0)  # A healthy again -> stop trying
        t.join(timeout=5)
        assert not t.is_alive()
        assert '"failover_cancelled"' in capsys.readouterr().out
    finally:
        b.close()


def test_no_standby_pod(capsys):
    f, _ = setup(FakeB())
    f.view.b.clear()
    assert f.load_once(1) is False
    assert '"no_standby"' in capsys.readouterr().out
