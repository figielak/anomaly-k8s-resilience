"""Unit tests of the experiment tools that need no cluster: state checks and event parsing."""

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from experiments import run_experiment as rx
from experiments import watcher


def pod(role, ready=True, started=True, deleting=False, app="ad", restarts=0):
    meta = {"name": f"{role}-1", "labels": {"app": app}}
    if app == "ad":
        meta["labels"]["role"] = role
    if deleting:
        meta["deletionTimestamp"] = "2026-12-20T00:00:00Z"
    return {
        "metadata": meta,
        "spec": {"nodeName": "w1"},
        "status": {
            "phase": "Running",
            "conditions": [{"type": "Ready", "status": "True" if ready else "False"}],
            "containerStatuses": [{"started": started, "restartCount": restarts}],
        },
    }


CTRL = pod("controller", app="failover-controller")


@pytest.mark.parametrize("strategy", ["zero", "cold"])
def test_one_copy_strategies(strategy):
    assert rx.stable(strategy, [pod("a")])[0]
    assert not rx.stable(strategy, [pod("a", ready=False)])[0]
    assert not rx.stable(strategy, [pod("a"), pod("b")])[0]  # B left over


def test_hot_needs_both_ready():
    assert rx.stable("hot", [pod("a"), pod("b")])[0]
    assert not rx.stable("hot", [pod("a"), pod("b", ready=False)])[0]


def test_terminating_pod_is_never_stable():
    assert not rx.stable("hot", [pod("a"), pod("b"), pod("a", deleting=True)])[0]


def test_warm_needs_empty_b_and_armed_controller(monkeypatch):
    logs = {"text": ""}
    monkeypatch.setattr(rx, "kubectl", lambda *a, **k: logs["text"])
    ps = [pod("a"), pod("b", ready=False), CTRL]
    assert rx.stable("warm", ps) == (False, "controller not armed yet")
    logs["text"] = '{"event": "a_healthy"}\n'
    assert rx.stable("warm", ps)[0]
    # B already loaded (left over from the previous failover) -> not the start state
    assert not rx.stable("warm", [pod("a"), pod("b"), CTRL])[0]
    # B not started yet
    assert not rx.stable("warm", [pod("a"), pod("b", False, False), CTRL])[0]


def test_json_events_keeps_only_timed_events():
    text = "\n".join(
        [
            "INFO uvicorn started",
            json.dumps({"t_mono": 1.0, "event": "model_ready", "pod": "a"}),
            "{not json",
            json.dumps({"no": "event"}),
        ]
    )
    ev = rx.json_events(text)
    assert [e["event"] for e in ev] == ["model_ready"]
    assert ev[0]["source"] == "pod"


def test_watcher_pod_state():
    s = watcher.pod_state(pod("b", ready=False, restarts=2))
    assert s == {
        "node": "w1",
        "started": True,
        "ready": False,
        "deleting": False,
        "restarts": 2,
        "phase": "Running",
    }


def test_watcher_stream_decodes_pretty_printed_objects(monkeypatch):
    objs = [{"type": "ADDED", "object": {"a": i}} for i in range(3)]
    text = "".join(json.dumps(o, indent=2) + "\n" for o in objs)

    class FakeProc:
        stdout = iter(text.splitlines(keepends=True))

        def terminate(self):
            pass

    monkeypatch.setattr(watcher.subprocess, "Popen", lambda *a, **k: FakeProc())
    assert list(watcher.stream(["pods"])) == objs
