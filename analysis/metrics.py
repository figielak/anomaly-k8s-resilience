"""Metryki z CSV probera (wersja 0).

Dla każdego pliku:
- requests / failed / fail_% – liczba żądań i nieudanych (ok=0),
- outages – liczba okien ciągłych błędów,
- downtime_s – NAJDŁUŻSZE okno ciągłych błędów, mierzone od pierwszego nieudanego
  żądania do pierwszego udanego po nim (t_mono). Jeśli usługa nie wróciła do końca
  pomiaru, okno liczymy do ostatniego żądania i oznaczamy `*` (dolne ograniczenie).
  Rozdzielczość: ~interwał probera (100 ms); w czasie timeoutów ~timeout (500 ms).
- pods – ile różnych podów odpowiedziało (w hot widać przepięcie).

Przy kilku plikach dodatkowo średnia i odchylenie standardowe przestoju.

Przykład:
    python analysis/metrics.py results/raw/F1_cold_r*.csv
"""

from __future__ import annotations

import argparse
import csv
import statistics
import sys
from dataclasses import dataclass
from pathlib import Path


@dataclass
class Metrics:
    file: str
    requests: int
    failed: int
    outages: int
    downtime_s: float
    recovered: bool
    pods: int

    @property
    def fail_pct(self) -> float:
        return 100 * self.failed / self.requests if self.requests else 0.0


def compute(path: Path) -> Metrics:
    with path.open(newline="") as f:
        rows = [(float(r["t_mono"]), r["ok"] == "1", r["pod"]) for r in csv.DictReader(f)]
    if not rows:
        raise ValueError(f"{path}: pusty plik")

    windows: list[tuple[float, float, bool]] = []  # (początek, koniec, czy wróciła)
    start = None
    for t, ok, _ in rows:
        if not ok and start is None:
            start = t
        elif ok and start is not None:
            windows.append((start, t, True))
            start = None
    if start is not None:
        windows.append((start, rows[-1][0], False))

    longest = max(windows, key=lambda w: w[1] - w[0], default=(0.0, 0.0, True))
    return Metrics(
        file=path.name,
        requests=len(rows),
        failed=sum(not ok for _, ok, _ in rows),
        outages=len(windows),
        downtime_s=longest[1] - longest[0],
        recovered=longest[2],
        pods=len({pod for _, _, pod in rows if pod}),
    )


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("files", nargs="+", type=Path, help="pliki CSV z probera")
    args = p.parse_args(argv)

    results = [compute(f) for f in args.files]
    print(f"{'file':<32} {'requests':>8} {'failed':>7} {'fail_%':>7} {'outages':>7} {'downtime_s':>11} {'pods':>4}")
    for m in results:
        mark = "" if m.recovered else "*"
        print(f"{m.file:<32} {m.requests:>8} {m.failed:>7} {m.fail_pct:>7.2f} {m.outages:>7} "
              f"{m.downtime_s:>10.3f}{mark:1} {m.pods:>4}")

    if len(results) > 1:
        d = [m.downtime_s for m in results]
        print(f"\ndowntime_s: n={len(d)} mean={statistics.mean(d):.3f} "
              f"stdev={statistics.stdev(d):.3f} min={min(d):.3f} max={max(d):.3f}")
    if any(not m.recovered for m in results):
        print("* usługa nie wróciła przed końcem pomiaru – przestój jest dolnym ograniczeniem")
    return 0


if __name__ == "__main__":
    sys.exit(main())
