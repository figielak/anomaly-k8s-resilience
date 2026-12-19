# archive/

Previous version of the project (NSL-KDD dataset, ONNX model baked into the service image,
"snapshot" = container image by digest). Kept for reference and as the baseline of the
first F1 measurements (`results/raw/F1_*`): restoring a stateless container.

- `nslkdd/model/` – training on NSL-KDD and ONNX export
- `nslkdd/service/` – FastAPI service with onnxruntime, watchdog, `/debug/*`

The image `localhost:5001/ad-service@sha256:132eaed…` was built from this code (commit `9597498`).
Paths inside these files refer to the old layout; they are not meant to be run from here.
