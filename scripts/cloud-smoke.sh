#!/usr/bin/env bash
# R1-01 capability check, independent of the Phase 0 gate.
set -euo pipefail
cd "$(dirname "$0")/.."
source scripts/cloud-tools.sh
uname -sm
nproc
df -h .
for limit in /sys/fs/cgroup/{cpu.max,memory.max}; do
    if [[ -r $limit ]]; then echo "$limit $(cat "$limit")"; fi
done
command -v docker || { echo 'Docker CLI unavailable' >&2; exit 1; }
endpoint=${DOCKER_HOST:-$(docker context inspect --format '{{.Endpoints.docker.Host}}')}
[[ $endpoint == unix://* && -z ${DOCKER_CONTEXT:-} ]] || { echo "Require a local Docker socket" >&2; exit 1; }
export DOCKER_HOST="$endpoint" KIND_EXPERIMENTAL_PROVIDER=docker
timeout 30 docker version
timeout 30 docker info --format 'Docker {{.ServerVersion}} {{.Driver}}'
if timeout 120 docker run --rm --network none hello-world:linux@sha256:5e22040d441e5fb3aed38368acbe8486b575d7018df38dbdfbc7311fbb2ef3a9; then
    echo "Docker run passed"
    run=0
else
    echo "Docker run failed; checking kind separately" >&2
    run=1
fi
kind version
kubectl version --client
dir=$(mktemp -d)
export KUBECONFIG="$dir/config"
name="lc-$(cat /proc/sys/kernel/random/uuid)"
image=kindest/node:v1.34.0@sha256:7416a61b42b1662ca6ca89f02028ac133a309a2a30ba309614e8ec94d976dc5a
cleanup() {
    timeout 90 kind delete cluster --name "$name" || { echo "Check residual cluster $name" >&2; exit 1; }
    rm -f "$KUBECONFIG"
    rmdir "$dir"
}
trap cleanup EXIT
echo "Creating $name"
timeout 420 kind create cluster --name "$name" --image "$image" --wait 150s
kubectl --context "kind-$name" wait --for=condition=Ready node --all --timeout=90s
kubectl --context "kind-$name" get nodes
kubectl --context "kind-$name" get --raw=/readyz
echo " kind ready"
exit "$run"
