# model/ – autoencoder (test payload)

The model is the workload of the service, not the subject of the study, so it is
deliberately simple and **not tuned**. It is trained outside the cluster (PyTorch, CPU)
and shipped to the service as ONNX (the service image has onnxruntime, no PyTorch).

**Data.** NSL-KDD: trained only on `normal` records of `KDDTrain+.txt` (80% train,
20% validation, seed 42); evaluated on `KDDTest+.txt`. Each record → 122 inputs:
38 numeric features (`log1p` for the 16 with range > 1, then min-max to [0,1] fitted on
normal training data, no clipping) + one-hot of `protocol_type` (3), `service` (70), `flag` (11).

**Model.** 122 → 64 → 16 → 64 → 122, ReLU, MSE loss, Adam (lr 1e-3), 20 epochs, batch 256.
Anomaly score = mean squared reconstruction error. Threshold = **95th percentile** of the
score on the normal validation split (`threshold.json`, value 0.00294).

**Results on KDDTest+** (`results/processed/model_eval.json`,
plot `results/plots/model_score_hist.pdf`):

| Threshold | Precision | Recall | F1 | False positive rate |
|---|---|---|---|---|
| p95 (used) | 0.925 | 0.863 | 0.893 | 0.093 |
| p99 | 0.975 | 0.655 | 0.783 | 0.022 |

ROC-AUC 0.966. Recall at p95: DoS 0.92, Probe 0.99, R2L 0.62, U2R 0.85; attack types
absent from training (3 750 records) 0.79. The false positive rate on the test set is
higher than the 5% implied by p95 because normal traffic in KDDTest+ differs from
KDDTrain+ (distribution shift).

## Files

| File | Produced by | Used by |
|---|---|---|
| `preprocess.py` | – | training and the service (record → input vector) |
| `preprocess.json` | `train.py` | scaling parameters, category lists, feature order |
| `threshold.json` | `train.py` | anomaly threshold (p95; p99 kept for reference) |
| `ae.pt` | `train.py` | PyTorch weights, input to `export_onnx.py` |
| `model.onnx` | `export_onnx.py` | the service: input `x` [batch, 122] → output `score` [batch] |

## Reproduce

```bash
python3 -m venv model/.venv && source model/.venv/bin/activate
pip install -r model/requirements.txt
./data/download_nslkdd.sh
python model/train.py          # ~5 s training on CPU
python model/export_onnx.py    # checks ONNX Runtime == PyTorch on all test records
```

`export_onnx.py` fails if ONNX and PyTorch scores differ by more than 1e-4 or give a different
decision for any record. Measured: max difference 3e-8, ONNX session load 7.7 ms, 22 544 records
scored in 16 ms.
