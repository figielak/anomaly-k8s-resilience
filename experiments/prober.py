"""Prober: zewnętrzny pomiar dostępności usługi.

Co `--interval` sekund wysyła żądanie do usługi i zapisuje wynik do CSV:
    t_wall, t_mono, ok, status_code, latency_ms, pod, error

Założenia pomiarowe (ważne dla interpretacji wyników):
- Każde żądanie = NOWE połączenie TCP. kube-proxy wybiera pod per połączenie,
  więc keep-alive przykleiłby nas do jednego poda (jak port-forward) i ukrył przepięcie.
- Żądania wysyłane są sekwencyjnie według stałej siatki czasu (t0 + k*interval),
  a nie „sleep po żądaniu” – czas odpowiedzi nie przesuwa częstotliwości próbkowania.
  Jeśli żądanie trwa dłużej niż interwał (np. timeout), zaległe takty są pomijane;
  rozdzielczość pomiaru w czasie awarii spada wtedy do ~timeout.
- ok = 1 tylko dla HTTP 200. Błąd sieciowy → status_code puste, typ błędu w `error`.
- Treść żądania = poprawny rekord CIC-IoT2023 (domyślnie experiments/record_benign.json), więc
  prober mierzy dostępność MODELU, nie samego HTTP: zawieszony model daje 503,
  czyli przestój. Pusty `{}` dałby 422 (i alarm złych danych w usłudze).

Tylko biblioteka standardowa – prober nie zależy od niczego, co testujemy.

Przykład:
    python experiments/prober.py --duration 60 --out results/raw/F1_cold_r01.csv
"""

from __future__ import annotations

import argparse
import csv
import http.client
import json
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit

FIELDS = ["t_wall", "t_mono", "ok", "status_code", "latency_ms", "pod", "error"]
DEFAULT_BODY_FILE = Path(__file__).resolve().parent / "record_benign.json"


def probe(
    host: str, port: int, method: str, path: str, body: bytes | None, timeout: float
) -> dict:
    """Jedno żądanie na świeżym połączeniu. Nigdy nie rzuca wyjątku."""
    t_wall = time.time()
    t0 = time.monotonic()
    row = {
        "t_wall": f"{t_wall:.6f}",
        "t_mono": f"{t0:.6f}",
        "ok": 0,
        "status_code": "",
        "latency_ms": "",
        "pod": "",
        "error": "",
    }
    conn = http.client.HTTPConnection(host, port, timeout=timeout)
    try:
        headers = {"Connection": "close"}
        if body is not None:
            headers["Content-Type"] = "application/json"
        conn.request(method, path, body=body, headers=headers)
        resp = conn.getresponse()
        data = resp.read()
        row["status_code"] = resp.status
        row["ok"] = int(resp.status == 200)
        try:
            row["pod"] = json.loads(data).get("pod", "")
        except (ValueError, AttributeError):
            pass
    except (OSError, http.client.HTTPException) as exc:
        # socket.timeout ⊂ OSError; ConnectionRefusedError/ResetError też.
        row["error"] = type(exc).__name__
    finally:
        conn.close()
    row["latency_ms"] = f"{(time.monotonic() - t0) * 1000:.2f}"
    return row


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    p.add_argument(
        "--url",
        default="http://localhost:8080/predict",
        help="adres usługi (NodePort, nie port-forward)",
    )
    p.add_argument("--method", default="POST")
    p.add_argument(
        "--body-file",
        type=Path,
        default=DEFAULT_BODY_FILE,
        help="plik z treścią JSON żądania (domyślnie rekord BENIGN z test.csv)",
    )
    p.add_argument(
        "--body",
        default=None,
        help="treść JSON wprost (nadpisuje --body-file); pusty napis = bez treści",
    )
    p.add_argument(
        "--interval", type=float, default=0.1, help="odstęp między żądaniami [s]"
    )
    p.add_argument(
        "--timeout", type=float, default=0.5, help="timeout pojedynczego żądania [s]"
    )
    p.add_argument("--duration", type=float, default=60.0, help="czas pomiaru [s]")
    p.add_argument("--out", type=Path, required=True, help="plik CSV wyników")
    args = p.parse_args(argv)

    url = urlsplit(args.url)
    if url.scheme != "http" or not url.hostname:
        p.error("obsługiwany jest tylko http://host[:port]/ścieżka")
    host, port, path = url.hostname, url.port or 80, url.path or "/"
    if args.body is not None:
        body = args.body.encode() if args.body else None
    else:
        body = args.body_file.read_bytes()

    args.out.parent.mkdir(parents=True, exist_ok=True)
    n = n_ok = 0
    with args.out.open("w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=FIELDS)
        writer.writeheader()
        start = time.monotonic()
        end = start + args.duration
        tick = start
        try:
            while tick < end:
                delay = tick - time.monotonic()
                if delay > 0:
                    time.sleep(delay)
                row = probe(host, port, args.method, path, body, args.timeout)
                writer.writerow(row)
                f.flush()  # przy przerwaniu (Ctrl+C) dane do tej chwili zostają na dysku
                n += 1
                n_ok += row["ok"]
                # następny takt siatki, pomijając te, które minęły w trakcie żądania
                now = time.monotonic()
                tick += args.interval
                if tick < now:
                    tick += ((now - tick) // args.interval + 1) * args.interval
        except KeyboardInterrupt:
            pass

    print(f"{args.out}: {n} żądań, {n - n_ok} nieudanych", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
