# model/ – autoencoder and model snapshot

The autoencoder (AE) is only the test payload of the project: fixed hyperparameters, fixed seed, no tuning.
What matters is the **snapshot**: the trained state that is moved from container A to container B
without retraining.

```bash
uv pip install -r model/requirements.txt --index-strategy unsafe-best-match   # Python 3.12 venv
pytest model/tests -q        # 24 tests on synthetic data and a local FTP server, no dataset needed
python -m model.train        # needs data/ciciot2023/{train,test}.csv (data/prepare.py)
```

| File | Role |
|---|---|
| `ae.py` | network 39 → 64 → 16 → 64 → 39 (ReLU, 7 223 parameters), anomaly score = MSE of reconstruction |
| `preprocess.py` | raw features → model input (numpy only; shared with the service) |
| `snapshot.py` | write / verify / load a snapshot |
| `snapshot_io.py` | FTP transfer: atomic publish, fetch with SHA-256 check and retries, version list (stdlib only) |
| `train.py` | training on BENIGN traffic, threshold, evaluation, snapshot `model/snapshots/<version>/` |
| `tests/` | round trip, every rejection reason, publish/fetch against a real FTP server |

## Training

- Data: BENIGN rows of `train.csv` (80% split from `data/prepare.py`); `train.py` refuses to run if
  `train.csv`/`test.csv` differ from the sums in `data/stats.json`.
- BENIGN train → 80% fit (scaling + training, 32 431 rows), 20% validation (threshold, 8 108 rows), seed 42.
- Preprocessing: `log1p` for the 16 features whose maximum on fit data is > 1, then min–max scaling fitted
  on the fit part. Constant features (`Telnet`, `SMTP`) get range 1 (no division by zero). No clipping.
- Adam, lr 1e-3, MSE, 20 epochs, batch 256, `torch.set_num_threads(2)`, deterministic algorithms.
- Threshold: 99th percentile of the score on the validation part (p95 and p99.9 also stored).

## Snapshot `ae-v1/`

| File | Bytes | Content |
|---|---|---|
| `model.pt` | 31 985 | `state_dict`, loaded with `torch.load(..., weights_only=True)` |
| `preprocess.json` | 1 769 | feature order, `log1p` list, min and range per feature |
| `threshold.json` | 311 | threshold and percentiles |
| `canary.json` | 106 712 | 256 records (134 normal, 122 anomalies) + expected scores and decisions |
| `meta.json` | 5 262 | version, data revision and sums, split, architecture, training, metrics, environment |
| `SHA256SUMS` | 392 | sums of the five files |
| **total** | **146 431** | |

The snapshot is written to `.tmp-<version>/` and renamed at the end; an existing version is never overwritten.

`snapshot.load()` checks, in order, and raises `SnapshotError(reason)`:

| Step | Reason | Catches |
|---|---|---|
| files match `SHA256SUMS` | `sha` | damaged or missing file |
| torch major.minor, architecture, feature count and order | `version` | snapshot from an incompatible environment |
| weights load into the network | `weights` | wrong tensors |
| canary records give the stored results (rtol 1e-5, atol 1e-6, same decisions) | `canary` | consistent but wrong snapshot, e.g. scaling from another training |
| JSON readable, metadata complete | `format` | |

Canary records closer than 1% to the threshold are not chosen, so a tiny numeric difference cannot flip
a decision. The same canary is later the service's periodic self-test.

## Results (`ae-v1`, test split, 431 629 rows)

| Metric | p99 (used) | p95 |
|---|---|---|
| ROC-AUC | 0.9944 | |
| precision | 0.9997 | 0.9988 |
| recall | 0.9772 | 0.9812 |
| F1 | 0.9883 | 0.9899 |
| false positive rate | 0.0111 | 0.0496 |

Recall is 1.00 for every flood (DDoS, DoS, Mirai) and low for attacks that look like normal traffic:
`MITM-ARPSPOOFING` 0.02, `DNS_SPOOFING` 0.04, web attacks 0.06–0.13, recon 0.06–0.55.
Attacks with `Number` = 100 (409 735 rows) are detected in 100%, the others (11 759 rows) in 18%:
the high F1 comes mostly from the window size that differs between benign and attack captures
(see `data/README.md`), not from traffic behaviour.

Timing (AMD Ryzen 7 7735U, 2 threads): data loading 4.6 s, training 1.6 s, whole script 7.9 s;
loading the snapshot back 3.6 ms (SHA 0.3, version 0.9, weights 1.6, canary 0.8). The reloaded snapshot
gives bit-identical scores on the whole test split.
