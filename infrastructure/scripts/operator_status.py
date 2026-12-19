"""Print only known diagnostic categories. Never forward raw operator logs."""
import re
import subprocess

for ns, deploy in [("lc-control", n) for n in ("cert-manager", "cert-manager-webhook",
                                               "cert-manager-cainjector")] + [("lc-edge", "external-secrets")]:
    p = subprocess.run(["kubectl", "-n", ns, "logs", "deployment/" + deploy, "--tail=150"],
                       text=True, capture_output=True)
    if p.returncode:
        continue
    categories = ["forbidden", "cannot list", "cannot get", "cannot watch", "cannot create",
                  "cannot patch", "cannot update", "unknown flag", "unknown controller",
                  "connection refused", "deadline exceeded", "timed out", "failed", "x509",
                  "Unauthorized", "not found", "no matches", "not allowed", "error"]
    for line in p.stdout.splitlines():
        found = [c for c in categories if c.lower() in line.lower()]
        if found:
            resources = re.findall(r'\b(?:challenges|ingresses|pods|services|secrets|namespaces|certificates|clusterissuers|issuers|orders|leases|serviceaccounts|configmaps|generatorstates|certificaterequests|validatingwebhookconfigurations|mutatingwebhookconfigurations)\b', line)
            print(deploy, sorted(set(resources)), found)
            categories = [c for c in categories if c not in found]
