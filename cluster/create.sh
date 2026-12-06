#!/usr/bin/env bash
# Tworzy klaster kind (cluster/kind-3nodes.yaml) z lokalnym rejestrem localhost:5001.
# Na podstawie skryptu "Local Registry" z dokumentacji kind:
# https://kind.sigs.k8s.io/docs/user/local-registry/
set -euo pipefail

cd "$(dirname "$0")/.."   # katalog główny repo (dla względnego ./data)

CLUSTER_NAME="${CLUSTER_NAME:-ad}"
REG_NAME="kind-registry"
REG_PORT="5001"

# 1. Rejestr (kontener registry:2), jeśli jeszcze nie działa
if [ "$(docker inspect -f '{{.State.Running}}' "${REG_NAME}" 2>/dev/null || true)" != "true" ]; then
  docker run -d --restart=always -p "127.0.0.1:${REG_PORT}:5000" --network bridge \
    --name "${REG_NAME}" registry:2
fi

# 2. Klaster
if ! kind get clusters | grep -qx "${CLUSTER_NAME}"; then
  kind create cluster --name "${CLUSTER_NAME}" --config cluster/kind-3nodes.yaml
fi

# 3. Każdy węzeł: "localhost:5001" → kontener rejestru w sieci kind
REGISTRY_DIR="/etc/containerd/certs.d/localhost:${REG_PORT}"
for node in $(kind get nodes --name "${CLUSTER_NAME}"); do
  docker exec "${node}" mkdir -p "${REGISTRY_DIR}"
  printf '[host."http://%s:5000"]\n' "${REG_NAME}" |
    docker exec -i "${node}" cp /dev/stdin "${REGISTRY_DIR}/hosts.toml"
done

# 4. Rejestr w sieci "kind", żeby węzły go widziały po nazwie
if [ "$(docker inspect -f '{{json .NetworkSettings.Networks.kind}}' "${REG_NAME}")" = "null" ]; then
  docker network connect kind "${REG_NAME}"
fi

# 5. Standardowa informacja o rejestrze dla narzędzi (KEP-1755)
kubectl apply -f - <<EOF
apiVersion: v1
kind: ConfigMap
metadata:
  name: local-registry-hosting
  namespace: kube-public
data:
  localRegistryHosting.v1: |
    host: "localhost:${REG_PORT}"
    help: "https://kind.sigs.k8s.io/docs/user/local-registry/"
EOF

kubectl wait --for=condition=Ready nodes --all --timeout=120s

# 6. metrics-server (kubectl top) – zużycie CPU/RAM podów, koszt gorącej kopii (RQ2).
#    Wersja przypięta. --kubelet-insecure-tls: kubelety kind mają certyfikaty
#    samopodpisane (bez IP węzła w SAN) – w klastrze testowym to akceptowalne.
METRICS_SERVER_VERSION="v0.9.1"
kubectl apply -f "https://github.com/kubernetes-sigs/metrics-server/releases/download/${METRICS_SERVER_VERSION}/components.yaml"
kubectl -n kube-system patch deployment metrics-server --type=json \
  -p '[{"op":"add","path":"/spec/template/spec/containers/0/args/-","value":"--kubelet-insecure-tls"}]'
kubectl -n kube-system rollout status deployment/metrics-server --timeout=120s

kubectl get nodes -o wide
