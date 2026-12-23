"""Figures for the report: results/processed + results/raw (read only) -> results/plots/*.pdf.

The studied strategy (warm) is always orange, everything it is compared with is grey-blue.

    availability.pdf   prober answers around F1, one repetition per strategy
    downtime.pdf       how long the service was down: every trial and the median
    stages.pdf         where the time went: start or detection, model, traffic (medians)
    example_run.pdf    one typical F3 x warm repetition: client, A, controller, B
    sizes.pdf          how much data each way of recovery needs
    cost.pdf           gain and price side by side: downtime and memory kept ready

Run `make stages FAULT=<F>` first for F1 and F3 (results/processed/<F>_stages.csv).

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

# "zero" is the name of the retraining runs in results/raw (reference, not a strategy)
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


# Shared typography and axes of the full-width report figures.
NAMES = {"zero": "Ponowne uczenie", "cold": "Zimna", "warm": "Ciepła", "hot": "Gorąca"}
INK, BLUE, PALE, RED = "#182c3f", "#17577c", "#a9cddd", "#a33320"
WARM, OTHER = "#e0661a", "#8da2b0"  # the studied strategy and its alternatives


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
            color = BLUE if pod.startswith("ad-a") else WARM
            ax.plot([t, t], [2.74, 3.26], lw=1.6, color=color)
    band(3, fail, back, RED, f"brak odpowiedzi {seconds(back - fail, 1)} s", "white")
    ax.text(-0.45, 3.42, "odpowiada A", fontsize=8.5, color=BLUE)
    ax.text(back, 3.42, "odpowiada B", fontsize=8.5, color="#a84708")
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
    band(0, b_ready, end, WARM, "gotowy", "white")
    fig.savefig(OUT / "example_run.pdf", pad_inches=0.04)
    plt.close(fig)


def availability(rep: str = "r01") -> None:
    fig, ax = plt.subplots(
        figsize=(WIDTH, 2.05), gridspec_kw={"left": 0.24, "right": 0.77}
    )
    ax.set_yticks(range(4), [NAMES[s] for s in reversed(ORDER)])
    ax.set(xlim=(-2, 16), ylim=(-0.55, 3.55))
    time_axis(ax, range(-2, 17, 2), "Czas od usunięcia A [s]")
    accent_warm(ax)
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
        ax.barh(y, 18, left=-2, height=0.44, color=PALE)  # service answers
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


def accent_warm(ax) -> None:
    for label in ax.get_yticklabels():
        if label.get_text().startswith(NAMES["warm"]):
            label.set(color=WARM, weight="bold")


def downtime() -> None:
    fig, axes = plt.subplots(
        2,
        1,
        figsize=(WIDTH, 3.7),
        sharex=True,
        gridspec_kw={"left": 0.24, "right": 0.9, "height_ratios": (4, 3)},
    )
    panels = [("F1", "Usunięcie poda A", ORDER), ("F3", "Brak pamięci w A", ORDER[1:])]
    for ax, (fault, title, order) in zip(axes, panels, strict=True):
        rows = stages(fault)
        order = order[::-1]
        ax.set_yticks(range(len(order)), [NAMES[s] for s in order])
        ax.set(xlim=(0, 15), ylim=(-0.6, len(order) - 0.4))
        time_axis(ax, range(0, 16, 3), "")
        ax.set_title(title, loc="left", fontsize=10.5, weight="bold", color=INK)
        accent_warm(ax)
        for y, strategy in enumerate(order):
            data = [float(r["downtime"]) for r in rows if r["strategy"] == strategy]
            mid = statistics.median(data)
            color = WARM if strategy == "warm" else OTHER
            ax.barh(y, mid, height=0.56, color=color)
            # Every trial, spread vertically so that equal results stay visible.
            offsets = [0.4 * (i / (len(data) - 1) - 0.5) for i in range(len(data))]
            ax.scatter(
                data,
                [y + o for o in offsets],
                s=11,
                color=INK,
                edgecolor="white",
                lw=0.5,
                zorder=3,
                clip_on=False,
            )
            ax.text(
                max(data) + 0.3,
                y,
                seconds(mid) + " s",
                va="center",
                fontsize=11,
                weight="bold",
                color=INK,
            )
    axes[1].set_xlabel("Przestój [s]", fontsize=10, color=INK)
    fig.subplots_adjust(hspace=0.42)
    fig.savefig(OUT / "downtime.pdf", pad_inches=0.04)
    plt.close(fig)


def stage_table() -> list[tuple[str, tuple[float, float, float]]]:
    """Rows of stages.pdf: seconds from the fault to the end of each of three stages."""
    f1, f3 = stages("F1"), stages("F3")
    out = []
    for name, rows, strategy in [
        ("Ponowne uczenie", f1, "zero"),
        ("Zimna", f1, "cold"),
        ("Ciepła", f1, "warm"),
        ("Ciepła, brak pamięci", f3, "warm"),
    ]:
        if strategy == "warm":
            begin, ready = (
                med(rows, strategy, "detected"),
                med(rows, strategy, "b_ready"),
            )
        else:
            ready = med(rows, strategy, "a_model_ready")
            work = (
                med(rows, strategy, "a_train_s")
                if strategy == "zero"
                else med(rows, strategy, "a_load_ms") / 1000
            )
            begin = ready - work
        out.append((name, (begin, ready, med(rows, strategy, "first_ok"))))
    return out


def stages_plot() -> None:
    table = stage_table()[::-1]
    fig, ax = plt.subplots(
        figsize=(WIDTH, 2.3), gridspec_kw={"left": 0.28, "right": 0.9}
    )
    ax.set_yticks(range(len(table)), [name for name, _ in table])
    ax.set(xlim=(0, 14.6), ylim=(-0.55, len(table) - 0.45))
    time_axis(ax, range(0, 15, 2), "Czas od awarii [s]")
    accent_warm(ax)
    names = ("Wykrycie awarii lub start kontenera", "Model", "Skierowanie ruchu")
    for y, (_, ends) in enumerate(table):
        left = 0.0
        for name, end, color in zip(names, ends, (OTHER, INK, PALE), strict=True):
            ax.barh(
                y,
                end - left,
                left=left,
                height=0.56,
                color=color,
                edgecolor="white",
                lw=0.5,
                label=name if y == 0 else None,
            )
            if end - left > 0.75:
                ax.text(
                    (left + end) / 2,
                    y,
                    seconds(end - left, 1),
                    ha="center",
                    va="center",
                    fontsize=9,
                    color="white" if color == INK else INK,
                )
            left = end
        ax.text(
            left + 0.2,
            y,
            seconds(left, 1) + " s",
            va="center",
            fontsize=10.5,
            weight="bold",
            color=INK,
        )
    ax.legend(
        loc="upper left",
        bbox_to_anchor=(-0.42, -0.3),
        ncol=3,
        frameon=False,
        fontsize=9.5,
        handlelength=1.2,
        columnspacing=1.2,
    )
    fig.savefig(OUT / "stages.pdf", pad_inches=0.04)
    plt.close(fig)


def readings() -> dict:
    return json.loads((RAW / "SIZES_r01.json").read_text())


def sizes() -> None:
    d = readings()
    anon = max(s["RssAnon_kb"] for s in d["process_memory"]["states"]) * 1024
    # Linear axis on purpose: the snapshot is too small to be seen next to the rest.
    items = [
        ("Migawka modelu", d["snapshot_on_ftp"]["total_bytes"] / 1e6),
        ("Zrzut procesu (szacunek)", anon / 1e6),
        ("Dane uczące", d["data"]["train_csv_bytes"] / 1e6),
        ("Obraz kontenera", d["image"]["compressed_layers_mb"]),
    ][::-1]
    fig, ax = plt.subplots(
        figsize=(WIDTH, 1.75), gridspec_kw={"left": 0.31, "right": 0.88}
    )
    ax.set_yticks(range(len(items)), [n for n, _ in items])
    ax.set(xlim=(0, 430), ylim=(-0.55, len(items) - 0.45))
    time_axis(ax, range(0, 401, 100), "Rozmiar [MB]")
    for y, (name, mb) in enumerate(items):
        snapshot = name.startswith("Migawka")
        ax.barh(y, mb, height=0.56, color=WARM if snapshot else OTHER)
        value = seconds(mb, 2 if snapshot else 0) + " MB"
        ax.text(mb + 6, y, value, va="center", fontsize=10.5, weight="bold", color=INK)
        if snapshot:
            ax.get_yticklabels()[y].set(color=WARM, weight="bold")
    fig.savefig(OUT / "sizes.pdf", pad_inches=0.04)
    plt.close(fig)


def cost() -> None:
    rss = {
        s["state"]: s["VmRSS_kb"] / 1024 for s in readings()["process_memory"]["states"]
    }

    def find(prefix: str) -> float:
        return next(v for k, v in rss.items() if k.startswith(prefix))

    a = find("warm, A with model")
    memory = {  # pod A, pod B
        "cold": (a, 0),
        "warm": (a, find("warm, B without model")),
        "hot": (find("hot, copy A"), find("hot, copy B")),
    }
    order = ORDER[1:][::-1]
    fig, (left, right) = plt.subplots(
        1,
        2,
        figsize=(WIDTH, 2.15),
        sharey=True,
        gridspec_kw={"left": 0.12, "right": 0.95, "wspace": 0.24},
    )
    left.set_yticks(range(3), [NAMES[s] for s in order])
    left.set(xlim=(0, 5.6), ylim=(-0.55, 2.55))
    right.set(xlim=(0, 620))
    time_axis(left, range(6), "Przestój [s]")
    time_axis(right, range(0, 601, 200), "Pamięć przed awarią [MiB]")
    accent_warm(left)
    for ax, title in [(left, "Zysk: krótsza przerwa"), (right, "Koszt: zajęta pamięć")]:
        ax.set_title(title, loc="left", fontsize=10.5, weight="bold", color=INK)
    f1, f3 = stages("F1"), stages("F3")
    for y, strategy in enumerate(order):
        color = WARM if strategy == "warm" else OTHER
        for rows, dy, alpha, name in [
            (f1, 0.19, 1, "usunięcie poda"),
            (f3, -0.19, 0.5, "brak pamięci"),
        ]:
            value = med(rows, strategy, "downtime")
            left.barh(y + dy, value, height=0.34, color=color, alpha=alpha)
            label = seconds(value) + (f" ({name})" if strategy == "warm" else "")
            left.text(value + 0.1, y + dy, label, va="center", fontsize=9, color=INK)
        pod_a, pod_b = memory[strategy]
        right.barh(y, pod_a, height=0.56, color=color, alpha=0.5)
        right.text(pod_a / 2, y, "pod A", ha="center", va="center", fontsize=9)
        if pod_b:
            right.barh(
                y, pod_b, left=pod_a, height=0.56, color=color, edgecolor="white"
            )
            right.text(
                pod_a + pod_b / 2, y, "pod B", ha="center", va="center", fontsize=9
            )
        right.text(
            pod_a + pod_b + 10,
            y,
            f"{pod_a + pod_b:.0f}",
            va="center",
            fontsize=10.5,
            weight="bold",
            color=INK,
        )
    fig.savefig(OUT / "cost.pdf", pad_inches=0.04)
    plt.close(fig)


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    for name, draw in {
        "availability": availability,
        "downtime": downtime,
        "stages": stages_plot,
        "example_run": example_run,
        "sizes": sizes,
        "cost": cost,
    }.items():
        draw()
        print(f"-> results/plots/{name}.pdf")


if __name__ == "__main__":
    main()
