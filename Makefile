# Entry points of the project (plug and play). Run from the repo root.
# Targets are added stage by stage; see README.md.

REG     := localhost:5001
GIT_SHA := $(shell git rev-parse --short HEAD)

.PHONY: cluster ftp-image ftp ftp-e2e env-image env-size env-smoke controller-image \
        train deploy-cold deploy-warm deploy-hot undeploy status load-b \
        experiment stages plots verify report report-clean slides \
        _check-images _check-controller-image _check-snapshot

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
# The image the cluster runs: digest pinned in deploy/base by env-image. Used by env-size and
# env-smoke, so they keep working after later commits (ENV_IMG names only an image built at HEAD).
ENV_DIGEST = $(shell grep 'set by make env-image' deploy/base/kustomization.yaml | grep -o 'sha256:[0-9a-f]*')
ENV_PINNED = $(REG)/ad-env@$(ENV_DIGEST)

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
	@D=$(ENV_DIGEST); \
	  curl -s -H "Accept: application/vnd.oci.image.index.v1+json,application/vnd.oci.image.manifest.v1+json" \
	    http://$(REG)/v2/ad-env/manifests/$$D | python3 -c "import json,sys,urllib.request as u; \
	m=json.load(sys.stdin); \
	m=m if 'layers' in m else json.load(u.urlopen(u.Request('http://$(REG)/v2/ad-env/manifests/'+[x['digest'] for x in m['manifests'] if x.get('platform',{}).get('architecture')=='amd64'][0], headers={'Accept':'application/vnd.oci.image.manifest.v1+json'}))); \
	print('pulled by a node (compressed layers): %.0f MB' % (sum(l['size'] for l in m['layers'])/1e6))"
	@docker run --rm --entrypoint sh $(ENV_PINNED) -c 'echo "unpacked (MB):"; du -sm / --exclude=/proc --exclude=/sys 2>/dev/null | sed "s|/$$| whole image|"; \
	  du -sm /usr/local /opt/venv /app; cd /opt/venv/lib/python3.12/site-packages && du -sm * | sort -rn | head -6'

# Start the image locally as an empty container B and time `docker run` -> /healthz 200
# (interpreter + torch import + FastAPI, no model). Uses host port 18000.
env-smoke:
	@docker container rm --force ad-env-smoke >/dev/null 2>&1 || true
	@t0=$$(date +%s.%N); \
	  docker run -d --name ad-env-smoke -p 18000:8000 -e ROLE=b -e LOAD_ON_START=0 $(ENV_PINNED) >/dev/null; \
	  until curl -sf localhost:18000/healthz >/dev/null; do sleep 0.05; done; \
	  t1=$$(date +%s.%N); echo "docker run -> /healthz 200: $$(echo "$$t1 - $$t0" | bc) s"; \
	  echo "healthz: $$(curl -s localhost:18000/healthz)"; \
	  echo "readyz:  $$(curl -s -o /dev/null -w '%{http_code}' localhost:18000/readyz) $$(curl -s localhost:18000/readyz)"; \
	  docker stats --no-stream --format 'memory of an empty B: {{.MemUsage}}' ad-env-smoke; \
	  docker logs ad-env-smoke 2>&1 | grep '"event"'; \
	  docker container rm --force ad-env-smoke >/dev/null

# ---------------------------------------------------------------- failover-controller image
# Same pattern as ftp-image: committed code only, pinned by digest in controller/.
controller-image:
	@git diff --quiet HEAD -- controller && test -z "$$(git ls-files --others --exclude-standard controller)" \
	  || { echo "commit controller/ first"; exit 1; }
	docker build -f controller/Dockerfile -t $(REG)/failover-controller:$(GIT_SHA) .
	docker push $(REG)/failover-controller:$(GIT_SHA)
	@D=$$(docker inspect --format='{{index .RepoDigests 0}}' $(REG)/failover-controller:$(GIT_SHA) | cut -d@ -f2); \
	  sed -i "s|digest: sha256:[0-9a-f]* *# set by make controller-image.*|digest: $$D # set by make controller-image ($(GIT_SHA))|" \
	    controller/kustomization.yaml; \
	  echo "failover-controller @ $$D (pinned in controller/kustomization.yaml)"

# ---------------------------------------------------------------- strategies in the cluster
# deploy-<s>: remove whatever strategy runs now and wait until its pods are gone (every
# deployment starts from the same state, no anti-affinity clash with old pods), apply
# deploy/overlays/<s>, wait until it serves. Service "ad" -> http://localhost:8080.
WAIT_A := kubectl wait --for=condition=Ready pod -l app=ad,role=a --timeout=300s

undeploy:           ## remove the running strategy (A, B, controller); model-store stays
	kubectl delete deploy -l 'app in (ad,failover-controller)' --ignore-not-found --wait
	kubectl delete serviceaccount,role,rolebinding,clusterrole,clusterrolebinding \
	  -l ad-strategy --ignore-not-found --wait
	@kubectl wait --for=delete pod -l 'app in (ad,failover-controller)' --timeout=120s 2>/dev/null || true

_check-images:
	@grep -q 'sha256:0\{64\}' deploy/base/kustomization.yaml && { echo "run make env-image first"; exit 1; } || true

_check-controller-image:
	@grep -q 'sha256:0\{64\}' controller/kustomization.yaml && { echo "run make controller-image first"; exit 1; } || true

_check-snapshot:    # cold/warm/hot load a snapshot: there must be one
	@kubectl exec deploy/model-store -- test -s /srv/ftp/snapshots/LATEST \
	  || { echo "no snapshot on the FTP model-store: run make train first"; exit 1; }

deploy-cold: _check-images _check-snapshot undeploy  ## S1: one copy, A loads the snapshot at start
	kubectl apply -k deploy/overlays/cold
	$(WAIT_A)

deploy-warm: _check-images _check-controller-image _check-snapshot undeploy  ## S2: A serves, B empty, controller loads B when A fails
	kubectl apply -k deploy/overlays/warm
	kubectl rollout status deploy/failover-controller --timeout=120s
	$(WAIT_A)
	@# B never becomes Ready by itself here: wait only until its process answers (started).
	kubectl wait --for=jsonpath='{.status.containerStatuses[0].started}'=true pod -l app=ad,role=b --timeout=120s

deploy-hot: _check-images _check-snapshot undeploy  ## S3: A and B both load the snapshot and both serve
	kubectl apply -k deploy/overlays/hot
	$(WAIT_A)
	kubectl wait --for=condition=Ready pod -l app=ad,role=b --timeout=300s

# Train in container A in the cluster (80/20, BENIGN only) and publish a new snapshot
# version (ae-vN + LATEST). Leaves the trained A serving (one copy, no B).
train: _check-images undeploy  ## A trains in the cluster and publishes a snapshot on FTP
	kubectl apply -k deploy/overlays/train
	$(WAIT_A)
	@for i in $$(seq 30); do kubectl logs -l app=ad,role=a --tail=-1 | grep '"publish_done"' && break; sleep 1; done
	@echo "LATEST on model-store: $$(kubectl exec deploy/model-store -- cat /srv/ftp/snapshots/LATEST)"

status:             ## pods and nodes, who is in the Service, last controller events
	@kubectl get pods -l 'app in (ad,failover-controller)' -o wide
	@echo; kubectl get endpointslices -l kubernetes.io/service-name=ad \
	  -o jsonpath='{range .items[*].endpoints[*]}{.targetRef.name}  ready={.conditions.ready}{"\n"}{end}'
	@kubectl get deploy failover-controller >/dev/null 2>&1 \
	  && { echo; kubectl logs deploy/failover-controller --tail=20 | grep '^{'; } || true

# Ask B to fetch, verify and load the snapshot by hand (what the failover-controller does).
# Called from inside B's pod, so no port-forward. URI=... selects another snapshot.
load-b:
	kubectl exec deploy/ad-b -- python -c "import json, urllib.request as u; \
	r = u.urlopen(u.Request('http://localhost:8000/admin/load-model', \
	data=json.dumps({'uri': '$(URI)' or None}).encode(), headers={'Content-Type': 'application/json'}), timeout=120); \
	print(json.dumps(json.load(r), indent=1))"

# ---------------------------------------------------------------- experiments
# One series: N repetitions, each with a full reset (make deploy-<strategy>), prober + watcher,
# the fault, logs -> results/raw/<FAULT>_<STRATEGY>_rNN.{csv,jsonl,log,meta.json}.
STRATEGY ?= warm
FAULT    ?= F1
N        ?= 10
experiment:         ## make experiment STRATEGY=warm FAULT=F1 N=10
	python3 experiments/run_experiment.py --strategy $(STRATEGY) --fault $(FAULT) --n $(N)

stages:             ## downtime + stages per run and medians per strategy (FAULT=F1)
	python3 analysis/stages.py --fault $(FAULT)

# Figures for the report (results/plots/*.pdf) from results/processed (make stages) and results/raw.
plots:              ## make stages for F1, F3, F-SHA, F5, then results/plots/*.pdf
	for f in F1 F3 F-SHA F5; do python3 analysis/stages.py --fault $$f > /dev/null; done
	.venv/bin/python analysis/make_plots.py

# A trains in the cluster and serves; B gets the model only from FTP; the whole test set
# goes through both -> results/raw/EQ_rNN.json. Expected: 0 different decisions.
verify: _check-images undeploy
	kubectl apply -k deploy/overlays/equivalence
	$(WAIT_A)
	kubectl wait --for=jsonpath='{.status.containerStatuses[0].started}'=true pod -l app=ad,role=b --timeout=120s
	@# A is Ready a few ms BEFORE it publishes: B must not fetch the previous LATEST.
	@for i in $$(seq 30); do kubectl logs -l app=ad,role=a --tail=-1 | grep -q '"publish_done"' && break; sleep 1; done
	@$(MAKE) --no-print-directory load-b
	kubectl wait --for=condition=Ready pod -l app=ad,role=b --timeout=60s
	python3 experiments/verify_equivalence.py

# Report (WEiI LaTeX template, report/weiiszablon.sty unchanged) -> report/main.pdf.
# Places still to write are marked in red: grep -n dopisac report/chapters/*.tex
report:             ## build report/main.pdf (pdflatex + bibtex via latexmk)
	cd report && latexmk -pdf -interaction=nonstopmode -halt-on-error main.tex

report-clean:       ## remove LaTeX auxiliary files (keeps main.pdf)
	cd report && latexmk -c main.tex
