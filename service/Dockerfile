# Environment image "ad-env": Python 3.12 + CPU PyTorch + service code, WITHOUT model weights.
# One image for container A (training), container B (empty, waits for a snapshot) and every
# recovery strategy; the role is chosen by environment variables (service/app/config.py).
# The model always comes from the FTP model-store (or is trained in A) - never from here.
#
# Build from the REPO ROOT (the image needs model/ next to service/app/):
#   docker build -f service/Dockerfile -t localhost:5001/ad-env:$(git rev-parse --short HEAD) .
# The build context is whitelisted in service/Dockerfile.dockerignore (no snapshots, no data).
# Deployed only by digest (make env-image pins it in deploy/base/kustomization.yaml).

# ---- stage 1: dependencies into a virtualenv ------------------------------------------
FROM python:3.12-slim AS deps
RUN python -m venv /opt/venv
COPY service/requirements.txt /tmp/requirements.txt
# requirements.txt points pip at the CPU wheel index (the default torch wheel brings CUDA).
RUN /opt/venv/bin/pip install --no-cache-dir -r /tmp/requirements.txt

# ---- stage 2: runtime ------------------------------------------------------------------
# Only the finished venv is copied: no pip cache, no build leftovers.
FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH=/opt/venv/bin:$PATH \
    PYTHONPATH=/app \
    DATA_DIR=/data \
    SNAPSHOT_DIR=/tmp/snapshots
COPY --from=deps /opt/venv /opt/venv

WORKDIR /app
# Code only. model/ = architecture, preprocessing, snapshot format and FTP transfer, training.
COPY model/__init__.py model/ae.py model/preprocess.py model/snapshot.py \
     model/snapshot_io.py model/train.py ./model/
COPY service/app/ ./app/

# Not root: good practice and required by many Kubernetes security policies.
# Snapshots are downloaded to /tmp/snapshots (writable for any user; emptyDir in the pod).
RUN useradd --uid 10001 --no-create-home app
USER 10001

EXPOSE 8000
# One process, one event loop, on purpose: a second worker would hide F4 (a hung worker
# next to a healthy one). Scaling is done with pods, not workers.
# No access log: the prober sends 10 req/s and would bury the JSON event lines.
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1", "--no-access-log"]
