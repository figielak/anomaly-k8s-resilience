# data/ – CIC-IoT2023 (fragment)

Data files are **not committed**. Download and prepare them with (Python 3.12 venv):

```bash
uv pip install -r data/requirements.txt
./data/download.sh        # files from manifest.txt → ciciot2023/raw/, SHA-256 verified
python data/prepare.py    # → ciciot2023/train.csv, ciciot2023/test.csv, stats.json
```

Source: CIC-IoT2023 (Neto et al., 2023), official page <https://www.unb.ca/cic/datasets/iotdataset-2023.html>
(download behind a form). Fetched from the Hugging Face mirror `bencorn/CIC-IoT-2023`, folder
`CSV/MERGED_CSV`, pinned to the revision given in `manifest.txt`. The SHA-256 sums in the manifest are
the Git LFS object ids, so a successful check proves the files are identical to the mirror.

## Fragment

`Merged01.csv`–`Merged03.csv` out of 63 merged files (≈ 4.7% of the dataset), 425 MiB.
Each merged file is a shuffled mix of all classes, so the fragment keeps the class proportions.

| | Rows |
|---|---|
| read | 2 158 185 |
| dropped (NaN/Inf in `Rate`, `Std`, `Variance`) | 44 |
| kept | 2 158 141 |
| exact duplicates (kept, almost all flood attacks) | 735 813 |
| train (80%) / test (20%), stratified by `Label`, seed 42 | 1 726 512 / 431 629 |
| `BENIGN` in train / test | 40 539 / 10 135 (2.35%) |

Only 17 of the 10 135 benign test rows also occur in the benign training rows.

## Format

CSV with header, 39 numeric features + `Label` (34 values: `BENIGN` and 33 attacks, upper case).
The merged files have **39 features, not the 46** listed on the official page (no `flow_duration`,
`Duration`, `Srate`, `Drate`, `urg_count`, `Magnitue`, `Radius`, `Covariance`, `Weight`; new
`Time_To_Live`, `IGMP`).

Known properties (details in `stats.json`):

- `Telnet` and `SMTP` are constant (0) in benign training rows → scaling must not divide by zero.
- `AVG` and `Tot size` are identical in every row.
- `Number` (packets in the aggregation window) is 10 in 99.9% of benign rows and 100 in most attack rows.

## Files

| File | Committed | Content |
|---|---|---|
| `manifest.txt` | yes | mirror revision, file list, sizes, SHA-256 |
| `download.sh` | yes | download + verification |
| `prepare.py` | yes | merge, checks, split, statistics |
| `stats.json` | yes | counts per class and split, feature statistics, ranges, output sums |
| `ciciot2023/` | no | raw files and the split |
| `download_nslkdd.sh` | yes | old NSL-KDD dataset (previous project version) |

In the cluster this directory is mounted into the containers as `/data` (kind `extraMounts` → `hostPath`).
