"""Bounded diagnostic classification only, never forward arbitrary log lines."""
import re
import subprocess
from cluster import NS, k, get, owned

PATTERNS = (
    "AccessDenied", "InvalidAccessKeyId", "SignatureDoesNotMatch", "NoSuchBucket", "certificate verify failed",
    "connection refused", "No route to host", "timed out", "i/o timeout", "permission denied",
    "could not translate host name", "no such host", "denied the request", "violates PodSecurity",
    "dedicated identity required", "unknown field", "read-only file system", "not found",
    "unable to validate", "connection reset", "out of memory", "unable to get local issuer",
    "insufficient cpu", "insufficient memory", "failed to pull image", "no pg_hba.conf entry",
    "replication slot", "could not connect", "name or service not known", "unexpected EOF",
    "invalid value", "invalid configuration", "does not exist", "TLS handshake", "x509",
    "invalid port", "not authorized", "authentication failed", "no space left", "cannot start",
    "invalid credentials", "unable to locate credentials", "server login failed", "missing required",
    "server closed the connection", "conflict", "not permitted", "connection failure",
    "no such file", "already exists", "invalid format", "not allowed", "invalid reference",
)


def classify(content):
    matches = [p for p in PATTERNS if p.lower() in content.lower()]
    codes = re.findall(r"\b(?:Code: |SQLSTATE )([0-9]{1,5})\b", content)
    return sorted(set(matches + codes))[:15]


owned()
for zone in (NS, "restore-ledger", "restore-catalog", "cnpg-system", "kube-system", "lc-processing"):
    for event in get(zone, "events")["items"]:
        if event["type"] == "Warning":
            print(zone, event["involvedObject"]["name"], event["reason"], classify(event.get("message", "")))
    for p in get(zone, "pods")["items"]:
        name = p["metadata"]["name"]
        if zone == "kube-system" and "clickhouse-operator" not in name:
            continue
        for c in p["spec"]["containers"]:
            try:
                raw = k("-n", zone, "logs", name, "-c", c["name"], "--tail=150", "--limit-bytes=60000")
            except subprocess.CalledProcessError:
                continue
            matches = classify(raw)
            if matches:
                print(zone, name, c["name"], matches)
