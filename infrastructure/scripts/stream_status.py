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
        lines = [s for s in p.stdout.splitlines() if re.search("ERROR|Exception|Caused by:|forbidden", s)]
        for line in dict.fromkeys(lines[-4:]):
            print(name, redact(line)[:300])
