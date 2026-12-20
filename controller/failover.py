"""failover-controller: the watchdog that moves the model to B when A fails (strategy warm).

It watches the pods of container A (and the nodes they run on) through the Kubernetes
API. When no A pod is healthy any more it calls POST /admin/load-model on container B,
which fetches the snapshot from the FTP model-store, verifies it and becomes Ready. The
Service then sends traffic to B - readiness alone decides that, the controller never
touches the Service.

When is A "failed" (Detector):
    a_deleted         an A pod is being deleted (or is gone) and no other A is healthy -> at once
    a_node_not_ready  the node of A reports NotReady                                    -> at once
    a_not_ready       A is Ready=False (probe failed: hang, OOM restart, ...)           -> after GRACE_S
The controller arms only after it has seen a healthy A once, so a fresh deployment
(A still starting) never loads B. One failure = one failover; it re-arms when A is
healthy again.

Events: one JSON line per event on stdout, the same format as the service
(service/app/events.py), role "controller":
    controller_start, a_healthy, a_unhealthy, failover_detected, failover_triggered,
    failover_done | failover_load_failed | failover_cancelled | standby_already_ready | no_standby

Only the watch needs the `kubernetes` library (imported in main()); the decision logic and
the call to B use the standard library, so they are unit-tested without a cluster.
"""

from __future__ import annotations

import json
import logging
import os
import socket
import sys
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

log = logging.getLogger("failover")
POD = socket.gethostname()
_out_lock = threading.Lock()


def event(name: str, **fields: object) -> dict:
    rec = {
        "t_wall": round(time.time(), 6),
        "t_mono": round(time.monotonic(), 6),
        "event": name,
        "pod": POD,
        "role": "controller",
        **fields,
    }
    with _out_lock:
        sys.stdout.write(json.dumps(rec, default=str) + "\n")
        sys.stdout.flush()
    return rec


# ---------------------------------------------------------------------- configuration
@dataclass(frozen=True)
class Config:
    namespace: str = "default"
    a_selector: str = "app=ad,role=a"
    b_selector: str = "app=ad,role=b"
    b_port: int = 8000
    grace_s: float = 1.0  # Ready=False must last this long before a failover
    model_uri: str | None = None  # None: B loads its own MODEL_URI
    load_timeout_s: float = 30.0  # one POST /admin/load-model
    retry_s: float = 1.0  # backoff between failed loads (first, max)
    retry_max_s: float = 10.0
    tick_s: float = 0.1  # evaluation period when no watch event arrives
    health_port: int = 8080

    @classmethod
    def from_env(cls) -> Config:
        ns_file = "/var/run/secrets/kubernetes.io/serviceaccount/namespace"
        ns = os.getenv("NAMESPACE")
        if not ns and os.path.exists(ns_file):
            with open(ns_file) as f:
                ns = f.read().strip()
        e = os.getenv
        return cls(
            namespace=ns or "default",
            a_selector=e("A_SELECTOR", cls.a_selector),
            b_selector=e("B_SELECTOR", cls.b_selector),
            b_port=int(e("B_PORT", str(cls.b_port))),
            grace_s=float(e("NOT_READY_GRACE_S", str(cls.grace_s))),
            model_uri=e("MODEL_URI") or None,
            load_timeout_s=float(e("LOAD_TIMEOUT_S", str(cls.load_timeout_s))),
            retry_s=float(e("RETRY_S", str(cls.retry_s))),
            retry_max_s=float(e("RETRY_MAX_S", str(cls.retry_max_s))),
            tick_s=float(e("TICK_S", str(cls.tick_s))),
            health_port=int(e("HEALTH_PORT", str(cls.health_port))),
        )


# ---------------------------------------------------------------------- cluster view
@dataclass(frozen=True)
class PodView:
    name: str
    ready: bool  # condition Ready=True
    deleting: bool  # metadata.deletionTimestamp set (kubectl delete, eviction)
    node: str | None
    ip: str | None = None
    started: bool = False  # container started (startup probe passed)


@dataclass
class ClusterView:
    """What the watches have seen so far. Mutated only under `lock`."""

    a: dict[str, PodView] = field(default_factory=dict)
    b: dict[str, PodView] = field(default_factory=dict)
    nodes_ready: dict[str, bool] = field(default_factory=dict)
    lock: threading.Lock = field(default_factory=threading.Lock)
    changed: threading.Event = field(default_factory=threading.Event)

    def copy(self) -> tuple[list[PodView], list[PodView], dict[str, bool]]:
        with self.lock:
            return list(self.a.values()), list(self.b.values()), dict(self.nodes_ready)


# ---------------------------------------------------------------------- decision
IMMEDIATE = ("a_deleted", "a_node_not_ready")


class Detector:
    """Pure decision logic: given the current A pods and nodes, is it time to fail over?

    update() returns a list of (event, fields) to log and whether to trigger now.
    """

    def __init__(self, grace_s: float) -> None:
        self.grace_s = grace_s
        self.armed = False  # a healthy A has been seen (since the last failover)
        self.outage_since: float | None = None
        self.outage_reason: str | None = None
        self.fired = False

    @staticmethod
    def healthy(p: PodView, nodes_ready: dict[str, bool]) -> bool:
        node_ok = nodes_ready.get(p.node, True) if p.node else True
        return p.ready and not p.deleting and node_ok

    @staticmethod
    def reason(pods: list[PodView], nodes_ready: dict[str, bool]) -> str:
        if not pods or any(p.deleting for p in pods):
            return "a_deleted"
        if any(p.node and nodes_ready.get(p.node) is False for p in pods):
            return "a_node_not_ready"
        return "a_not_ready"

    def update(
        self, pods: list[PodView], nodes_ready: dict[str, bool], now: float
    ) -> tuple[list[tuple[str, dict]], bool]:
        out: list[tuple[str, dict]] = []
        healthy = [p.name for p in pods if self.healthy(p, nodes_ready)]
        if healthy:
            if not self.armed or self.outage_since is not None:
                out.append(
                    (
                        "a_healthy",
                        {
                            "a_pods": healthy,
                            "after_outage_ms": self._ms(now)
                            if self.outage_since is not None
                            else None,
                        },
                    )
                )
            self.armed, self.fired = True, False
            self.outage_since = self.outage_reason = None
            return out, False
        if not self.armed:  # A has not been healthy yet (fresh deployment): wait
            return out, False

        reason = self.reason(pods, nodes_ready)
        if self.outage_since is None:
            self.outage_since = now
            self.outage_reason = reason
            out.append(
                (
                    "a_unhealthy",
                    {
                        "reason": reason,
                        "a_pods": {
                            p.name: {
                                "ready": p.ready,
                                "deleting": p.deleting,
                                "node": p.node,
                            }
                            for p in pods
                        },
                    },
                )
            )
        elif reason in IMMEDIATE and self.outage_reason not in IMMEDIATE:
            self.outage_reason = reason  # e.g. not ready first, then deleted
        if self.fired:
            return out, False
        if reason in IMMEDIATE or now - self.outage_since >= self.grace_s:
            self.fired = True
            out.append(
                (
                    "failover_detected",
                    {
                        "reason": self.outage_reason,
                        "since_unhealthy_ms": self._ms(now),
                        "grace_s": self.grace_s,
                    },
                )
            )
            return out, True
        return out, False

    def _ms(self, now: float) -> float:
        return round((now - (self.outage_since or now)) * 1000, 1)


# ---------------------------------------------------------------------- talking to B
def http_json(
    method: str, url: str, body: dict | None, timeout: float
) -> tuple[int, dict]:
    """One HTTP call; returns (status, JSON body). Status 0 = no answer (network error)."""
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(
        url, data=data, method=method, headers={"Content-Type": "application/json"}
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read() or b"{}")
        except ValueError:
            return e.code, {}
    except (OSError, ValueError) as e:
        return 0, {"error": str(e)}


def pick_standby(b_pods: list[PodView]) -> PodView | None:
    """A B pod that can take a request: running, started, not being deleted."""
    ok = [p for p in b_pods if p.ip and p.started and not p.deleting]
    return min(ok, key=lambda p: p.name) if ok else None


class Failover:
    """Loads the model into B, retrying with backoff until B is ready or A is back."""

    def __init__(self, cfg: Config, view: ClusterView, detector: Detector) -> None:
        self.cfg, self.view, self.detector = cfg, view, detector
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return  # one failover at a time
        self._thread = threading.Thread(target=self.run, name="failover", daemon=True)
        self._thread.start()

    def a_back(self) -> bool:
        return not self.detector.fired

    def run(self) -> None:
        delay = self.cfg.retry_s
        attempt = 0
        while True:
            if self.a_back():
                event("failover_cancelled", reason="a_healthy_again", attempts=attempt)
                return
            attempt += 1
            if self.load_once(attempt):
                return
            time.sleep(delay)
            delay = min(delay * 2, self.cfg.retry_max_s)

    def load_once(self, attempt: int) -> bool:
        _, b_pods, _ = self.view.copy()
        b = pick_standby(b_pods)
        if b is None:
            event("no_standby", attempt=attempt, b_pods=[p.name for p in b_pods])
            return False
        base = f"http://{b.ip}:{self.cfg.b_port}"
        status, body = http_json("GET", f"{base}/readyz", None, timeout=1.0)
        if status == 200:
            event(
                "standby_already_ready",
                b_pod=b.name,
                model_version=body.get("model_version"),
            )
            return True
        uri = self.cfg.model_uri
        event("failover_triggered", b_pod=b.name, b_ip=b.ip, uri=uri, attempt=attempt)
        t0 = time.perf_counter()
        status, body = http_json(
            "POST", f"{base}/admin/load-model", {"uri": uri}, self.cfg.load_timeout_s
        )
        http_ms = round((time.perf_counter() - t0) * 1000, 3)
        if status == 200:
            event(
                "failover_done",
                b_pod=b.name,
                attempt=attempt,
                http_ms=http_ms,
                version=body.get("version"),
                b_total_ms=body.get("total_ms"),
                fallback=body.get("fallback"),
            )
            return True
        event(
            "failover_load_failed",
            b_pod=b.name,
            attempt=attempt,
            status=status,
            http_ms=http_ms,
            detail=body.get("detail") or body.get("error"),
        )
        return False


# ---------------------------------------------------------------------- watches (kubernetes)
def pod_view(obj) -> PodView:
    conds = obj.status.conditions or []
    statuses = obj.status.container_statuses or []
    return PodView(
        name=obj.metadata.name,
        ready=any(c.type == "Ready" and c.status == "True" for c in conds),
        deleting=obj.metadata.deletion_timestamp is not None,
        node=obj.spec.node_name,
        ip=obj.status.pod_ip,
        started=bool(statuses) and all(bool(s.started) for s in statuses),
    )


def node_ready(obj) -> bool:
    conds = obj.status.conditions or []
    return any(c.type == "Ready" and c.status == "True" for c in conds)


def watch_forever(name: str, list_fn, on_reset, on_event, **kwargs) -> None:
    """List, then watch from that resourceVersion; on any error or timeout list again."""
    from kubernetes import watch

    while True:
        try:
            lst = list_fn(**kwargs)
            on_reset(lst.items)
            w = watch.Watch()
            for ev in w.stream(
                list_fn,
                resource_version=lst.metadata.resource_version,
                timeout_seconds=300,
                **kwargs,
            ):
                on_event(ev["type"], ev["object"])
        except Exception as e:  # noqa: BLE001 - 410 Gone, reset, ...: always relist
            log.warning("watch %s restarts: %s", name, e)
            time.sleep(1)


def start_watches(cfg: Config, view: ClusterView) -> list[threading.Thread]:
    from kubernetes import client, config

    config.load_incluster_config()
    v1 = client.CoreV1Api()

    def pods(target: dict[str, PodView]):
        def reset(items) -> None:
            with view.lock:
                target.clear()
                target.update({o.metadata.name: pod_view(o) for o in items})
            view.changed.set()

        def on_event(kind: str, obj) -> None:
            with view.lock:
                if kind == "DELETED":
                    target.pop(obj.metadata.name, None)
                else:
                    target[obj.metadata.name] = pod_view(obj)
            view.changed.set()

        return reset, on_event

    def nodes_reset(items) -> None:
        with view.lock:
            view.nodes_ready = {o.metadata.name: node_ready(o) for o in items}
        view.changed.set()

    def nodes_event(kind: str, obj) -> None:
        with view.lock:
            if kind == "DELETED":
                view.nodes_ready.pop(obj.metadata.name, None)
            else:
                view.nodes_ready[obj.metadata.name] = node_ready(obj)
        view.changed.set()

    specs = [
        ("pods-a", v1.list_namespaced_pod, *pods(view.a),
         {"namespace": cfg.namespace, "label_selector": cfg.a_selector}),
        ("pods-b", v1.list_namespaced_pod, *pods(view.b),
         {"namespace": cfg.namespace, "label_selector": cfg.b_selector}),
        ("nodes", v1.list_node, nodes_reset, nodes_event, {}),
    ]  # fmt: skip
    threads = []
    for name, fn, reset, on_event, kw in specs:
        t = threading.Thread(
            target=watch_forever,
            args=(name, fn, reset, on_event),
            kwargs=kw,
            name=name,
            daemon=True,
        )
        t.start()
        threads.append(t)
    return threads


# ---------------------------------------------------------------------- liveness
class Heartbeat:
    def __init__(self, max_age_s: float = 5.0) -> None:
        self.last = time.monotonic()
        self.max_age_s = max_age_s
        self.threads: list[threading.Thread] = []

    def beat(self) -> None:
        self.last = time.monotonic()

    def alive(self) -> bool:
        loop_ok = time.monotonic() - self.last < self.max_age_s
        return loop_ok and all(t.is_alive() for t in self.threads)


def serve_health(port: int, hb: Heartbeat) -> ThreadingHTTPServer:
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            ok = self.path == "/healthz" and hb.alive()
            self.send_response(200 if ok else 503)
            self.end_headers()
            self.wfile.write(b"ok\n" if ok else b"stale\n")

        def log_message(self, *args) -> None:  # no access log on stdout
            pass

    srv = ThreadingHTTPServer(("0.0.0.0", port), Handler)
    threading.Thread(target=srv.serve_forever, name="health", daemon=True).start()
    return srv


# ---------------------------------------------------------------------- main loop
def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        stream=sys.stderr,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    cfg = Config.from_env()
    view = ClusterView()
    detector = Detector(cfg.grace_s)
    failover = Failover(cfg, view, detector)
    hb = Heartbeat()
    serve_health(cfg.health_port, hb)
    event("controller_start", **{k: v for k, v in vars(cfg).items()})
    hb.threads = start_watches(cfg, view)

    while True:
        view.changed.wait(cfg.tick_s)  # wake at once on a watch event
        view.changed.clear()
        a_pods, _, nodes = view.copy()
        events, trigger = detector.update(a_pods, nodes, time.monotonic())
        for name, fields in events:
            event(name, **fields)
        if trigger:
            failover.start()
        hb.beat()


if __name__ == "__main__":
    main()
