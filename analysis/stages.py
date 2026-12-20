"""Downtime and its stages per repetition, and medians per strategy (RQ1, RQ2).

Reads results/raw/<FAULT>_<STRATEGY>_rNN.{csv,jsonl,meta.json} written by
experiments/run_experiment.py. Every time is in seconds AFTER the fault (fault_injected,
same CLOCK_MONOTONIC as the prober and the pods):

    downtime        longest run of failed prober requests (analysis/metrics.py)
    first_fail      first failed request after the fault
    first_ok        first successful request after the outage (service back)
    no_endpoints    the Service has no Ready pod (watcher, EndpointSlice)
    endpoints_back  the Service has a Ready pod again
    detected        failover-controller decided A is gone (warm)
    b_ready         container B has a verified model (service event model_ready, warm)
    a_scheduled     the new A got a node            \
    a_started       its process answers (startup)    > the replacement of A (all strategies;
    a_model_ready   its model is verified           /  after F3/F4 the restarted container)
    a_load_ms       how long loading the snapshot took in the new A (cold/warm/hot)
    a_train_s       data + training in the new A (zero)

Columns of the other faults (M7):

    victim_not_ready  the injured A stopped being Ready (readiness probe or node controller)
    victim_restart    its container was restarted by the kubelet (liveness, OOM)
    restart_reason    why the previous container ended (OOMKilled, Error, exit code)
    rejected          snapshots refused after the fault, "reason:version" (sha, version, canary)
    loaded_version    the version that the first model_ready after the fault reports
    load_failures     failed POST /admin/load-model of the failover-controller (retries)
    start_retries     failed start-up loads of a pod with LOAD_ON_START=1 (F-FTP in cold)
    bad_alarm         first bad_input_alarm of the service (F5)
    sim_422           F5: share of the simulator's bad requests answered with 422

Rows: results/processed/<FAULT>_stages.csv; printed: per-run table and medians.
Runs listed in results/rejected.csv (file, reason) are skipped: the raw files stay untouched,
the reason is kept next to them.

    python3 analysis/stages.py              # F1
    python3 analysis/stages.py --fault F1 --strategies warm hot
    python3 analysis/stages.py --fault F3
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import statistics
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from analysis.metrics import compute

RAW = ROOT / "results" / "raw"
REJECTED = ROOT / "results" / "rejected.csv"
OUT = ROOT / "results" / "processed"
# "zero" = retraining after F1 (M6 series, results/raw/F1_zero_*): reference for RQ1 only
ORDER = ("zero", "cold", "warm", "hot")
COLS = (
    "downtime",
    "first_fail",
    "first_ok",
    "no_endpoints",
    "endpoints_back",
    "detected",
    "b_ready",
    "a_scheduled",
    "a_started",
    "a_model_ready",
    "a_load_ms",
    "a_train_s",
    "victim_not_ready",
    "victim_restart",
    "restart_reason",
    "rejected",
    "loaded_version",
    "load_failures",
    "start_retries",
    "bad_alarm",
    "sim_422",
)
TEXT = {"restart_reason", "rejected", "loaded_version"}


def first(events: list[dict], t0: float, pred) -> float | None:
    for e in events:
        if e["t_mono"] >= t0 and pred(e):
            return round(e["t_mono"] - t0, 3)
    return None


def analyse(csv_path: Path) -> dict:
    base = csv_path.with_suffix("")
    events = [
        json.loads(x) for x in base.with_suffix(".jsonl").read_text().splitlines()
    ]
    meta = json.loads(base.with_suffix(".meta.json").read_text())
    fault = next(e for e in events if e["event"] == "fault_injected")
    t0, victim = fault["t_mono"], fault["pod"]

    with csv_path.open(newline="") as f:
        probe = [(float(r["t_mono"]), r["ok"] == "1") for r in csv.DictReader(f)]
    t_fail = next((t for t, ok in probe if t >= t0 and not ok), None)
    t_ok = next((t for t, ok in probe if t > t_fail and ok), None) if t_fail else None

    def new_a(e: dict) -> bool:
        # the replacement pod (F1, F6, ...) or the restarted victim container (F3, F4);
        # only events after the fault count (first/after filter on t0)
        return e.get("role") == "a"

    def victim_ev(name: str):
        return lambda e: e["event"] == name and e.get("pod") == victim

    row = {
        "file": csv_path.name,
        "strategy": meta["strategy"],
        "rep": meta["rep"],
        "downtime": round(compute(csv_path).downtime_s, 3),
        "first_fail": round(t_fail - t0, 3) if t_fail else None,
        "first_ok": round(t_ok - t0, 3) if t_ok else None,
        "no_endpoints": first(
            events, t0, lambda e: e["event"] == "endpoints" and e["n"] == 0
        ),
        "detected": first(events, t0, lambda e: e["event"] == "failover_detected"),
        "b_ready": first(
            events, t0, lambda e: e["event"] == "model_ready" and e.get("role") == "b"
        ),
        "a_scheduled": first(
            events, t0, lambda e: e["event"] == "pod_scheduled" and new_a(e)
        ),
        "a_started": first(
            events, t0, lambda e: e["event"] == "container_started" and new_a(e)
        ),
        "a_model_ready": first(
            events, t0, lambda e: e["event"] == "model_ready" and new_a(e)
        ),
    }
    ne = row["no_endpoints"]
    row["endpoints_back"] = (
        first(
            events,
            t0 + ne,
            lambda e: e["event"] == "endpoints" and e["n"] > 0,
        )
        if ne is not None
        else None
    )
    if row["endpoints_back"] is not None:
        row["endpoints_back"] = round(row["endpoints_back"] + ne, 3)

    def after(name: str) -> dict | None:
        return next(
            (
                e
                for e in events
                if e["t_mono"] >= t0 and e["event"] == name and new_a(e)
            ),
            None,
        )

    late = [e for e in events if e["t_mono"] >= t0]
    restart = next(
        (e for e in late if e["event"] == "container_restarted" and e["pod"] == victim),
        None,
    )
    row["victim_not_ready"] = first(events, t0, victim_ev("pod_not_ready"))
    row["victim_restart"] = first(events, t0, victim_ev("container_restarted"))
    row["restart_reason"] = (
        f"{restart.get('reason')}:{restart.get('exit_code')}" if restart else None
    )
    rej = [
        f"{e.get('reason')}:{e.get('version')}"
        for e in late
        if e["event"] == "snapshot_rejected"
    ]
    row["rejected"] = " ".join(rej) or None
    loaded = next((e for e in late if e["event"] == "model_ready"), None)
    row["loaded_version"] = loaded.get("version") if loaded else None
    fails = sum(e["event"] == "failover_load_failed" for e in late)
    row["load_failures"] = fails if row["detected"] is not None else None
    retries = sum(e["event"] == "start_retry" for e in late)
    row["start_retries"] = retries or None
    row["bad_alarm"] = first(events, t0, lambda e: e["event"] == "bad_input_alarm")
    sim = base.with_suffix(".sim.csv")
    row["sim_422"] = None
    if sim.exists():
        with sim.open(newline="") as f:
            codes = [r["status_code"] for r in csv.DictReader(f)]
        if codes:
            row["sim_422"] = round(codes.count("422") / len(codes), 3)

    ready, done = after("model_ready"), after("train_done")
    row["a_train_s"] = done.get("seconds_total") if done else None
    # after training model_ready only re-reads the local files: not a snapshot load
    row["a_load_ms"] = ready.get("total_ms") if ready and not done else None
    return row


def rejected() -> dict[str, str]:
    if not REJECTED.exists():
        return {}
    with REJECTED.open(newline="") as f:
        return {r["file"]: r["reason"] for r in csv.DictReader(f)}


def fmt(v) -> str:
    return "-" if v is None else f"{v:.2f}" if isinstance(v, float) else str(v)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    p.add_argument("--fault", default="F1")
    p.add_argument("--strategies", nargs="*", default=list(ORDER))
    args = p.parse_args(argv)

    pat = re.compile(rf"^{args.fault}_({'|'.join(args.strategies)})_r\d+\.csv$")
    files = sorted(f for f in RAW.iterdir() if pat.match(f.name))
    rows = []
    skip = rejected()
    for f in files:
        if f.name in skip:
            print(f"rejected {f.name}: {skip[f.name]}", file=sys.stderr)
            continue
        if not f.with_suffix(".jsonl").exists():
            continue  # older runs without events (Part 1)
        try:
            rows.append(analyse(f))
        except (StopIteration, KeyError, ValueError) as e:
            print(f"skip {f.name}: {e!r}", file=sys.stderr)
    if not rows:
        print("no runs found", file=sys.stderr)
        return 1

    OUT.mkdir(parents=True, exist_ok=True)
    out = OUT / f"{args.fault}_stages.csv"
    with out.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["file", "strategy", "rep", *COLS])
        w.writeheader()
        w.writerows(rows)

    cols = [c for c in COLS if any(r[c] is not None for r in rows)]
    head = f"{'file':<24}" + "".join(f" {c:>16}" for c in cols)
    print(head)
    for r in rows:
        print(f"{r['file']:<24}" + "".join(f" {fmt(r[c]):>16}" for c in cols))

    print(f"\nmedians [s, a_load_ms in ms; text: most common] - {args.fault}")
    print(f"{'strategy':<10}{'n':>4}" + "".join(f" {c:>16}" for c in cols))
    for s in [s for s in ORDER if s in args.strategies]:
        rs = [r for r in rows if r["strategy"] == s]
        if not rs:
            continue
        med = []
        for c in cols:
            vals = [r[c] for r in rs if r[c] is not None]
            if not vals:
                med.append(None)
            elif c in TEXT:
                med.append(Counter(vals).most_common(1)[0][0])
            else:
                med.append(round(statistics.median(vals), 3))
        print(f"{s:<10}{len(rs):>4}" + "".join(f" {fmt(v):>16}" for v in med))
    print(f"\n-> {out.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
