# Entry points of the project (plug and play). Run from the repo root.
# Targets are added stage by stage; see README.md.

REG     := localhost:5001
GIT_SHA := $(shell git rev-parse --short HEAD)

.PHONY: cluster ftp-image ftp ftp-e2e env-image env-smoke

cluster:            ## kind cluster "ad" + local registry + metrics-server
	./cluster/create.sh

# Build and push the model-store image, then pin its digest in deploy/model-store.
# Refuses to build from uncommitted code: the tag must describe what is in the image.
ftp-image:
	@git diff --quiet HEAD -- model-store model/__init__.py model/snapshot_io.py \
	  || { echo "commit model-store/ and model/snapshot_io.py first"; exit 1; }
	docker build -f model-store/Dockerfile -t $(REG)/model-store:$(GIT_SHA) .
	docker push $(REG)/model-store:$(GIT_SHA)
	@D=$$(docker inspect --format='{{index .RepoDigests 0}}' $(REG)/model-store:$(GIT_SHA) | cut -d@ -f2); \
	  sed -i "s|digest: sha256:[0-9a-f]* *# set by make ftp-image.*|digest: $$D # set by make ftp-image ($(GIT_SHA))|" \
	    deploy/model-store/kustomization.yaml; \
	  echo "model-store @ $$D (pinned in deploy/model-store/kustomization.yaml)"

ftp:                ## deploy model-store (FTP server for model snapshots)
	kubectl apply -k deploy/model-store
	kubectl rollout status deploy/model-store --timeout=120s

ftp-e2e:            ## publish a snapshot from one pod, fetch it in another (SNAP=...)
	./experiments/e2e_ftp.sh $(or $(SNAP),model/snapshots/ae-v1)

# ---------------------------------------------------------------- environment image
ENV_SRC := service/app service/Dockerfile service/Dockerfile.dockerignore service/requirements.txt \
           model/__init__.py model/ae.py model/preprocess.py model/snapshot.py model/snapshot_io.py model/train.py
ENV_IMG := $(REG)/ad-env:$(GIT_SHA)

# Build and push the environment image (no weights), check that, report its size and pin
# its digest in deploy/base. Refuses uncommitted code: the tag must describe the image.
env-image:
	@git diff --quiet HEAD -- $(ENV_SRC) && test -z "$$(git ls-files --others --exclude-standard $(ENV_SRC))" \
	  || { echo "commit service/ and model/ first"; exit 1; }
	docker build -f service/Dockerfile -t $(ENV_IMG) .
	@W=$$(docker run --rm --entrypoint sh $(ENV_IMG) -c \
	    'find /app /tmp \( -name "*.pt" -o -name "*.pth" -o -name "*.onnx" -o -name "*.safetensors" \) 2>/dev/null'); \
	  if [ -n "$$W" ]; then echo "weights found in the image: $$W"; exit 1; fi; \
	  echo "no model weights in the image: OK"
	docker push $(ENV_IMG)
	@D=$$(docker inspect --format='{{index .RepoDigests 0}}' $(ENV_IMG) | cut -d@ -f2); \
	  sed -i "s|digest: sha256:[0-9a-f]* *# set by make env-image.*|digest: $$D # set by make env-image ($(GIT_SHA))|" \
	    deploy/base/kustomization.yaml; \
	  echo "ad-env @ $$D (pinned in deploy/base/kustomization.yaml)"
	@echo "image size: $$(docker image inspect --format='{{.Size}}' $(ENV_IMG) | numfmt --to=iec --suffix=B)"
	@docker run --rm --entrypoint sh $(ENV_IMG) -c 'du -sh /opt/venv /opt/venv/lib/python3.12/site-packages/torch /app'

# Start the image locally as an empty container B and time `docker run` -> /healthz 200
# (interpreter + torch import + FastAPI, no model). Uses host port 18000.
env-smoke:
	@docker container rm --force ad-env-smoke >/dev/null 2>&1 || true
	@t0=$$(date +%s.%N); \
	  docker run -d --name ad-env-smoke -p 18000:8000 -e ROLE=b -e LOAD_ON_START=0 $(ENV_IMG) >/dev/null; \
	  until curl -sf localhost:18000/healthz >/dev/null; do sleep 0.05; done; \
	  t1=$$(date +%s.%N); echo "docker run -> /healthz 200: $$(echo "$$t1 - $$t0" | bc) s"; \
	  echo "healthz: $$(curl -s localhost:18000/healthz)"; \
	  echo "readyz:  $$(curl -s -o /dev/null -w '%{http_code}' localhost:18000/readyz) $$(curl -s localhost:18000/readyz)"; \
	  docker stats --no-stream --format 'memory of an empty B: {{.MemUsage}}' ad-env-smoke; \
	  docker logs ad-env-smoke 2>&1 | grep '"event"'; \
	  docker container rm --force ad-env-smoke >/dev/null
