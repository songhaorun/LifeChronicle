"""Build only the disposable runner probe. No credentials in the build context."""
import os
from pathlib import Path
import subprocess
import yaml

here = Path(__file__).resolve().parent
lock = yaml.safe_load((here.parents[1] / "versions.yaml").read_text())["storage"]
args = []
for key in ("go", "python", "minio", "mc"):
    value = lock[key]
    if isinstance(value, dict):
        args.extend(["--build-arg", key.upper() + "_SHA=" + value["sha256"]])
        value = value["version"]
    args.extend(["--build-arg", key.upper() + "=" + value])
if os.environ["COMPONENT"] == "hot":
    args.extend(["--target", "client"])
subprocess.run(["docker", "build", *args, "-t", "storage:" + os.environ["REVISION"], here], check=True)
