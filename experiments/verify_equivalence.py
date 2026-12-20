"""Proof that the model moved without loss: the whole test set (20%) through A and through B.

A trained the model in the cluster and serves it; B got it only as a snapshot from the FTP
model-store. Every record of data/ciciot2023/test.csv is sent to both pods (directly to the
pod IP, not through the Service, which would mix them) and the answers are compared record
by record: score (exactly equal? largest difference?) and decision (anomaly yes/no).
Expected: 0 different decisions.

How it runs: the host part finds the Ready pods A and B and starts THIS file inside pod A
(`kubectl exec -i ... python -`, source on stdin): the image already has Python, numpy and
the service schema, /data is mounted there, and pod IPs are reachable only inside the
cluster. The CSV is streamed in chunks (1000 records = the /predict limit), so the
process stays small next to the service in the same container.
Result: results/raw/EQ_rNN.json (never overwritten).

    make verify                                   # deploys A (trains) + B, loads B, runs this
    python3 experiments/verify_equivalence.py     # on an already running A + B
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import time
from pathlib import Path


# ====================================================================== inside the pod
def in_pod(args: argparse.Namespace) -> int:
    import csv
    import http.client
    from urllib.parse import urlsplit

    import numpy as np
    from app.schemas import FEATURES, valid_rows  # the service's own validation rules

    class Target:
        def __init__(self, url: str) -> None:
            u = urlsplit(url)
            self.conn = http.client.HTTPConnection(u.hostname, u.port, timeout=120)
            self.ms = 0.0

        def predict(self, records: list[dict]) -> dict:
            body = json.dumps(records)
            t0 = time.perf_counter()
            self.conn.request(
                "POST", "/predict", body, {"Content-Type": "application/json"}
            )
            r = self.conn.getresponse()
            data = r.read()
            self.ms += (time.perf_counter() - t0) * 1000
            if r.status != 200:
                raise RuntimeError(f"HTTP {r.status}: {data[:300]!r}")
            return json.loads(data)

    a, b = Target(args.a), Target(args.b)
    n = invalid = exact = diff_decisions = 0
    max_abs = max_rel = 0.0
    anomalies = {"a": 0, "b": 0}
    versions: dict[str, set] = {"a": set(), "b": set()}
    pods: dict[str, set] = {"a": set(), "b": set()}
    examples: list[dict] = []
    t0 = time.perf_counter()

    def flush(rows: list[list[float]]) -> None:
        nonlocal n, invalid, exact, diff_decisions, max_abs, max_rel
        x = np.array(rows, dtype=np.float64)
        ok = valid_rows(x)
        invalid += int((~ok).sum())
        x = x[ok]
        if not len(x):
            return
        records = [dict(zip(FEATURES, map(float, row), strict=True)) for row in x]
        ra, rb = a.predict(records), b.predict(records)
        for side, r in (("a", ra), ("b", rb)):
            versions[side].add(r["model_version"])
            pods[side].add(r["pod"])
        for i, (pa, pb) in enumerate(zip(ra["results"], rb["results"], strict=True)):
            d = abs(pa["score"] - pb["score"])
            exact += d == 0.0
            max_abs = max(max_abs, d)
            if pa["score"]:
                max_rel = max(max_rel, d / abs(pa["score"]))
            anomalies["a"] += pa["anomaly"]
            anomalies["b"] += pb["anomaly"]
            if pa["anomaly"] != pb["anomaly"]:
                diff_decisions += 1
                if len(examples) < 10:
                    examples.append(
                        {"row": n + i, "a": pa, "b": pb, "record": records[i]}
                    )
        n += len(records)

    with open(args.file, newline="") as f:
        reader = csv.reader(f)
        header = next(reader)
        idx = [header.index(c) for c in FEATURES]
        rows: list[list[float]] = []
        for row in reader:
            if args.limit and n + len(rows) >= args.limit:
                break
            rows.append([float(row[i]) for i in idx])
            if len(rows) == args.chunk:
                flush(rows)
                rows = []
        if rows:
            flush(rows)

    print(
        json.dumps(
            {
                "file": args.file,
                "records_compared": n,
                "records_invalid_skipped": invalid,
                "chunk": args.chunk,
                "scores_exactly_equal": exact,
                "scores_max_abs_diff": max_abs,
                "scores_max_rel_diff": max_rel,
                "decisions_different": diff_decisions,
                "anomalies": anomalies,
                "model_version": {k: sorted(v) for k, v in versions.items()},
                "pods": {k: sorted(v) for k, v in pods.items()},
                "time_s": round(time.perf_counter() - t0, 1),
                "request_ms_total": {"a": round(a.ms), "b": round(b.ms)},
                "examples_different": examples,
            }
        )
    )
    return 0


# ====================================================================== on the host
ROOT = Path(__file__).resolve().parent.parent
RAW = ROOT / "results" / "raw"


def kubectl(*args: str, stdin: str | None = None) -> str:
    r = subprocess.run(
        ["kubectl", *args], input=stdin, capture_output=True, text=True, check=False
    )
    if r.returncode != 0:
        raise RuntimeError(f"kubectl {' '.join(args[:3])}...: {r.stderr.strip()}")
    return r.stdout


def sh(*cmd: str) -> str:
    return subprocess.run(
        cmd, capture_output=True, text=True, check=False
    ).stdout.strip()


def ready_pod(role: str) -> dict:
    items = json.loads(
        kubectl("get", "pods", "-l", f"app=ad,role={role}", "-o", "json")
    )["items"]
    ok = [
        p
        for p in items
        if "deletionTimestamp" not in p["metadata"]
        and any(
            c["type"] == "Ready" and c["status"] == "True"
            for c in p["status"].get("conditions", [])
        )
    ]
    if len(ok) != 1:
        raise RuntimeError(
            f"need exactly one Ready pod with role={role}, got {len(ok)}"
        )
    return ok[0]


def on_host(args: argparse.Namespace) -> int:
    a, b = ready_pod("a"), ready_pod("b")
    url = "http://{}:8000"
    cmd = [
        "exec", "-i", a["metadata"]["name"], "--",
        "python", "-", "--in-pod",
        "--a", url.format(a["status"]["podIP"]),
        "--b", url.format(b["status"]["podIP"]),
        "--file", args.file, "--chunk", str(args.chunk), "--limit", str(args.limit),
    ]  # fmt: skip
    print(
        f"A {a['metadata']['name']} ({a['spec']['nodeName']})  vs  "
        f"B {b['metadata']['name']} ({b['spec']['nodeName']}) - {args.file}",
        file=sys.stderr,
    )
    result = json.loads(kubectl(*cmd, stdin=Path(__file__).read_text()))

    RAW.mkdir(parents=True, exist_ok=True)
    nums = [
        int(m.group(1))
        for f in RAW.iterdir()
        if (m := re.match(r"^EQ_r(\d+)\.json$", f.name))
    ]
    out = RAW / f"EQ_r{max(nums, default=0) + 1:02d}.json"
    meta = {
        "pods": {
            side: {
                "name": p["metadata"]["name"],
                "node": p["spec"]["nodeName"],
                "image": p["status"]["containerStatuses"][0]["imageID"],
                "env": {
                    e["name"]: e.get("value", "<from secret>")
                    for e in p["spec"]["containers"][0].get("env", [])
                    if e["name"]
                    in ("ROLE", "TRAIN_ON_START", "LOAD_ON_START", "MODEL_URI")
                },
            }
            for side, p in (("a", a), ("b", b))
        },
        "git": {
            "commit": sh("git", "-C", str(ROOT), "rev-parse", "HEAD"),
            "dirty": bool(sh("git", "-C", str(ROOT), "status", "--porcelain")),
        },
        "t_wall": time.time(),
    }
    out.write_text(json.dumps({**result, "meta": meta}, indent=2) + "\n")

    same_version = result["model_version"]["a"] == result["model_version"]["b"]
    print(
        f"{out.relative_to(ROOT)}: {result['records_compared']} records "
        f"(+{result['records_invalid_skipped']} invalid skipped), "
        f"model {result['model_version']['a']} vs {result['model_version']['b']}\n"
        f"  different decisions: {result['decisions_different']}\n"
        f"  scores exactly equal: {result['scores_exactly_equal']}, "
        f"max |diff| {result['scores_max_abs_diff']:.3g}\n"
        f"  anomalies A/B: {result['anomalies']['a']}/{result['anomalies']['b']}, "
        f"{result['time_s']} s"
    )
    return 0 if result["decisions_different"] == 0 and same_version else 1


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    p.add_argument(
        "--file", default="/data/ciciot2023/test.csv", help="path in the pod"
    )
    p.add_argument("--chunk", type=int, default=1000, help="records per request")
    p.add_argument("--limit", type=int, default=0, help="compare at most N (0 = all)")
    p.add_argument("--in-pod", action="store_true", help=argparse.SUPPRESS)
    p.add_argument("--a", help=argparse.SUPPRESS)
    p.add_argument("--b", help=argparse.SUPPRESS)
    args = p.parse_args(argv)
    return in_pod(args) if args.in_pod else on_host(args)


if __name__ == "__main__":
    sys.exit(main())
