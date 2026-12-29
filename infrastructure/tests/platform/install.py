"""Build disposable native test tools in the runner temporary directory."""
import hashlib
from pathlib import Path
import subprocess
import sys
import tarfile
import urllib.request

import yaml

root = Path(sys.argv[1])
lock = yaml.safe_load(Path("infrastructure/versions.yaml").read_text())["platformProbes"]
for name, url in {
    "opa": "https://github.com/open-policy-agent/opa/releases/download/v{version}/opa_linux_amd64_static",
    "valkey": "https://codeload.github.com/valkey-io/valkey/tar.gz/refs/tags/{version}",
}.items():
    target = root / (name if name == "opa" else "source.tar.gz")
    urllib.request.urlretrieve(url.format(**lock[name]), target)
    if hashlib.sha256(target.read_bytes()).hexdigest() != lock[name]["sha256"]:
        raise SystemExit(f"{name} digest mismatch")
    if name == "opa":
        target.chmod(0o700)
    else:
        with tarfile.open(target) as archive:
            archive.extractall(root, filter="data")
        (root / ("valkey-" + lock[name]["version"])).rename(root / "valkey")
        subprocess.run(["make", "-C", root / "valkey", "-j2", "BUILD_TLS=yes",
                        "MALLOC=libc", "OPTIMIZATION=-O1"], check=True)

temporal = lock["temporal"]
cli = temporal["cli"]
for asset, source, digest in [
    ("temporal.tgz", "helm-charts/releases/download/temporal-{0}/temporal-{0}.tgz".format(
        temporal["chart"]), temporal["sha256"]),
    ("cli.tgz", "cli/releases/download/v{0}/temporal_cli_{0}_linux_amd64.tar.gz".format(
        cli["version"]), cli["sha256"]),
]:
    target = root / asset
    urllib.request.urlretrieve("https://github.com/temporalio/" + source, target)
    if hashlib.sha256(target.read_bytes()).hexdigest() != digest:
        raise SystemExit(f"{asset} digest mismatch")
with tarfile.open(root / "cli.tgz") as archive:
    archive.extract("temporal", root, filter="data")
