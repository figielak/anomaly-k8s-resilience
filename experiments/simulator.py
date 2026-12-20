"""Traffic simulator: CIC-IoT2023 records (good, attacks) and broken records (bad) to /predict.

Modes:
    good     BENIGN records from the test set (normal traffic)
    attack   records of attacks from the test set (should come back anomaly=true)
    bad      broken records, cycling through the kinds below (fault F5: all must give 422)
    mixed    good with a share of bad (--bad-ratio)

Kinds of bad records (what a broken sensor or exporter, or an attacker, may send):
    nan         a value NaN                     infinity   a value Infinity
    negative    a count below zero              fraction   a flag share above 1
    missing     one feature missing             extra      an unknown extra field
    string      a number sent as text           boolean    true instead of a number
    not_json    a body that is not JSON         empty      an empty list
The service must reject each with 422 and raise the bad-input alarm, but never restart,
never leave traffic and never trigger a failover (that is checked in the experiment).

Each request = new TCP connection (like the prober), so kube-proxy spreads them over
all Ready pods. Results: CSV  t_wall, t_mono, mode, kind, status_code, latency_ms,
anomaly, pod, error.  Standard library only; the data come from data/ciciot2023/test.csv.

    python3 experiments/simulator.py --mode bad --rate 10 --duration 30 --out /tmp/sim.csv
"""

from __future__ import annotations

import argparse
import csv
import http.client
import json
import random
import sys
import time
from itertools import cycle
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent.parent
FIELDS = [
    "t_wall", "t_mono", "mode", "kind", "status_code",
    "latency_ms", "anomaly", "pod", "error",
]  # fmt: skip
BAD_KINDS = (
    "nan", "infinity", "negative", "fraction", "missing",
    "extra", "string", "boolean", "not_json", "empty",
)  # fmt: skip


def load_records(path: Path, n: int, seed: int) -> tuple[list[dict], list[dict]]:
    """First n BENIGN and n attack records of the test set (shuffled with a fixed seed)."""
    good, attack = [], []
    with path.open(newline="") as f:
        for row in csv.DictReader(f):
            label = row.pop("Label")
            rec = {k: float(v) for k, v in row.items()}
            target = good if label == "BENIGN" else attack
            if len(target) < n:
                target.append(rec)
            if len(good) >= n and len(attack) >= n:
                break
    rnd = random.Random(seed)
    rnd.shuffle(good)
    rnd.shuffle(attack)
    return good, attack


def broken(rec: dict, kind: str) -> str:
    """A JSON body (text) with one specific defect."""
    r = dict(rec)
    if kind == "nan":
        # json.dumps writes NaN (not valid JSON, but Python parsers accept it)
        r["Rate"] = float("nan")
    elif kind == "infinity":
        r["Tot sum"] = float("inf")
    elif kind == "negative":
        r["ack_count"] = -5.0
    elif kind == "fraction":
        r["syn_flag_number"] = 3.0
    elif kind == "missing":
        r.pop("Header_Length")
    elif kind == "extra":
        r["src_ip"] = 1.0
    elif kind == "string":
        r["Rate"] = "fast"
    elif kind == "boolean":
        r["TCP"] = True
    elif kind == "not_json":
        return "Header_Length=32;Rate=1545.8"
    elif kind == "empty":
        return "[]"
    return json.dumps(r)


def send(host: str, port: int, path: str, body: str, timeout: float) -> dict:
    t_wall, t0 = time.time(), time.monotonic()
    row = {"t_wall": f"{t_wall:.6f}", "t_mono": f"{t0:.6f}", "status_code": "",
           "anomaly": "", "pod": "", "error": ""}  # fmt: skip
    conn = http.client.HTTPConnection(host, port, timeout=timeout)
    try:
        conn.request("POST", path, body.encode(), {"Content-Type": "application/json",
                                                   "Connection": "close"})  # fmt: skip
        resp = conn.getresponse()
        data = resp.read()
        row["status_code"] = resp.status
        if resp.status == 200:
            out = json.loads(data)
            row["anomaly"] = int(out.get("anomaly", False))
            row["pod"] = out.get("pod", "")
    except (OSError, http.client.HTTPException, ValueError) as e:
        row["error"] = type(e).__name__
    finally:
        conn.close()
    row["latency_ms"] = f"{(time.monotonic() - t0) * 1000:.2f}"
    return row


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    p.add_argument("--mode", choices=["good", "attack", "bad", "mixed"], required=True)
    p.add_argument("--url", default="http://localhost:8080/predict")
    p.add_argument("--rate", type=float, default=10.0, help="requests per second")
    p.add_argument("--duration", type=float, default=30.0, help="[s]")
    p.add_argument("--bad-ratio", type=float, default=0.3, help="mixed: share of bad")
    p.add_argument("--timeout", type=float, default=2.0)
    p.add_argument("--seed", type=int, default=42)
    p.add_argument(
        "--data", type=Path, default=ROOT / "data" / "ciciot2023" / "test.csv"
    )
    p.add_argument("--out", type=Path, required=True, help="CSV of every request")
    args = p.parse_args(argv)

    u = urlsplit(args.url)
    good, attack = load_records(args.data, 2000, args.seed)
    rnd = random.Random(args.seed)
    kinds = cycle(BAD_KINDS)

    def next_request() -> tuple[str, str, str]:
        mode = args.mode
        if mode == "mixed":
            mode = "bad" if rnd.random() < args.bad_ratio else "good"
        if mode == "good":
            return mode, "benign", json.dumps(rnd.choice(good))
        if mode == "attack":
            return mode, "attack", json.dumps(rnd.choice(attack))
        kind = next(kinds)
        return mode, kind, broken(rnd.choice(good), kind)

    args.out.parent.mkdir(parents=True, exist_ok=True)
    counts: dict[str, int] = {}
    interval = 1.0 / args.rate
    with args.out.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS)
        w.writeheader()
        start = time.monotonic()
        n = int(args.duration * args.rate)
        for k in range(n):
            delay = start + k * interval - time.monotonic()
            if delay > 0:
                time.sleep(delay)
            mode, kind, body = next_request()
            row = send(u.hostname, u.port or 80, u.path or "/", body, args.timeout)
            w.writerow({**row, "mode": mode, "kind": kind})
            key = f"{mode}/{kind}:{row['status_code'] or row['error']}"
            counts[key] = counts.get(key, 0) + 1
    print(f"{args.out}: {n} requests", file=sys.stderr)
    for key, c in sorted(counts.items()):
        print(f"  {key:<28} {c}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
