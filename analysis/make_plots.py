"""Figures for the report: results/processed + results/raw (read only) -> results/plots/*.pdf.

    gantt.pdf          stages of the downtime after F1 (medians), retraining and S1-S3   RQ1, RQ2
    example_run.pdf    one typical F3 x warm repetition: client, A, controller, B        RQ2, RQ4
    availability.pdf   prober answers around F1, one repetition per strategy             RQ2
    downtime.pdf       downtime per fault x strategy (all repetitions)                   RQ2, RQ4
    sizes.pdf          snapshot, image, data, process dump estimate (log scale)          RQ1
    cost.pdf           memory kept ready vs median downtime after F1                     RQ3

Run `make stages FAULT=<F>` first for F1, F3, F-SHA and F5 (results/processed/<F>_stages.csv).

    .venv/bin/python analysis/make_plots.py
"""

from __future__ import annotations

import csv
import json
import statistics
from pathlib import Path

import matplotlib

matplotlib.use("pdf")
import matplotlib.pyplot as plt

ROOT = Path(__file__).resolve().parent.parent
RAW = ROOT / "results" / "raw"
PROC = ROOT / "results" / "processed"
OUT = ROOT / "results" / "plots"

# "zero" is the name of the retraining runs in results/raw (old strategy, now the RQ1 reference)
LABEL = {
    "zero": "ponowne uczenie",
    "cold": "cold (S1)",
    "warm": "warm (S2)",
    "hot": "hot (S3)",
}
COLOR = {"zero": "#7f7f7f", "cold": "#1f77b4", "warm": "#ff7f0e", "hot": "#2ca02c"}
ORDER = ("zero", "cold", "warm", "hot")
WIDTH = 6.1  # inches, about \textwidth of the WEiI template

plt.rcParams.update(
    {
        "font.size": 9,
        "font.family": "serif",
        "axes.spines.top": False,
        "axes.spines.right": False,
        "savefig.bbox": "tight",
        "pdf.fonttype": 42,
    }
)


def stages(fault: str) -> list[dict]:
    with open(PROC / f"{fault}_stages.csv", newline="") as f:
        return list(csv.DictReader(f))


def med(rows: list[dict], strategy: str, col: str) -> float | None:
    v = [float(r[col]) for r in rows if r["strategy"] == strategy and r[col]]
    return statistics.median(v) if v else None


# Shared typography and axes for the three full-width report figures.
NAMES = {"zero": "Ponowne uczenie", "cold": "Zimna", "warm": "Ciepła", "hot": "Gorąca"}
INK, BLUE, PALE, RED = "#182c3f", "#17577c", "#a9cddd", "#a33320"


def seconds(value: float, digits: int = 2) -> str:
    return f"{value:.{digits}f}".replace(".", ",")


def time_axis(ax, ticks, label):
    ax.set_xticks(ticks)
    ax.set_xlabel(label, fontsize=10, color=INK)
    ax.set_axisbelow(True)
    ax.grid(axis="x", color="#d5dde2", lw=0.65)
    ax.spines[["left", "bottom"]].set_visible(False)
    ax.tick_params(length=0, pad=5, labelsize=10, colors=INK)


def column(ax, x, y, label, *, bold=False, align="right"):
    # Horizontal positions are fractions of the axis, vertical ones are data rows.
    ax.text(
        x,
        y,
        label,
        transform=ax.get_yaxis_transform(),
        va="center",
        ha=align,
        fontsize=10,
        weight="bold" if bold else "normal",
        color=INK,
    )


def gantt() -> None:
    rows = stages("F1")
    # Times from deletion, not outage lengths. In hot the model was already ready
    # and only one trial had a first success after an error.
    strategies = ("warm", "cold", "zero")
    fig, ax = plt.subplots(
        figsize=(WIDTH, 2.0), gridspec_kw={"left": 0.24, "right": 0.74}
    )
    ax.set_yticks(range(3), [NAMES[s] for s in strategies])
    ax.set(xlim=(0, 14), ylim=(-0.55, 2.55))
    time_axis(ax, range(0, 15, 2), "Czas od usunięcia A [s]")
    for y, strategy in enumerate(strategies):
        ready = med(
            rows, strategy, "b_ready" if strategy == "warm" else "a_model_ready"
        )
        success = med(rows, strategy, "first_ok")
        ax.barh(y, ready, height=0.54, color=BLUE)
        ax.barh(y, success - ready, left=ready, height=0.54, color=PALE)
        column(ax, 1.23, y, seconds(ready, 3) + " s")
        column(ax, 1.55, y, seconds(success, 3) + " s")
    column(ax, 1.23, 2.96, "Model", bold=True)
    column(ax, 1.55, 2.96, "HTTP 200", bold=True)
    ax.legend(
        ["Do gotowości modelu", "Od gotowości modelu do udanego żądania"],
        loc="upper left",
        bbox_to_anchor=(-0.46, -0.46),
        frameon=False,
        borderaxespad=0,
        fontsize=9.5,
        ncol=2,
        handlelength=1.3,
        columnspacing=1.3,
    )
    fig.savefig(OUT / "gantt.pdf", pad_inches=0.04)
    plt.close(fig)


def example_run(rep: str = "r11") -> None:
    """F3 x warm: r11 is the repetition closest to the medians of the series."""
    base = RAW / f"F3_warm_{rep}"
    events = [
        json.loads(x) for x in base.with_suffix(".jsonl").read_text().splitlines()
    ]
    t0 = next(e["t_mono"] for e in events if e["event"] == "fault_injected")

    def at(event: str, role: str | None = None) -> float:
        return next(
            e["t_mono"] - t0
            for e in events
            if e["event"] == event
            and e["t_mono"] >= t0
            and role in (None, e.get("role"))
        )

    def endpoint(prefix: str, after: float) -> float:
        return next(
            e["t_mono"] - t0
            for e in events
            if e["event"] == "endpoints"
            and e["t_mono"] - t0 >= after
            and any(p.startswith(prefix) for p in e["ready"])
        )

    with base.with_suffix(".csv").open(newline="") as f:
        probe = [
            (float(r["t_mono"]) - t0, r["ok"] == "1", r["pod"])
            for r in csv.DictReader(f)
        ]
    fail = next(t for t, ok, _ in probe if t >= 0 and not ok)
    back = next(t for t, ok, _ in probe if t > fail and ok)
    lost, detected = at("pod_not_ready", "a"), at("failover_detected")
    model_b = at("model_ready", "b")
    end = 4.6

    fig, ax = plt.subplots(
        figsize=(WIDTH, 2.5), gridspec_kw={"left": 0.17, "right": 0.99}
    )
    ax.set_yticks(range(4), ["Pod B", "Kontroler", "Pod A", "Klient"])
    ax.set(xlim=(-0.5, end), ylim=(-0.5, 3.75))
    time_axis(ax, range(5), "Czas od wywołania awarii [s]")
    ax.axvline(0, color=INK, lw=1.1, ls="--")

    def band(y, x0, x1, color, label="", ink=INK):
        ax.barh(y, x1 - x0, left=x0, height=0.52, color=color)
        ax.text(
            (x0 + x1) / 2, y, label, ha="center", va="center", fontsize=8.5, color=ink
        )

    for t, ok, pod in probe:
        if ok and -0.5 <= t <= end:
            color = BLUE if pod.startswith("ad-a") else "#d98a1f"
            ax.plot([t, t], [2.74, 3.26], lw=1.6, color=color)
    band(3, fail, back, RED, f"brak odpowiedzi {seconds(back - fail, 1)} s", "white")
    ax.text(-0.45, 3.42, "odpowiada A", fontsize=8.5, color=BLUE)
    ax.text(back, 3.42, "odpowiada B", fontsize=8.5, color="#a8650c")
    band(2, -0.5, lost, BLUE, "gotowy", "white")
    a_back = endpoint("ad-a", lost)
    band(2, lost, a_back, PALE, "OOMKilled, restart, wczytanie modelu")
    band(2, a_back, end, BLUE, "gotowy", "white")
    band(1, lost, detected, PALE, "czeka na A")
    ax.text(detected + 0.06, 1, "zleca B wczytanie", va="center", fontsize=8.5)
    b_ready = endpoint("ad-b", 0)
    band(0, -0.5, detected, "#e4eaee", "działa bez modelu")
    band(0, detected, model_b, INK)
    band(0, model_b, b_ready, PALE, "ma model")
    band(0, b_ready, end, BLUE, "gotowy", "white")
    fig.savefig(OUT / "example_run.pdf", pad_inches=0.04)
    plt.close(fig)


def availability(rep: str = "r01") -> None:
    fig, ax = plt.subplots(
        figsize=(WIDTH, 2.05), gridspec_kw={"left": 0.24, "right": 0.77}
    )
    ax.set_yticks(range(4), [NAMES[s] for s in reversed(ORDER)])
    ax.set(xlim=(-2, 16), ylim=(-0.55, 3.55))
    time_axis(ax, range(-2, 17, 2), "Czas od usunięcia A [s]")
    ax.axvline(0, color=INK, lw=1.1, ls="--")
    for x, name in [(1.21, "Błędy"), (1.47, "Przestój")]:
        column(ax, x, 3.98, name, bold=True)
    for y, strategy in enumerate(reversed(ORDER)):
        base = RAW / f"F1_{strategy}_{rep}"
        t0 = json.loads(base.with_suffix(".meta.json").read_text())["injection"][
            "t_mono"
        ]
        with base.with_suffix(".csv").open(newline="") as f:
            points = [
                (float(r["t_mono"]) - t0, r["ok"] == "1") for r in csv.DictReader(f)
            ]
        successes = [t for t, ok in points if ok]
        ax.scatter(
            successes, [y] * len(successes), marker="|", s=66, lw=0.85, color=BLUE
        )
        start = None
        longest = 0.0
        for t, ok in points:
            if not ok and start is None:
                start = t
            elif ok and start is not None:
                ax.barh(y, t - start, left=start, height=0.44, color=RED)
                longest = max(longest, t - start)
                start = None
        if start is not None:
            raise ValueError(f"{base}: incomplete outage")
        column(ax, 1.21, y, str(len(points) - len(successes)))
        column(ax, 1.47, y, seconds(longest, 1) + " s", bold=True)
    fig.savefig(OUT / "availability.pdf", pad_inches=0.04)
    plt.close(fig)


def downtime() -> None:
    # Each row shows the full observed range, including outliers and zero outages.
    fig, ax = plt.subplots(
        figsize=(WIDTH, 2.65), gridspec_kw={"left": 0.29, "right": 0.78}
    )
    ax.set(xlim=(-0.15, 5.2), ylim=(-0.48, 8.52), yticks=[])
    time_axis(ax, range(6), "Przestój [s]")
    for x, title, align in [
        (-0.51, "Awaria", "left"),
        (-0.05, "Rezerwa", "right"),
        (1.13, "n", "right"),
        (1.48, "Mediana", "right"),
    ]:
        column(ax, x, 9.18, title, align=align, bold=True)
    y = 8
    for fault in ("F3", "F1", "F-SHA", "F5"):
        rows = stages(fault)
        column(ax, -0.51, y, fault, align="left", bold=True)
        for strategy in ORDER[1:]:
            data = [float(r["downtime"]) for r in rows if r["strategy"] == strategy]
            if not data:
                continue
            mid = statistics.median(data)
            column(ax, -0.05, y, NAMES[strategy])
            column(ax, 1.13, y, str(len(data)))
            column(ax, 1.48, y, seconds(mid) + " s")
            ax.plot(
                [min(data), max(data)], [y, y], "|-", lw=1.8, ms=7, mew=1.3, color=BLUE
            )
            ax.scatter(mid, y, marker="D", s=29, color=INK, zorder=3)
            y -= 1
        if y >= 0:
            ax.axhline(
                y + 0.5, xmin=-0.51, xmax=1.48, color="#bdcad2", lw=0.55, clip_on=False
            )
    fig.savefig(OUT / "downtime.pdf", pad_inches=0.04)
    plt.close(fig)


# ------------------------------------------------------------------------------ sizes
def sizes() -> None:
    d = json.loads((RAW / "SIZES_r01.json").read_text())
    snap = d["snapshot_on_ftp"]["files_bytes"]
    anon = max(s["RssAnon_kb"] for s in d["process_memory"]["states"]) * 1024
    items = [
        ("wagi model.pt", snap["model.pt"]),
        ("rekordy kontrolne", snap["canary.json"]),
        ("cała migawka", d["snapshot_on_ftp"]["total_bytes"]),
        ("zrzut procesu (szacunek CRIU)", anon),
        ("dane uczące (CSV)", d["data"]["train_csv_bytes"]),
        ("obraz (skompresowany)", d["image"]["compressed_layers_mb"] * 10**6),
        ("obraz (rozpakowany)", d["image"]["unpacked_mb"]["whole_image"] * 10**6),
    ]
    fig, ax = plt.subplots(figsize=(WIDTH, 2.2))
    names = [n for n, _ in reversed(items)]
    vals = [v for _, v in reversed(items)]
    colors = [
        "#fd8d3c" if "migawk" in n or "model" in n or "kontrol" in n else "#9ecae1"
        for n in names
    ]
    ax.barh(names, vals, color=colors, edgecolor="black", lw=0.4)
    ax.set_xscale("log")
    for y, v in enumerate(vals):
        txt = f"{v / 1000:.0f} kB" if v < 10**6 else f"{v / 10**6:.0f} MB"
        ax.text(v * 1.3, y, txt, va="center", fontsize=7.5)
    ax.set_xlim(10**4, 2 * 10**10)
    ax.set_xlabel("rozmiar [B], skala logarytmiczna")
    fig.savefig(OUT / "sizes.pdf")
    plt.close(fig)


# ------------------------------------------------------------------------------- cost
def cost() -> None:
    d = json.loads((RAW / "SIZES_r01.json").read_text())
    st = {s["state"]: s["VmRSS_kb"] / 1024 for s in d["process_memory"]["states"]}

    def find(prefix: str) -> float:
        return next(v for k, v in st.items() if k.startswith(prefix))

    a = find("warm, A with model")
    mem = {
        "zero": 427,  # A after training (docs/09-przenoszenie-modelu.md), peak 1290 MiB
        "cold": a,
        "warm": a + find("warm, B without model"),
        "hot": find("hot, copy A") + find("hot, copy B"),
    }
    rows = stages("F1")
    fig, ax = plt.subplots(figsize=(WIDTH * 0.62, 2.4))
    for s in ORDER:
        dt = med(rows, s, "downtime")
        ax.scatter(
            mem[s], dt, s=40, color=COLOR[s], edgecolor="black", lw=0.5, zorder=3
        )
        ax.annotate(
            f"{LABEL[s]}\n{mem[s]:.0f} MiB; {dt:.2f} s".replace(".", ","),
            (mem[s], dt),
            textcoords="offset points",
            xytext={"warm": (-78, 2), "hot": (8, -6)}.get(s, (6, 4)),
            fontsize=7.5,
        )
    ax.set_xlim(200, 650)
    ax.set_ylim(-1, 16)
    ax.set_xlabel("pamięć utrzymywana przed awarią (VmRSS) [MiB]")
    ax.set_ylabel("mediana przestoju po F1 [s]")
    fig.savefig(OUT / "cost.pdf")
    plt.close(fig)


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    for f in (example_run, gantt, availability, downtime, sizes, cost):
        f()
        print(f"-> results/plots/{f.__name__}.pdf")


if __name__ == "__main__":
    main()
