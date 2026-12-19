# FTP server for model snapshots (model-store). Deployed only by digest.
#
# Build from the REPO ROOT (the image also carries the stdlib-only snapshot client,
# model/snapshot_io.py, used for the in-cluster transfer test):
#   docker build -f model-store/Dockerfile -t localhost:5001/model-store:$(git rev-parse --short HEAD) .
# Build context is whitelisted in model-store/Dockerfile.dockerignore.
FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app

COPY model-store/requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt && rm /tmp/requirements.txt

WORKDIR /app
COPY model-store/server.py ./server.py
COPY model/__init__.py model/snapshot_io.py ./model/

RUN useradd --uid 10001 --no-create-home app
USER 10001

EXPOSE 2121 30000-30009
CMD ["python", "server.py"]
