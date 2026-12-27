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
