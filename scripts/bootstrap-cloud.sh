#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
[[ $(uname -sm) == 'Linux x86_64' ]] || { echo "Requires Linux x86_64" >&2; exit 1; }
source scripts/cloud-tools.sh
mkdir -p "$lc_root"/{bin,cache}
ln -sf "$(command -v python3)" "$lc_root/bin/python"
version() {
    python3 -c 'import json,sys; print(json.load(open("toolchain.lock.json"))["tools"][sys.argv[1]][sys.argv[2]])' "$1" "${2:-version}"
}
fetch() {
    local url=$1 hash=$2 file="$lc_root/cache/${1##*/}"
    if ! echo "$hash  $file" | sha256sum --check --status 2>/dev/null; then
        curl -fsSL --retry 3 --connect-timeout 20 --max-time 420 "$url" -o "$file.part" || return 1
        echo "$hash  $file.part" | sha256sum --check || return 1
        mv "$file.part" "$file"
    fi
    case "$3" in
        bin/*) install -m755 "$file" "$lc_root/$3" ;;
        protoc) unzip -qo "$file" -d "$lc_root/protoc" ;;
        gradle) unzip -qo "$file" -d "$lc_root"
                ln -sfn "gradle-$(version gradle)" "$lc_root/gradle" ;;
        *) mkdir -p "$lc_root/$3"
           tar -xf "$file" -C "$lc_root/$3" --strip-components="${4:-1}" ;;
    esac
}
gh=https://github.com
if [[ ${1:-} == --kind ]]; then
    fetch "$gh/kubernetes-sigs/kind/releases/download/v0.30.0/kind-linux-amd64" 517ab7fc89ddeed5fa65abf71530d90648d9638ef0c4cde22c2c11f8097b8889 bin/kind
    fetch https://dl.k8s.io/release/v1.34.0/bin/linux/amd64/kubectl cfda68cba5848bc3b6c6135ae2f20ba2c78de20059f68789c090166d6abc3e2c bin/kubectl
    exit 0
fi
buf=$(version buf)
protoc=$(version protoc)
node=$(version node)
go=$(version go)
jdk=$(version java jdk_version)
fetch "$gh/bufbuild/buf/releases/download/v$buf/buf-Linux-x86_64" 8720830e26a733da55bb89bcd3cb44849c0965fc0c44fb5d691cccdc64dca5af bin/buf
fetch "$gh/protocolbuffers/protobuf/releases/download/v$protoc/protoc-$protoc-linux-x86_64.zip" a45cda0989c17dd950db55f6fbe1e5814c50fda08e87aa422980ac1f89dddbbc protoc
fetch "$gh/PowerShell/PowerShell/releases/download/v7.5.4/powershell-7.5.4-linux-x64.tar.gz" 1fd7983fe56ca9e6233f126925edb24bf6b6b33e356b69996d925c4db94e2fef pwsh 0
chmod +x "$lc_root/pwsh/pwsh"
fetch "https://go.dev/dl/go$go.linux-amd64.tar.gz" 5c2c3b16caefa1d968a94c1daca04a7ca301a496d9b086e17ad77bb81393f053 go
fetch "https://nodejs.org/dist/v$node/node-v$node-linux-x64.tar.xz" 22982235e1b71fa8850f82edd09cdae7e3f32df1764a9ec298c72d25ef2c164f node
fetch "$gh/adoptium/temurin24-binaries/releases/download/jdk-$jdk%2B12/OpenJDK24U-jdk_x64_linux_hotspot_${jdk}_12.tar.gz" aea1cc55e51cf651c85f2f00ad021603fe269c4bb6493fa97a321ad770c9b096 jdk
fetch "$(version gradle source)" "$(version gradle bin_zip_sha256)" gradle
fetch https://static.rust-lang.org/rustup/archive/1.28.2/x86_64-unknown-linux-gnu/rustup-init 20a06e644b0d9bd2fbdbfd52d42540bdde820ea7df86e92e533c073da0cdd43c bin/rustup-init
if [[ ! -x "$CARGO_HOME/bin/rustup" ]]; then
    rustup-init -y --no-modify-path --default-toolchain none
fi
rustup toolchain install "$(version rust rustc_version)" --profile minimal --no-self-update
rustup default "$(version rust rustc_version)"
GOBIN="$lc_root/bin" go install "$(version protoc-gen-go module)"
corepack prepare "pnpm@$(version pnpm)" --activate
CI=true corepack pnpm --dir codegen/typescript install --frozen-lockfile
