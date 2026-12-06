"""Powtarzalny przebieg eksperymentu: prober + wstrzyknięcie awarii + meta.json.

Wersja minimalna (Część 01): tylko F1 = `kubectl delete pod`.
Jeden przebieg:
  1. czeka, aż Deployment jest stabilny (wszystkie repliki Ready, żaden pod nie Terminating),
  2. uruchamia prober na --duration sekund,
  3. po --inject-at sekundach usuwa pod (cold: jedyny; hot: pierwszy alfabetycznie),
  4. zapisuje results/raw/<FAULT>_<variant>_<cache>_rNN.csv + .meta.json.

Przykład:
    python experiments/run_experiment.py --fault F1 --variant cold --n 5
"""

from __future__ import annotations

import argparse
import json
import platform
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RAW = ROOT / "results" / "raw"
SELECTOR = "app=ad-service"


def kubectl(*args: str) -> str:
    return subprocess.run(["kubectl", *args], check=True, capture_output=True, text=True).stdout


def pods() -> list[dict]:
    return json.loads(kubectl("get", "pods", "-l", SELECTOR, "-o", "json"))["items"]


def is_ready(pod: dict) -> bool:
    conds = pod.get("status", {}).get("conditions", [])
    return any(c["type"] == "Ready" and c["status"] == "True" for c in conds)


def wait_stable(replicas: int, timeout: float = 180, settle: float = 5) -> None:
    """Dokładnie `replicas` podów, wszystkie Ready, żaden w trakcie usuwania – przez `settle` s."""
    deadline = time.monotonic() + timeout
    stable_since = None
    while time.monotonic() < deadline:
        ps = pods()
        ok = len(ps) == replicas and all(is_ready(p) and "deletionTimestamp" not in p["metadata"] for p in ps)
        if ok:
            stable_since = stable_since or time.monotonic()
            if time.monotonic() - stable_since >= settle:
                return
        else:
            stable_since = None
        time.sleep(0.5)
    raise TimeoutError(f"Deployment nie ustabilizował się w {timeout} s")


def tool_versions() -> dict:
    def out(cmd: list[str]) -> str:
        try:
            return subprocess.run(cmd, capture_output=True, text=True, check=True).stdout.strip()
        except (OSError, subprocess.CalledProcessError):
            return ""

    return {
        "kubectl": json.loads(out(["kubectl", "version", "-o", "json"]) or "{}"),
        "kind": out(["kind", "version"]),
        "docker": out(["docker", "version", "--format", "{{.Server.Version}}"]),
        "python": platform.python_version(),
    }


def run_once(args: argparse.Namespace, rep: int, replicas: int) -> Path:
    base = f"{args.fault}_{args.variant}_{args.cache}_r{rep:02d}"
    csv_path, meta_path = RAW / f"{base}.csv", RAW / f"{base}.meta.json"
    if csv_path.exists() or meta_path.exists():
        raise FileExistsError(f"{csv_path.name} już istnieje – results/raw/ nie nadpisujemy")

    wait_stable(replicas)
    before = pods()
    deploy = json.loads(kubectl("get", "deploy", "ad-service", "-o", "json"))
    victim = sorted(before, key=lambda p: p["metadata"]["name"])[0]

    prober = subprocess.Popen([
        sys.executable, str(ROOT / "experiments" / "prober.py"),
        "--url", args.url, "--interval", str(args.interval), "--timeout", str(args.timeout),
        "--duration", str(args.duration), "--out", str(csv_path),
    ])
    t_start_mono = time.monotonic()
    time.sleep(args.inject_at)

    inj_wall, inj_mono = time.time(), time.monotonic()
    kubectl("delete", "pod", victim["metadata"]["name"], "--wait=false")
    prober.wait()

    meta = {
        "fault": args.fault,
        "variant": args.variant,
        "cache": args.cache,
        "rep": rep,
        "injection": {
            "method": "kubectl delete pod --wait=false",
            "t_wall": inj_wall,
            "t_mono": inj_mono,  # ta sama zegarówka co t_mono w CSV probera
            "offset_s": inj_mono - t_start_mono,
            "pod": victim["metadata"]["name"],
            "node": victim["spec"].get("nodeName"),
        },
        "prober": {"url": args.url, "interval_s": args.interval, "timeout_s": args.timeout,
                   "duration_s": args.duration, "body": "service/app/canary.json"},
        "deployment": {
            "replicas": replicas,
            "image": deploy["spec"]["template"]["spec"]["containers"][0]["image"],
            "strategy": deploy["spec"]["strategy"],
            "pods_before": [{"name": p["metadata"]["name"], "node": p["spec"].get("nodeName")} for p in before],
        },
        "pods_after": [{"name": p["metadata"]["name"], "node": p["spec"].get("nodeName"),
                        "ready": is_ready(p)} for p in pods()],
        "tools": tool_versions(),
    }
    meta_path.write_text(json.dumps(meta, indent=2) + "\n")
    return csv_path


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--fault", default="F1", choices=["F1"])
    p.add_argument("--variant", required=True, choices=["cold", "hot", "hot-prestop"])
    p.add_argument("--cache", default="cache", choices=["cache"], help="nocache – Część 02")
    p.add_argument("--n", type=int, default=5, help="liczba powtórzeń")
    p.add_argument("--start-rep", type=int, default=1)
    p.add_argument("--duration", type=float, default=60.0)
    p.add_argument("--inject-at", type=float, default=10.0)
    p.add_argument("--url", default="http://localhost:8080/predict")
    p.add_argument("--interval", type=float, default=0.1)
    p.add_argument("--timeout", type=float, default=0.5)
    p.add_argument("--no-deploy", action="store_true", help="nie wykonuj kubectl apply -k")
    args = p.parse_args(argv)

    RAW.mkdir(parents=True, exist_ok=True)
    if not args.no_deploy:
        kubectl("apply", "-k", str(ROOT / "deploy" / "overlays" / args.variant))
        kubectl("rollout", "status", "deploy/ad-service", "--timeout=180s")
    replicas = json.loads(kubectl("get", "deploy", "ad-service", "-o", "json"))["spec"]["replicas"]

    for rep in range(args.start_rep, args.start_rep + args.n):
        path = run_once(args, rep, replicas)
        print(f"[{rep}/{args.start_rep + args.n - 1}] {path.relative_to(ROOT)}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
