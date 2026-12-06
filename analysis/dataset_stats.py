"""Statystyki zbioru NSL-KDD do dokumentacji i raportu (Krok 2.1).

Liczy dla KDDTrain+ i KDDTest+:
- liczbę rekordów, kolumn, duplikatów,
- rozkład etykiet (normal / atak) i kategorii ataków (DoS, Probe, R2L, U2R),
- wartości cech kategorycznych i wartości obecne tylko w teście,
- zakres (min/max) cech numerycznych na zbiorze treningowym i cechy stałe.

Wynik: JSON (domyślnie results/processed/dataset_stats.json) + skrót na stdout.
Tylko biblioteka standardowa – bez zależności.

Przykład:
    python analysis/dataset_stats.py
"""

from __future__ import annotations

import argparse
import csv
import json
from collections import Counter
from pathlib import Path

# Kolejność kolumn wg dokumentacji KDD Cup 99 / NSL-KDD (41 cech + etykieta + difficulty).
FEATURES = [
    "duration", "protocol_type", "service", "flag", "src_bytes", "dst_bytes",
    "land", "wrong_fragment", "urgent", "hot", "num_failed_logins", "logged_in",
    "num_compromised", "root_shell", "su_attempted", "num_root",
    "num_file_creations", "num_shells", "num_access_files", "num_outbound_cmds",
    "is_host_login", "is_guest_login", "count", "srv_count", "serror_rate",
    "srv_serror_rate", "rerror_rate", "srv_rerror_rate", "same_srv_rate",
    "diff_srv_rate", "srv_diff_host_rate", "dst_host_count", "dst_host_srv_count",
    "dst_host_same_srv_rate", "dst_host_diff_srv_rate",
    "dst_host_same_src_port_rate", "dst_host_srv_diff_host_rate",
    "dst_host_serror_rate", "dst_host_srv_serror_rate", "dst_host_rerror_rate",
    "dst_host_srv_rerror_rate",
]
COLUMNS = FEATURES + ["label", "difficulty"]
CATEGORICAL = ["protocol_type", "service", "flag"]
NUMERIC = [f for f in FEATURES if f not in CATEGORICAL]

# Grupy cech (do opisu w raporcie).
FEATURE_GROUPS = {
    "basic": FEATURES[0:9],
    "content": FEATURES[9:22],
    "time_traffic_2s": FEATURES[22:31],
    "host_traffic_100conn": FEATURES[31:41],
}

# Mapowanie ataków na kategorie – najczęściej stosowane w literaturze NSL-KDD.
# Uwaga: przypisanie kilku ataków (np. httptunnel, worm) różni się między źródłami.
ATTACK_CATEGORY = {
    # DoS
    **dict.fromkeys(
        ["back", "land", "neptune", "pod", "smurf", "teardrop", "apache2",
         "mailbomb", "processtable", "udpstorm", "worm"], "DoS"),
    # Probe
    **dict.fromkeys(["ipsweep", "nmap", "portsweep", "satan", "mscan", "saint"], "Probe"),
    # R2L
    **dict.fromkeys(
        ["ftp_write", "guess_passwd", "imap", "multihop", "phf", "spy",
         "warezclient", "warezmaster", "named", "sendmail", "snmpgetattack",
         "snmpguess", "xlock", "xsnoop", "httptunnel"], "R2L"),
    # U2R
    **dict.fromkeys(
        ["buffer_overflow", "loadmodule", "perl", "rootkit", "ps", "sqlattack",
         "xterm"], "U2R"),
}


def load(path: Path) -> list[list[str]]:
    with path.open(newline="") as f:
        return [row for row in csv.reader(f) if row]


def category(label: str) -> str:
    return "normal" if label == "normal" else ATTACK_CATEGORY.get(label, "UNKNOWN")


def split_stats(rows: list[list[str]]) -> dict:
    idx = {c: i for i, c in enumerate(COLUMNS)}
    labels = Counter(r[idx["label"]] for r in rows)
    cats = Counter(category(r[idx["label"]]) for r in rows)
    n = len(rows)
    return {
        "rows": n,
        "columns": sorted({len(r) for r in rows}),
        "exact_duplicates": n - len({tuple(r) for r in rows}),
        "duplicates_ignoring_difficulty": n - len({tuple(r[:-1]) for r in rows}),
        "normal": labels["normal"],
        "attack": n - labels["normal"],
        "normal_pct": round(100 * labels["normal"] / n, 2),
        "attack_types": len([lab for lab in labels if lab != "normal"]),
        "categories": dict(cats.most_common()),
        "labels": dict(labels.most_common()),
        "categorical_values": {
            c: sorted({r[idx[c]] for r in rows}) for c in CATEGORICAL
        },
    }


def numeric_ranges(rows: list[list[str]]) -> dict:
    out = {}
    for c in NUMERIC:
        i = COLUMNS.index(c)
        vals = [float(r[i]) for r in rows]
        out[c] = {"min": min(vals), "max": max(vals), "distinct": len(set(vals))}
    return out


def main() -> None:
    root = Path(__file__).resolve().parent.parent
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--data", type=Path, default=root / "data")
    ap.add_argument("--out", type=Path, default=root / "results/processed/dataset_stats.json")
    args = ap.parse_args()

    train = load(args.data / "KDDTrain+.txt")
    test = load(args.data / "KDDTest+.txt")
    tr, te = split_stats(train), split_stats(test)

    train_labels, test_labels = set(tr["labels"]), set(te["labels"])
    ranges = numeric_ranges(train)
    stats = {
        "feature_groups": FEATURE_GROUPS,
        "train": tr,
        "test": te,
        "attacks_only_in_test": sorted(test_labels - train_labels),
        "test_only_attack_rows": sum(
            v for k, v in te["labels"].items() if k not in train_labels
        ),
        "categorical_only_in_test": {
            c: sorted(set(te["categorical_values"][c]) - set(tr["categorical_values"][c]))
            for c in CATEGORICAL
        },
        "unknown_category_labels": sorted(
            lab for lab in train_labels | test_labels if category(lab) == "UNKNOWN"
        ),
        "numeric_ranges_train": ranges,
        "constant_features_train": [c for c, r in ranges.items() if r["distinct"] == 1],
        "binary_features_train": [c for c, r in ranges.items() if r["distinct"] == 2],
    }

    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(stats, indent=2, ensure_ascii=False) + "\n")

    for name, s in (("train", tr), ("test", te)):
        print(f"== {name}: rows={s['rows']} cols={s['columns']} "
              f"dup={s['exact_duplicates']} dup_no_diff={s['duplicates_ignoring_difficulty']}")
        print(f"   normal={s['normal']} ({s['normal_pct']}%) attack={s['attack']} "
              f"types={s['attack_types']}")
        print(f"   categories={s['categories']}")
        print("   categorical distinct="
              + str({c: len(v) for c, v in s["categorical_values"].items()}))
    print(f"attacks only in test ({len(stats['attacks_only_in_test'])}, "
          f"{stats['test_only_attack_rows']} rows): {stats['attacks_only_in_test']}")
    print(f"categorical only in test: {stats['categorical_only_in_test']}")
    print(f"unknown category labels: {stats['unknown_category_labels']}")
    print(f"constant features (train): {stats['constant_features_train']}")
    print(f"binary features (train): {stats['binary_features_train']}")
    print(f"src_bytes max={ranges['src_bytes']['max']:.0f} "
          f"dst_bytes max={ranges['dst_bytes']['max']:.0f} "
          f"duration max={ranges['duration']['max']:.0f}")
    print(f"-> {args.out}")


if __name__ == "__main__":
    main()
