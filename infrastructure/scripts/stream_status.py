"""Only emit bounded redacted conditions and exception class names."""
import re
import subprocess
from diagnostics import redact
from streaming import get, owned, STREAM, PROCESS

owned()
for ns, kinds in [(STREAM, ["kafkas", "kafkatopics", "kafkausers", "strimzipodsets"]),
                  (PROCESS, ["flinkdeployments"])]:
    for kind in kinds:
        try:
            items = get(ns, kind)["items"]
        except subprocess.CalledProcessError:
            continue
        for obj in items[:4]:
            status = obj.get("status", {})
            for cond in status.get("conditions", []):
                print(obj["metadata"]["name"], cond["type"], redact(cond.get("message", "")))
            if status.get("error"):
                print(kind, redact(status["error"])[:300])
    for pod in get(ns, "pods")["items"][:14]:
        name = pod["metadata"]["name"]
        p = subprocess.run(["kubectl", "-n", ns, "logs", name, "--all-containers", "--tail=160"],
                           text=True, capture_output=True)
        lines = [s for s in p.stdout.splitlines() if re.search("ERROR|Exception|Caused by:|forbidden|FATAL|[Ee]rror:|permission denied|unknown flag|[Ff]ailed to", s)]
        for line in dict.fromkeys(lines[:2] + lines[-5:]):
            print(name, redact(line)[:300])

for app in get("lc-gitops", "applications")["items"]:
    status = app.get("status", {})
    print(app["metadata"]["name"], status.get("sync", {}).get("status"),
          status.get("health", {}).get("status"))
    for cond in status.get("conditions", [])[:3]:
        print(redact(cond.get("message", "")))
    for obj in status.get("resources", []):
        if obj.get("status") != "Synced":
            print("diff", obj["kind"], obj["name"], obj.get("status"))
    for obj in status.get("operationState", {}).get("syncResult", {}).get("resources", []):
        if obj.get("status") == "SyncFailed":
            print(obj["name"], redact(obj.get("message", "")))
