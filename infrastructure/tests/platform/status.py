"""Surface only known error categories, never lines from service logs."""
import json
import os
import subprocess

if os.getenv("OWNED") != "true":
    raise SystemExit("owned cluster required")
base = ["kubectl", "--context", "kind-" + os.environ["CLUSTER"], "-n", "lc-storage"]
patterns = ["permission denied", "connection refused", "no such host", "i/o timeout", "x509:",
            "certificate required", "unknown authority", "authentication failed", "no pg_hba.conf entry",
            "database system is starting", "not initialized", "schema version", "relation already exists",
            "unknown flag", "unknown field", "failed to load", "context deadline exceeded",
            "namespace not found", "unavailable", "out of memory", "address already in use",
            "does not exist", "read-only file system", "runtime error", "panic:"]
pods = json.loads(subprocess.check_output(base + ["get", "pods", "-o", "json"]))["items"]
for pod in pods:
    name = pod["metadata"]["name"]
    if not name.startswith(("workflow", "lc-valkey")):
        continue
    for key in ("initContainerStatuses", "containerStatuses"):
        for container in pod.get("status", {}).get(key, []):
            state, detail = next(iter(container["state"].items()))
            if state == "terminated" and detail.get("exitCode") == 0:
                continue
            output = subprocess.run(base + ["logs", name, "-c", container["name"], "--tail=150"],
                                    capture_output=True, timeout=15).stdout.lower()
            print(name, container["name"], state, detail.get("exitCode"),
                  [p for p in patterns if p.encode() in output])
