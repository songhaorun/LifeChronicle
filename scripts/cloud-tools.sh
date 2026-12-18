#!/usr/bin/env bash
# Source this file from the repository root in a Linux x86_64 checkout.
lc_root="$PWD/.tools/linux"
export JAVA_HOME="$lc_root/jdk"
export CARGO_HOME="$lc_root/cargo" RUSTUP_HOME="$lc_root/rustup"
export COREPACK_HOME="$PWD/.tools/corepack" GRADLE_USER_HOME="$PWD/.tools/gradle-cache"
export PATH="$lc_root/bin:$lc_root/pwsh:$lc_root/go/bin:$lc_root/node/bin:$JAVA_HOME/bin:$lc_root/gradle/bin:$lc_root/protoc/bin:$CARGO_HOME/bin:$PATH"
export GOTOOLCHAIN=local
