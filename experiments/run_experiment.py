"""One series of a fault experiment: reset -> prober + watcher -> fault -> logs -> results/raw.

One repetition:
  1. reset: `make deploy-<strategy>` (fresh pods, controller re-armed, B empty again in warm),
  2. checks that THIS strategy runs (label ad-strategy) and waits until it is stable for
     --settle s (warm: B started but not Ready, controller has seen a healthy A),
  3. starts the watcher and the prober, injects the fault at --inject-at s,
  4. after --duration s collects the JSON events of every pod and of the controller,
  5. writes results/raw/<FAULT>_<STRATEGY>_rNN.{csv,jsonl,log,meta.json}.
Existing files are never overwritten: numbering continues after the last repetition.

    csv        prober: t_wall, t_mono, ok, status_code, latency_ms, pod, error
    jsonl      every timed event on one clock (t_mono), sorted: fault_injected (runner),
               pod/endpoint changes (watcher), service and controller events (pods)
    log        reset output, raw logs of every pod, Kubernetes events (for diagnosis)
    meta.json  parameters, images by digest, snapshot version, pods before/after, tools,
               and a quick summary (downtime from the prober CSV)

Faults (FAULTS below; each lists the strategies it applies to and its default duration):
    F1     delete pod A                                  kubectl delete pod --wait=false
    F3     no memory in A: allocate past limits.memory   POST /debug/leak in A -> OOMKilled
    F4     A hangs: event loop blocked                   POST /debug/hang in A -> probes fail
    F6     the node of A fails                           docker stop <node>; restore: docker start
    F-SHA  newest snapshot damaged, then F1              byte flipped in model.pt on the FTP store
    F-VER  newest snapshot for another torch, then F1    meta.json torch_version + its SHA line
    F-FTP  FTP store down, then F1; store back later     model-store scaled to 0, back after --store-down
    F5     bad input data for --bad-for s                experiments/simulator.py --mode bad
Every fault is undone after the run (restore), also when the run fails.

    python3 experiments/run_experiment.py --strategy warm --fault F1 --n 10
"""

from __future__ import annotations

import argparse
import json
import platform
import re
import shutil
import signal
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RAW = ROOT / "results" / "raw"
sys.path.insert(0, str(ROOT))
from analysis.metrics import compute

STRATEGIES = ("zero", "cold", "warm", "hot")
PODS = "app in (ad,failover-controller)"


# ---------------------------------------------------------------------- kubectl helpers
def kubectl(*args: str, check: bool = True) -> str:
    r = subprocess.run(["kubectl", *args], check=False, capture_output=True, text=True)
    if check and r.returncode != 0:
        raise RuntimeError(f"kubectl {' '.join(args)}: {r.stderr.strip()}")
    return r.stdout


def pods() -> list[dict]:
    return json.loads(kubectl("get", "pods", "-l", PODS, "-o", "json"))["items"]


def role(p: dict) -> str:
    labels = p["metadata"].get("labels", {})
    return labels.get("role") or labels.get("app", "?")


def ready(p: dict) -> bool:
    conds = p.get("status", {}).get("conditions", [])
    return any(c["type"] == "Ready" and c["status"] == "True" for c in conds)


def started(p: dict) -> bool:
    cs = p.get("status", {}).get("containerStatuses") or []
    return bool(cs) and all(c.get("started") for c in cs)


def alive(ps: list[dict]) -> list[dict]:
    return [p for p in ps if "deletionTimestamp" not in p["metadata"]]


def brief(p: dict) -> dict:
    return {
        "name": p["metadata"]["name"],
        "role": role(p),
        "node": p["spec"].get("nodeName"),
        "ready": ready(p),
        "restarts": sum(
            c.get("restartCount", 0)
            for c in p.get("status", {}).get("containerStatuses") or []
        ),
        # why the previous container ended (OOMKilled, Error, ...), if it restarted
        "last_terminated": [
            c["lastState"]["terminated"].get("reason")
            for c in p.get("status", {}).get("containerStatuses") or []
            if (c.get("lastState") or {}).get("terminated")
        ],
    }


# ---------------------------------------------------------------------- state checks
def deployed_strategy() -> str | None:
    out = kubectl(
        "get",
        "deploy",
        "ad-a",
        "-o",
        "jsonpath={.metadata.labels.ad-strategy}",
        check=False,
    )
    return out.strip() or None


def stable(strategy: str, ps: list[dict]) -> tuple[bool, str]:
    """Is the cluster in the starting state of this strategy?"""
    if any("deletionTimestamp" in p["metadata"] for p in ps):
        return False, "a pod is terminating"
    a = [p for p in ps if role(p) == "a"]
    b = [p for p in ps if role(p) == "b"]
    c = [p for p in ps if role(p) == "failover-controller"]
    if len(a) != 1 or not ready(a[0]):
        return False, "A not exactly one Ready pod"
    if strategy in ("zero", "cold"):
        return (not b and not c), "unexpected B or controller"
    if len(b) != 1:
        return False, "B not exactly one pod"
    if strategy == "hot":
        return ready(b[0]), "B not Ready"
    # warm: B alive and EMPTY, controller running and armed (it has seen a healthy A)
    if not started(b[0]) or ready(b[0]):
        return False, "B not started, or already loaded"
    if len(c) != 1 or not ready(c[0]):
        return False, "controller not Ready"
    logs = kubectl("logs", c[0]["metadata"]["name"], check=False)
    return '"a_healthy"' in logs, "controller not armed yet"


def wait_stable(strategy: str, settle: float, timeout: float = 300) -> list[dict]:
    deadline = time.monotonic() + timeout
    since, why = None, ""
    while time.monotonic() < deadline:
        ps = pods()
        ok, why = stable(strategy, ps)
        if ok:
            since = since or time.monotonic()
            if time.monotonic() - since >= settle:
                return ps
        else:
            since = None
        time.sleep(0.5)
    raise TimeoutError(f"{strategy}: not stable within {timeout} s ({why})")


# ---------------------------------------------------------------------- faults
@dataclass
class Ctx:
    args: argparse.Namespace
    victim: dict  # pod A before the fault
    base: str  # results/raw/<base>.*
    state: dict = field(default_factory=dict)  # what restore() needs

    @property
    def pod(self) -> str:
        return self.victim["metadata"]["name"]

    @property
    def node(self) -> str:
        return self.victim["spec"]["nodeName"]


def debug_call(pod: str, path: str, timeout: float) -> str:
    """POST to a /debug endpoint of ONE pod (from inside it: not through the Service)."""
    code = (
        "import urllib.request as u\n"
        "try:\n"
        f"  u.urlopen(u.Request('http://localhost:8000{path}', method='POST'), timeout={timeout})\n"
        "  print('answered')\n"
        "except Exception as e:\n"
        "  print(type(e).__name__)"
    )
    r = subprocess.run(
        ["kubectl", "exec", pod, "--", "python", "-c", code],
        check=False,
        capture_output=True,
        text=True,
    )
    return (r.stdout.strip() or r.stderr.strip())[-200:]


def store_fault(cmd: str) -> dict:
    """experiments/faults/store_fault.py inside the model-store pod."""
    src = (ROOT / "experiments" / "faults" / "store_fault.py").read_text()
    r = subprocess.run(
        ["kubectl", "exec", "-i", "deploy/model-store", "--", "python", "-", cmd],
        input=src,
        check=False,
        capture_output=True,
        text=True,
    )
    try:
        return json.loads(r.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        raise RuntimeError(f"store_fault {cmd}: {r.stdout}{r.stderr}") from None


def mono() -> float:
    return round(time.monotonic(), 6)


def f1(ctx: Ctx) -> dict:
    kubectl("delete", "pod", ctx.pod, "--wait=false")
    return {"method": "kubectl delete pod --wait=false", "a_deleted_mono": mono()}


def f3(ctx: Ctx) -> dict:
    out = debug_call(ctx.pod, f"/debug/leak?mb={ctx.args.leak_mb}", timeout=30)
    return {"method": f"POST /debug/leak?mb={ctx.args.leak_mb} in A", "call": out}


def f4(ctx: Ctx) -> dict:
    # the request never returns (the loop is blocked): give up after 1 s, the hang stays
    out = debug_call(ctx.pod, "/debug/hang?seconds=3600", timeout=1)
    return {"method": "POST /debug/hang?seconds=3600 in A", "call": out}


def f6(ctx: Ctx) -> dict:
    ctx.state["node"] = ctx.node
    out = sh(["docker", "stop", ctx.node])
    return {"method": f"docker stop {ctx.node}", "call": out, "node_down_mono": mono()}


def f6_restore(ctx: Ctx) -> dict:
    node = ctx.state.get("node")
    if not node:
        return {}
    sh(["docker", "start", node])
    kubectl(
        "wait", "--for=condition=Ready", f"node/{node}", "--timeout=300s", check=False
    )
    return {"node_started": node}


def f_store(cmd: str):
    def inject(ctx: Ctx) -> dict:
        ctx.state["store"] = True
        damage = store_fault(cmd)
        # the description of this fault wins over the "method" of F1
        return {**f1(ctx), "method": f"store_fault {cmd} + F1", "store": damage}

    return inject


def f_store_restore(ctx: Ctx) -> dict:
    return {"store": store_fault("restore")}


def f_ftp(ctx: Ctx) -> dict:
    kubectl("scale", "deploy/model-store", "--replicas=0")
    # The FTP server (PID 1, no SIGTERM handler) stops only at SIGKILL after the 30 s
    # grace period of the scale-down; measured in M7: --grace-period=1 below does NOT
    # shorten it (~31 s). So the store is surely gone when A is deleted (F1 below) and
    # comes back store_down seconds later; analyse F-FTP from a_deleted_mono, not t0.
    kubectl("delete", "pod", "-l", "app=model-store", "--grace-period=1", "--wait=true")
    store_down = mono()

    def store_back() -> None:
        ctx.state["store_up_mono"] = mono()
        kubectl("scale", "deploy/model-store", "--replicas=1")

    up = threading.Timer(ctx.args.store_down, store_back)
    up.start()
    ctx.state["timer"] = up
    return {
        **f1(ctx),
        "method": f"model-store scaled to 0, F1, store back after {ctx.args.store_down} s",
        "store_down_mono": store_down,
    }


def f_ftp_restore(ctx: Ctx) -> dict:
    if t := ctx.state.get("timer"):
        t.cancel()
    kubectl("scale", "deploy/model-store", "--replicas=1")
    kubectl("rollout", "status", "deploy/model-store", "--timeout=120s", check=False)
    return {"store_up_mono": ctx.state.get("store_up_mono")}


def f5(ctx: Ctx) -> dict:
    out = RAW / f"{ctx.base}.sim.csv"
    ctx.state["sim"] = subprocess.Popen(
        [
            sys.executable,
            str(ROOT / "experiments" / "simulator.py"),
            "--mode",
            "bad",
            "--rate",
            str(ctx.args.bad_rate),
            "--duration",
            str(ctx.args.bad_for),
            "--url",
            ctx.args.url,
            "--out",
            str(out),
        ],
        stderr=subprocess.PIPE,
        text=True,
    )
    return {
        "method": f"simulator --mode bad, {ctx.args.bad_rate}/s for {ctx.args.bad_for} s",
        "simulator_csv": out.name,
    }


def f5_restore(ctx: Ctx) -> dict:
    sim = ctx.state.get("sim")
    if sim is None:
        return {}
    try:
        _, err = sim.communicate(timeout=ctx.args.bad_for + 30)
    except subprocess.TimeoutExpired:
        sim.kill()
        _, err = sim.communicate()
    return {"simulator": err.strip().splitlines()}


@dataclass(frozen=True)
class Fault:
    inject: Callable[[Ctx], dict]
    strategies: tuple[str, ...]
    duration: float = 60.0
    restore: Callable[[Ctx], dict] | None = None


SAFE = ("cold", "warm", "hot")  # zero: A has the 2 GiB training limit, not comparable
FAULTS = {
    "F1": Fault(f1, STRATEGIES),
    "F3": Fault(f3, SAFE),
    "F4": Fault(f4, SAFE, duration=60.0),
    # node NotReady after ~50 s, eviction of A after another 300 s (tolerationSeconds)
    "F6": Fault(f6, SAFE, duration=420.0, restore=f6_restore),
    "F-SHA": Fault(f_store("corrupt-sha"), ("cold", "warm"), restore=f_store_restore),
    "F-VER": Fault(
        f_store("tamper-version"), ("cold", "warm"), restore=f_store_restore
    ),
    "F-FTP": Fault(f_ftp, ("cold", "warm"), duration=90.0, restore=f_ftp_restore),
    "F5": Fault(f5, STRATEGIES, restore=f5_restore),
}


# ---------------------------------------------------------------------- logs and events
def pod_logs(p: dict) -> tuple[str, str]:
    """(current logs, previous container logs if it restarted)."""
    name = p["metadata"]["name"]
    cur = kubectl("logs", name, "--all-containers", check=False)
    prev = ""
    if brief(p)["restarts"]:
        prev = kubectl("logs", name, "--all-containers", "--previous", check=False)
    return cur, prev


def json_events(text: str) -> list[dict]:
    out = []
    for line in text.splitlines():
        if line.startswith("{"):
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            if "t_mono" in rec and "event" in rec:
                rec.setdefault("source", "pod")
                out.append(rec)
    return out


def read_jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(x) for x in path.read_text().splitlines() if x.strip()]


# ---------------------------------------------------------------------- metadata
def sh(cmd: list[str]) -> str:
    try:
        return subprocess.run(
            cmd, capture_output=True, text=True, check=True
        ).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return ""


def tool_versions() -> dict:
    return {
        "kubectl": json.loads(sh(["kubectl", "version", "-o", "json"]) or "{}"),
        "kind": sh(["kind", "version"]),
        "docker": sh(["docker", "version", "--format", "{{.Server.Version}}"]),
        "python": platform.python_version(),
    }


def deployments() -> dict:
    """Image (digest) and env of every deployment in the experiment: parameters as run."""
    items = json.loads(
        kubectl("get", "deploy", "-l", PODS, "-o", "json", check=False)
        or '{"items": []}'
    )["items"]
    out = {}
    for d in items:
        spec = d["spec"]["template"]["spec"]
        c = spec["containers"][0]
        out[d["metadata"]["name"]] = {
            "image": c["image"],
            "env": {
                e["name"]: e.get("value", "<from secret>") for e in c.get("env", [])
            },
            "resources": c.get("resources", {}),
            "probes": {
                k: c[k]
                for k in ("startupProbe", "readinessProbe", "livenessProbe")
                if k in c
            },
            "rollout": d["spec"].get("strategy"),
        }
    return out


def git_info() -> dict:
    return {
        "commit": sh(["git", "-C", str(ROOT), "rev-parse", "HEAD"]),
        "dirty": bool(sh(["git", "-C", str(ROOT), "status", "--porcelain"])),
    }


def next_rep(fault: str, strategy: str) -> int:
    pat = re.compile(rf"^{fault}_{strategy}_r(\d+)\.")
    nums = [int(m.group(1)) for f in RAW.iterdir() if (m := pat.match(f.name))]
    return max(nums, default=0) + 1


# ---------------------------------------------------------------------- one repetition
def run_once(args: argparse.Namespace, rep: int) -> Path:
    base = f"{args.fault}_{args.strategy}_r{rep:02d}"
    paths = {k: RAW / f"{base}.{k}" for k in ("csv", "jsonl", "log", "meta.json")}
    if any(p.exists() for p in paths.values()):
        raise FileExistsError(f"{base}.* exists - results/raw is never overwritten")

    fault = FAULTS[args.fault]
    log_parts: list[str] = []
    # the previous repetition may have left a node or the store down: never start there
    kubectl("wait", "--for=condition=Ready", "nodes", "--all", "--timeout=300s")
    kubectl("rollout", "status", "deploy/model-store", "--timeout=120s")
    if fault.restore is f_store_restore:
        store_fault("restore")  # idempotent: nothing to do if the store is intact
    if not args.no_reset:
        t0 = time.monotonic()
        r = subprocess.run(
            ["make", "--no-print-directory", f"deploy-{args.strategy}"],
            check=False,
            cwd=ROOT,
            capture_output=True,
            text=True,
        )
        log_parts.append(
            f"### reset: make deploy-{args.strategy} ({time.monotonic() - t0:.1f} s)\n"
            + r.stdout
            + r.stderr
        )
        if r.returncode != 0:
            raise RuntimeError(f"reset failed:\n{r.stdout}{r.stderr}")
    if (s := deployed_strategy()) != args.strategy:
        raise RuntimeError(f"deployed strategy is {s!r}, not {args.strategy!r}")

    before = wait_stable(args.strategy, args.settle)
    victim = next(p for p in alive(before) if role(p) == "a")
    latest = kubectl(
        "exec",
        "deploy/model-store",
        "--",
        "cat",
        "/srv/ftp/snapshots/LATEST",
        check=False,
    ).strip()
    deploys = deployments()
    logs_before = {p["metadata"]["name"]: pod_logs(p)[0] for p in before}

    tmp = Path(tempfile.mkdtemp(prefix="ad-exp-"))
    watch_file = tmp / "watcher.jsonl"
    watcher = subprocess.Popen(
        [
            sys.executable,
            str(ROOT / "experiments" / "watcher.py"),
            "--out",
            str(watch_file),
        ]
    )
    prober = None
    ctx = Ctx(args, victim, base)
    restored: dict = {}
    try:
        time.sleep(1.0)  # watcher: initial list of pods and endpoints before the run
        prober = subprocess.Popen(
            [
                sys.executable,
                str(ROOT / "experiments" / "prober.py"),
                "--url",
                args.url,
                "--interval",
                str(args.interval),
                "--timeout",
                str(args.timeout),
                "--duration",
                str(args.duration),
                "--out",
                str(paths["csv"]),
            ]
        )
        t_start = time.monotonic()
        time.sleep(max(0.0, t_start + args.inject_at - time.monotonic()))
        inj = {"t_wall": time.time(), "t_mono": time.monotonic()}
        inj.update(fault.inject(ctx))
        inj["call_ms"] = round((time.monotonic() - inj["t_mono"]) * 1000, 3)
        prober.wait()
    finally:
        if prober and prober.poll() is None:
            prober.terminate()
        if fault.restore:
            restored = fault.restore(
                ctx
            )  # also after an error: never leave a fault behind
        watcher.send_signal(signal.SIGTERM)
        watcher.wait(timeout=10)

    after = pods()
    events = [
        {
            "t_wall": round(inj["t_wall"], 6),
            "t_mono": round(inj["t_mono"], 6),
            "event": "fault_injected",
            "source": "runner",
            "fault": args.fault,
            "pod": victim["metadata"]["name"],
            "role": "a",
            "node": victim["spec"].get("nodeName"),
            "method": inj["method"],
        }
    ]
    events += read_jsonl(watch_file)
    shutil.rmtree(tmp, ignore_errors=True)
    texts = list(logs_before.values())  # the deleted A exists only here
    for name, text in logs_before.items():
        log_parts.append(f"### logs before fault: {name}\n{text}")
    for p in after:
        cur, prev = pod_logs(p)
        name = p["metadata"]["name"]
        log_parts.append(f"### logs after run: {name}\n{cur}")
        if prev:
            log_parts.append(f"### previous container: {name}\n{prev}")
        texts += [prev, cur]
    seen = set()
    for text in texts:
        for e in json_events(text):
            key = (e.get("pod"), e["t_mono"], e["event"])
            if key not in seen:
                seen.add(key)
                events.append(e)
    events.sort(key=lambda e: e["t_mono"])
    paths["jsonl"].write_text("".join(json.dumps(e) + "\n" for e in events))
    log_parts.append(
        "### kubectl get events\n"
        + kubectl("get", "events", "--sort-by=.lastTimestamp", check=False)
    )
    paths["log"].write_text("\n".join(log_parts))

    m = compute(paths["csv"])
    meta = {
        "fault": args.fault,
        "strategy": args.strategy,
        "rep": rep,
        "injection": {
            **inj,
            "offset_s": inj["t_mono"] - t_start,
            "pod": victim["metadata"]["name"],
            "node": victim["spec"].get("nodeName"),
        },
        "prober": {
            "url": args.url,
            "interval_s": args.interval,
            "timeout_s": args.timeout,
            "duration_s": args.duration,
            "body": "experiments/record_benign.json",
        },
        "fault_params": {
            k: getattr(args, k)
            for k in ("leak_mb", "store_down", "bad_rate", "bad_for")
        },
        "restored": restored,
        "settle_s": args.settle,
        "reset": not args.no_reset,
        "snapshot_latest_before": latest,
        "deployments": deploys,
        "pods_before": [brief(p) for p in before],
        "pods_after": [brief(p) for p in after],
        "summary": {
            "requests": m.requests,
            "failed": m.failed,
            "outages": m.outages,
            "downtime_s": round(m.downtime_s, 3),
            "recovered": m.recovered,
            "pods_answering": m.pods,
            "events": len(events),
        },
        "git": git_info(),
        "tools": tool_versions(),
    }
    paths["meta.json"].write_text(json.dumps(meta, indent=2) + "\n")
    return paths["csv"]


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    p.add_argument("--strategy", required=True, choices=STRATEGIES)
    p.add_argument("--fault", default="F1", choices=list(FAULTS))
    p.add_argument("--n", type=int, default=10, help="number of repetitions")
    p.add_argument(
        "--duration",
        type=float,
        default=None,
        help="prober time [s] (default: per fault)",
    )
    p.add_argument("--inject-at", type=float, default=10.0, help="fault after [s]")
    p.add_argument("--settle", type=float, default=5.0, help="stable state before [s]")
    p.add_argument("--url", default="http://localhost:8080/predict")
    p.add_argument("--interval", type=float, default=0.1)
    p.add_argument("--timeout", type=float, default=0.5)
    p.add_argument(
        "--no-reset", action="store_true", help="do not redeploy before a repetition"
    )
    p.add_argument(
        "--leak-mb", type=int, default=1024, help="F3: MiB allocated at once"
    )
    p.add_argument(
        "--store-down", type=float, default=30.0, help="F-FTP: store down [s]"
    )
    p.add_argument("--bad-rate", type=float, default=10.0, help="F5: bad requests/s")
    p.add_argument("--bad-for", type=float, default=30.0, help="F5: bad traffic [s]")
    args = p.parse_args(argv)
    fault = FAULTS[args.fault]
    if args.strategy not in fault.strategies:
        p.error(f"{args.fault} applies to {', '.join(fault.strategies)}")
    if args.duration is None:
        args.duration = fault.duration

    RAW.mkdir(parents=True, exist_ok=True)
    first = next_rep(args.fault, args.strategy)
    done = []
    for rep in range(first, first + args.n):
        t0 = time.monotonic()
        csv_path = run_once(args, rep)
        m = compute(csv_path)
        done.append(m)
        print(
            f"[{rep - first + 1}/{args.n}] {csv_path.name}: downtime {m.downtime_s:.2f} s"
            f"{'' if m.recovered else '*'}, failed {m.failed}/{m.requests}"
            f" ({time.monotonic() - t0:.0f} s)",
            flush=True,
        )
    d = [m.downtime_s for m in done]
    if d:
        print(
            f"{args.fault} {args.strategy}: n={len(d)} median={statistics.median(d):.2f} s"
            f" min={min(d):.2f} max={max(d):.2f}"
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
