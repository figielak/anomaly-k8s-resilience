# failover-controller: the watchdog that moves the model to container B (strategy warm).
# A separate, small image: the controller needs the Kubernetes client, not PyTorch, and
# the model environment (ad-env) must not change because of it.
#
# Build from the REPO ROOT:
#   docker build -f controller/Dockerfile -t localhost:5001/failover-controller:$(git rev-parse --short HEAD) .
# Build context is whitelisted in controller/Dockerfile.dockerignore. Deployed only by digest.
FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

COPY controller/requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt && rm /tmp/requirements.txt

WORKDIR /app
COPY controller/failover.py ./failover.py

RUN useradd --uid 10001 --no-create-home app
USER 10001

EXPOSE 8080
CMD ["python", "failover.py"]
