# Entry points of the project (plug and play). Run from the repo root.
# Targets are added stage by stage; see README.md.

REG     := localhost:5001
GIT_SHA := $(shell git rev-parse --short HEAD)

.PHONY: cluster ftp-image ftp ftp-e2e env-image env-size env-smoke deploy load-b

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
	@$(MAKE) --no-print-directory env-size

# Image size as a node sees it: compressed layers pulled from the registry, and the
# unpacked size per part (largest Python packages first).
env-size:
	@D=$$(grep -o 'sha256:[0-9a-f]* # set by make env-image' deploy/base/kustomization.yaml | cut -d' ' -f1); \
	  curl -s -H "Accept: application/vnd.oci.image.index.v1+json,application/vnd.oci.image.manifest.v1+json" \
	    http://$(REG)/v2/ad-env/manifests/$$D | python3 -c "import json,sys,urllib.request as u; \
	m=json.load(sys.stdin); \
	m=m if 'layers' in m else json.load(u.urlopen(u.Request('http://$(REG)/v2/ad-env/manifests/'+[x['digest'] for x in m['manifests'] if x.get('platform',{}).get('architecture')=='amd64'][0], headers={'Accept':'application/vnd.oci.image.manifest.v1+json'}))); \
	print('pulled by a node (compressed layers): %.0f MB' % (sum(l['size'] for l in m['layers'])/1e6))"
	@docker run --rm --entrypoint sh $(ENV_IMG) -c 'echo "unpacked (MB):"; du -sm / --exclude=/proc --exclude=/sys 2>/dev/null | sed "s|/$$| whole image|"; \
	  du -sm /usr/local /opt/venv /app; cd /opt/venv/lib/python3.12/site-packages && du -sm * | sort -rn | head -6'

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

# ---------------------------------------------------------------- service in the cluster
deploy:             ## A (trains + publishes) and an empty B, Service "ad" on localhost:8080
	@grep -q 'sha256:0\{64\}' deploy/base/kustomization.yaml && { echo "run make env-image first"; exit 1; } || true
	kubectl apply -k deploy/base
	kubectl rollout status deploy/ad-b --timeout=120s
	kubectl rollout status deploy/ad-a --timeout=120s
	kubectl wait --for=condition=Ready pod -l role=a --timeout=300s

# Ask B to fetch, verify and load the snapshot (what the failover-controller will do).
# Called from inside B's pod, so no port-forward. URI=... selects another snapshot.
load-b:
	kubectl exec deploy/ad-b -- python -c "import json, urllib.request as u; \
	r = u.urlopen(u.Request('http://localhost:8000/admin/load-model', \
	data=json.dumps({'uri': '$(URI)' or None}).encode(), headers={'Content-Type': 'application/json'}), timeout=120); \
	print(json.dumps(json.load(r), indent=1))"
