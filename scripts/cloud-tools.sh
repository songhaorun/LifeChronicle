#!/usr/bin/env bash
# Source this file from the repository root in a Linux x86_64 checkout.
lc_root="$PWD/.tools/linux"
export JAVA_HOME="$lc_root/jdk"
export CARGO_HOME="$lc_root/cargo" RUSTUP_HOME="$lc_root/rustup"
export COREPACK_HOME="$PWD/.tools/corepack" GRADLE_USER_HOME="$PWD/.tools/gradle-cache"
export PATH="$lc_root/bin:$lc_root/pwsh:$lc_root/go/bin:$lc_root/node/bin:$JAVA_HOME/bin:$lc_root/gradle/bin:$lc_root/protoc/bin:$CARGO_HOME/bin:$PATH"
export GOTOOLCHAIN=local
# Cloud tasks may have a read-only home directory.
export GOPATH="$lc_root/gopath" GOMODCACHE="$lc_root/gopath/pkg/mod" GOCACHE="$lc_root/go-build"
export XDG_CACHE_HOME="$lc_root/cache" XDG_DATA_HOME="$lc_root/data" XDG_CONFIG_HOME="$lc_root/config"
export DOTNET_CLI_HOME="$lc_root/dotnet" POWERSHELL_TELEMETRY_OPTOUT=1
