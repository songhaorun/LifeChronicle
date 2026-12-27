"""Test real OPA egress against ready matrix listeners in a disposable cluster."""
import json
import os
from pathlib import Path
import sys

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from live import CLIENT, MATRIX, kubectl, pod

if os.environ.get("OWNED") != "true" or kubectl("config", "current-context") != "kind-" + os.environ["CLUSTER"]:
    raise RuntimeError("expected owned CI cluster")

peers = ["lc-control-db", "lc-ack-db", "lc-clickhouse", "lc-kafka", "lc-catalog", "lc-objects", "lc-otel"]
listeners = [pod(name, MATRIX[name]["zone"], MATRIX[name]["port"]) for name in peers]
kubectl("create", "-f", "-", data=yaml.safe_dump_all(listeners))
kubectl("wait", "-A", "pods", "-l", "suite=r1-02", "--for=condition=Ready", "--timeout=180s")
items = json.loads(kubectl("get", "pods", "-A", "-l", "suite=r1-02", "-o", "json"))["items"]
ips = {item["metadata"]["name"]: item["status"]["podIP"] for item in items}
targets = {name: [ips[name], MATRIX[name]["port"]] for name in peers}
actual = json.loads(kubectl("-n", "lc-control", "exec", "lc-opa-control", "--", "python",
                            "-c", CLIENT, json.dumps(targets), "dns"))
if actual != ["lc-otel"]:
    raise RuntimeError("unexpected OPA egress")
print("OPA Pod reached telemetry only. Six protected TCP fixtures blocked.")
