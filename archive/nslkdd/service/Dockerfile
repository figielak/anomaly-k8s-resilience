# Anomaly detection service image = the "snapshot" (deployed only by digest).
#
# Build from the REPO ROOT (the model lives in archive/nslkdd/model/, not in service/):
#   docker build -f service/Dockerfile -t localhost:5001/ad-service:$(git rev-parse --short HEAD) .
# What gets into the build context is whitelisted in service/Dockerfile.dockerignore.

# ---- stage 1: dependencies into a virtualenv ----------------------------------
FROM python:3.14-slim AS deps
RUN python -m venv /opt/venv
COPY service/requirements.txt /tmp/requirements.txt
RUN /opt/venv/bin/pip install --no-cache-dir -r /tmp/requirements.txt

# ---- stage 2: runtime ------------------------------------------------------------
# Only the finished venv is copied over: no pip cache, no build leftovers.
# No PyTorch - the model runs on onnxruntime (training happens outside the cluster).
FROM python:3.14-slim
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH=/opt/venv/bin:$PATH \
    PYTHONPATH=/srv/model \
    MODEL_DIR=/srv/model \
    DATA_DIR=/data
COPY --from=deps /opt/venv /opt/venv

WORKDIR /srv
# The model is IN the image: image digest = exact code + exact model.
COPY archive/nslkdd/model/model.onnx archive/nslkdd/model/preprocess.json archive/nslkdd/model/threshold.json archive/nslkdd/model/preprocess.py ./model/
COPY service/app/ ./app/

# Not root - good practice and required by many Kubernetes security policies.
RUN useradd --uid 10001 --no-create-home app
USER 10001

EXPOSE 8000
# One process, one event loop, on purpose: more workers would hide F4a (a hung
# worker next to a healthy one). Scaling is done with pods, not workers.
# No access log: at 20+ req/s it would flood `kubectl logs` and hide watchdog lines.
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1", "--no-access-log"]
