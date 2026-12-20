"""Watcher: what Kubernetes did during an experiment, as timed events (JSON lines).

Follows two watch streams of the API server through kubectl (no extra libraries):
    pods of the service and the controller   -> pod_added, pod_scheduled, container_started,
                                                 pod_ready, pod_not_ready, pod_deleting,
                                                 pod_deleted, container_restarted
    EndpointSlice of Service "ad"            -> endpoints (the set of Ready pods that
                                                 receive traffic, logged whenever it changes)
Only CHANGES are logged, each with the time the watcher saw it:
    {"t_wall": ..., "t_mono": ..., "event": "pod_ready", "pod": "ad-b-...", "role": "b",
     "source": "watcher", "node": "ad-worker"}
t_mono = CLOCK_MONOTONIC of the host. kind nodes are containers on the same kernel, so it
is the same clock as t_mono in the prober CSV and in the service/controller events.

    python experiments/watcher.py --out /tmp/w.jsonl      # until Ctrl+C / SIGTERM
"""

from __future__ import annotations

import argparse
import json
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

POD_SELECTOR = "app in (ad,failover-controller)"
SLICE_SELECTOR = "kubernetes.io/service-name=ad"
PROCS: list[subprocess.Popen] = []  # kubectl watch processes, stopped on exit


class Out:
    def __init__(self, path: Path) -> None:
        self.f = path.open("a", buffering=1)
        self.lock = threading.Lock()

    def event(self, name: str, **fields: object) -> None:
        rec = {
            "t_wall": round(time.time(), 6),
            "t_mono": round(time.monotonic(), 6),
            "event": name,
            "source": "watcher",
            **fields,
        }
        with self.lock:
            self.f.write(json.dumps(rec) + "\n")


def stream(args: list[str]):
    """Yield watch events ({"type", "object"}) from `kubectl get ... -w -o json`.

    kubectl prints pretty-printed JSON objects one after another: decode them from a buffer.
    """
    proc = subprocess.Popen(
        ["kubectl", "get", *args, "--watch", "--output-watch-events", "-o", "json"],
        stdout=subprocess.PIPE,
        text=True,
        bufsize=1,
    )
    PROCS.append(proc)
    dec = json.JSONDecoder()
    buf = ""
    try:
        for line in proc.stdout:
            buf += line
            while True:
                stripped = buf.lstrip()
                if not stripped:
                    buf = ""
                    break
                try:
                    obj, end = dec.raw_decode(stripped)
                except ValueError:
                    break  # incomplete object: read more lines
                buf = stripped[end:]
                yield obj
    finally:
        proc.terminate()


def pod_state(pod: dict) -> dict:
    st = pod.get("status", {})
    conds = {c["type"]: c["status"] for c in st.get("conditions", [])}
    cs = st.get("containerStatuses") or []
    return {
        "node": pod.get("spec", {}).get("nodeName"),
        "started": bool(cs) and all(c.get("started") for c in cs),
        "ready": conds.get("Ready") == "True",
        "deleting": "deletionTimestamp" in pod.get("metadata", {}),
        "restarts": sum(c.get("restartCount", 0) for c in cs),
        "phase": st.get("phase"),
    }


def last_termination(pod: dict) -> dict:
    """Why the previous container instance ended (e.g. OOMKilled, exit code 137)."""
    for c in pod.get("status", {}).get("containerStatuses") or []:
        term = (c.get("lastState") or {}).get("terminated")
        if term:
            return {"reason": term.get("reason"), "exit_code": term.get("exitCode")}
    return {}


def watch_pods(out: Out) -> None:
    seen: dict[str, dict] = {}
    for ev in stream(["pods", "-l", POD_SELECTOR]):
        pod = ev["object"]
        name = pod["metadata"]["name"]
        labels = pod["metadata"].get("labels", {})
        role = labels.get("role") or labels.get("app")
        base = {"pod": name, "role": role}
        if ev["type"] == "DELETED":
            seen.pop(name, None)
            out.event("pod_deleted", **base)
            continue
        new = pod_state(pod)
        old = seen.get(name)
        seen[name] = new
        if old is None:
            out.event("pod_added", **base, **new)
            old = {
                "node": None,
                "started": False,
                "ready": False,
                "deleting": False,
                "restarts": new["restarts"],
            }
        if new["node"] and not old["node"]:
            out.event("pod_scheduled", **base, node=new["node"])
        if new["started"] and not old["started"]:
            out.event("container_started", **base, node=new["node"])
        if new["restarts"] > old["restarts"]:
            out.event(
                "container_restarted",
                **base,
                restarts=new["restarts"],
                **last_termination(pod),
            )
        if new["ready"] != old["ready"]:
            out.event("pod_ready" if new["ready"] else "pod_not_ready", **base)
        if new["deleting"] and not old["deleting"]:
            out.event("pod_deleting", **base, node=new["node"])


def watch_endpoints(out: Out) -> None:
    slices: dict[str, set[str]] = {}
    last: list[str] | None = None
    for ev in stream(["endpointslices", "-l", SLICE_SELECTOR]):
        obj = ev["object"]
        name = obj["metadata"]["name"]
        if ev["type"] == "DELETED":
            slices.pop(name, None)
        else:
            slices[name] = {
                (e.get("targetRef") or {}).get("name", "?")
                for e in obj.get("endpoints") or []
                if (e.get("conditions") or {}).get("ready")
            }
        ready = sorted(set().union(*slices.values())) if slices else []
        if ready != last:
            out.event("endpoints", ready=ready, n=len(ready))
            last = ready


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    p.add_argument("--out", type=Path, required=True, help="JSONL file (appended)")
    args = p.parse_args(argv)

    out = Out(args.out)
    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    for target in (watch_pods, watch_endpoints):
        threading.Thread(target=target, args=(out,), daemon=True).start()
    try:
        stop.wait()
    except KeyboardInterrupt:
        pass
    for proc in PROCS:
        proc.terminate()
    return 0


if __name__ == "__main__":
    sys.exit(main())
