# data/ – NSL-KDD

Data files are **not committed**. Download them with:

```bash
./data/download.sh
```

Source: NSL-KDD (Tavallaee et al., 2009), official page <https://www.unb.ca/cic/datasets/nsl.html>
(download behind a form), fetched from the GitHub mirror `defcom17/NSL_KDD`.

## Verified files

| File | Rows | SHA-256 |
|---|---|---|
| `KDDTrain+.txt` | 125 973 | `1b86d2f957b33082081bba410fe129b475efebcc13c9014c3f447c8271aadf95` |
| `KDDTest+.txt`  | 22 544  | `fa46b0935342616aa83b7c2578db355b6a7aaabbc492248172c7a1e8b7ab8f84` |

## Format

CSV without header, 43 columns:

- columns 1–41: features (38 numeric + 3 categorical),
- column 42: label (`normal` or an attack name),
- column 43: difficulty level (number of classifiers that got the record right; **not a feature**, dropped).

Categorical columns (one-hot encoded in the model):

| Column | Name | Distinct values (train) |
|---|---|---|
| 2 | `protocol_type` | 3 (`tcp`, `udp`, `icmp`) |
| 3 | `service` | 70 |
| 4 | `flag` | 11 |

## Label distribution

| File | normal | attack | attack types |
|---|---|---|---|
| Train | 67 343 (53.5%) | 58 630 | 22 |
| Test  | 9 711 (43.1%)  | 12 833 | 37 |

17 attack types appear **only in the test set** (e.g. `apache2`, `mailbomb`, `mscan`,
`processtable`, `saint`, `snmpguess`). This suits an autoencoder: it is trained only on
`normal` traffic, so it does not need to have seen an attack to flag it.

## Use in the project

- `model/train.py` – trains on `normal` rows of `KDDTrain+.txt`, evaluates on `KDDTest+.txt`.
- `experiments/simulator.py` – replays `KDDTest+.txt` records to `/predict`.
- In the cluster, this directory is mounted into the AE container as `/data`
  (kind `extraMounts` → `hostPath`) and read by `POST /batch`.
