#!/usr/bin/env bash
# In-cluster snapshot transfer test (M3):
#   pod A (worker 1, publisher account) publishes a local snapshot to model-store,
#   pod B (worker 2, reader account) fetches LATEST, checks SHA256SUMS and the bytes
#   match the local copy; plus: a version cannot be published twice, the reader
#   cannot write. Both client pods use the model-store image (it carries the
#   stdlib-only client model/snapshot_io.py) and are removed at the end.
#
# Usage: ./experiments/e2e_ftp.sh [model/snapshots/ae-v1]
set -euo pipefail

SNAP="${1:-model/snapshots/ae-v1}"
VERSION="$(basename "$SNAP")"
URI="ftp://model-store:21/snapshots"
IMAGE="$(kubectl get deploy model-store -o jsonpath='{.spec.template.spec.containers[0].image}')"
# kustomize adds a content hash to the Secret name: take the name the Deployment uses
SECRET="$(kubectl get deploy model-store -o jsonpath='{.spec.template.spec.containers[0].env[?(@.name=="FTP_READER_USER")].valueFrom.secretKeyRef.name}')"
secret() { kubectl get secret "$SECRET" -o jsonpath="{.data.$1}" | base64 -d; }
PUB_USER="$(secret publisher-user)"; PUB_PASS="$(secret publisher-password)"
READ_USER="$(secret reader-user)"; READ_PASS="$(secret reader-password)"

cleanup() { kubectl delete pod ftp-client-a ftp-client-b --ignore-not-found --wait=false >/dev/null; }
trap cleanup EXIT

client() {  # name node user password
  kubectl run "$1" --image="$IMAGE" --restart=Never \
    --env="FTP_USER=$3" --env="FTP_PASSWORD=$4" \
    --overrides="{\"spec\":{\"nodeName\":\"$2\"}}" --command -- sleep 600 >/dev/null
}

echo "== model-store: $IMAGE"
kubectl rollout status deploy/model-store --timeout=60s
cleanup; kubectl wait --for=delete pod/ftp-client-a pod/ftp-client-b --timeout=60s 2>/dev/null || true
client ftp-client-a ad-worker "$PUB_USER" "$PUB_PASS"
client ftp-client-b ad-worker2 "$READ_USER" "$READ_PASS"
kubectl wait --for=condition=Ready pod/ftp-client-a pod/ftp-client-b --timeout=90s
kubectl get pods -o wide | grep -E '^(NAME|ftp-client|model-store)'

echo "== 1. A publishes $VERSION (publisher)"
kubectl exec ftp-client-a -- mkdir -p /tmp/local
kubectl cp "$SNAP" "ftp-client-a:/tmp/local/$VERSION" >/dev/null
set +e
kubectl exec ftp-client-a -- python -m model.snapshot_io publish "/tmp/local/$VERSION" "$URI"
rc=$?
set -e
if [[ $rc -eq 3 ]]; then echo "   (already published earlier - fine)"; elif [[ $rc -ne 0 ]]; then exit $rc; fi

echo "== 2. A publishes $VERSION again -> must be refused (exists, exit 3)"
set +e
kubectl exec ftp-client-a -- python -m model.snapshot_io publish "/tmp/local/$VERSION" "$URI"
rc=$?
set -e
[[ $rc -eq 3 ]] || { echo "FAIL: expected exit 3, got $rc"; exit 1; }

echo "== 3. B fetches LATEST (reader)"
kubectl exec ftp-client-b -- python -m model.snapshot_io fetch "$URI/LATEST" /tmp/snapshots

echo "== 4. B's SHA256SUMS == local SHA256SUMS, B verifies its own files"
kubectl exec ftp-client-b -- cat "/tmp/snapshots/$VERSION/SHA256SUMS" | diff - "$SNAP/SHA256SUMS"
kubectl exec ftp-client-b -- sh -c "cd /tmp/snapshots/$VERSION && sha256sum -c SHA256SUMS"

echo "== 5. B tries to publish a NEW version -> must be refused (denied, exit 4)"
# A new name is needed: for an existing version publish stops earlier with "exists",
# which only needs read access and would not test the reader's write permission.
kubectl exec ftp-client-b -- python -c "
import json, shutil
from pathlib import Path
from model.snapshot_io import write_sums
d = Path('/tmp/copy/ae-denied')
shutil.rmtree(d, ignore_errors=True)
shutil.copytree('/tmp/snapshots/$VERSION', d)
m = json.loads((d / 'meta.json').read_text())
m['version'] = 'ae-denied'
(d / 'meta.json').write_text(json.dumps(m))
write_sums(d)
"
set +e
kubectl exec ftp-client-b -- python -m model.snapshot_io publish /tmp/copy/ae-denied "$URI" --no-latest
rc=$?
set -e
[[ $rc -eq 4 ]] || { echo "FAIL: expected exit 4, got $rc"; exit 1; }

echo "== 6. versions on the server (ae-denied must not be there)"
LIST="$(kubectl exec ftp-client-b -- python -m model.snapshot_io list "$URI")"
echo "$LIST"
if grep -q ae-denied <<<"$LIST"; then echo "FAIL: reader managed to write"; exit 1; fi

echo "== OK: snapshot $VERSION moved from $(kubectl get pod ftp-client-a -o jsonpath='{.spec.nodeName}') to $(kubectl get pod ftp-client-b -o jsonpath='{.spec.nodeName}') via model-store, sums match"
