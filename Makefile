# Entry points of the project (plug and play). Run from the repo root.
# Targets are added stage by stage; see README.md.

REG     := localhost:5001
GIT_SHA := $(shell git rev-parse --short HEAD)

.PHONY: cluster ftp-image ftp ftp-e2e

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
