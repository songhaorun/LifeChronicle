"""Only run on the owned, disposable CI cluster. TCP probes do not test ACLs."""
import concurrent.futures
import json
import os
from pathlib import Path
import subprocess
import sys

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from foundation import CHART, LOCK, run

MATRIX = yaml.safe_load((CHART / "matrix.yaml").read_text())
SERVER = """
import socket, sys
s = socket.create_server(('0.0.0.0', int(sys.argv[1])))
while True:
    c, _ = s.accept()
    c.close()
"""
CLIENT = """
import concurrent.futures, json, socket, sys, os
assert not os.path.exists('/var/run/secrets/kubernetes.io/serviceaccount/token')
def probe(pair):
    name, addr = pair
    try:
        socket.create_connection(addr, timeout=3).close()
        return name
    except TimeoutError:
        return None
if sys.argv[2] == 'dns':
    socket.gethostbyname('kubernetes.default.svc.cluster.local')
with concurrent.futures.ThreadPoolExecutor(24) as pool:
    print(json.dumps(list(filter(None, pool.map(probe, json.loads(sys.argv[1]).items())))))
"""


def kubectl(*args, data=None):
    return run("kubectl", "--context", "kind-" + os.environ["CLUSTER"], *args, data=data)


def pod(sa, zone, port, name=None):
    return {"apiVersion": "v1", "kind": "Pod",
            "metadata": {"name": name or sa, "namespace": "lc-" + zone,
                         "labels": {"lifechronicle.io/sa": sa, "suite": "r1-02"}},
            "spec": {"serviceAccountName": sa, "automountServiceAccountToken": False,
                     "securityContext": {"runAsNonRoot": True, "runAsUser": 65532,
                                         "seccompProfile": {"type": "RuntimeDefault"}},
                     "containers": [{"name": "tcp", "image": LOCK["images"]["probe"],
                                     "command": ["python", "-c", SERVER, str(port)],
                                     "readinessProbe": {"tcpSocket": {"port": port}, "periodSeconds": 2},
                                     "securityContext": {"allowPrivilegeEscalation": False,
                                                         "readOnlyRootFilesystem": True,
                                                         "capabilities": {"drop": ["ALL"]}}}]}}


def denied(obj, reason):
    proc = subprocess.run(["kubectl", "create", "--dry-run=server", "-f", "-"],
                          input=json.dumps(obj), text=True, capture_output=True)
    if proc.returncode == 0 or reason not in proc.stderr:
        raise RuntimeError("expected admission denial: " + reason)


def access():
    bad = pod("lc-gateway", "edge", 8080)
    bad["spec"]["containers"][0]["securityContext"]["allowPrivilegeEscalation"] = True
    denied(bad, "violates PodSecurity")
    bad = pod("lc-gateway", "edge", 8080)
    bad["metadata"]["labels"]["lifechronicle.io/sa"] = "lc-ingestion"
    denied(bad, "workload identity mismatch")
    bad = pod("lc-gateway", "edge", 8080)
    bad["spec"]["automountServiceAccountToken"] = True
    denied(bad, "business token forbidden")
    bad = pod("lc-gateway", "edge", 8080)
    bad["spec"]["volumes"] = [{"name": "source", "secret": {"secretName": "lc-gateway-source"}}]
    denied(bad, "unregistered credential volume")
    denied(pod("default", "edge", 8080), "dedicated identity required")
    bad = pod("lc-query", "private-api", 8080)
    bad["spec"]["volumes"] = [{"name": "other", "secret": {"secretName": "lc-control-api-platform"}}]
    denied(bad, "unregistered credential volume")
    kubectl("-n", "lc-edge", "get", "networkpolicies", "--as=system:serviceaccount:lc-gitops:argocd-application-controller")
    kubectl("-n", "lc-edge", "get", "secret", "lc-gateway-source", "-o", "name",
            "--as=system:serviceaccount:lc-edge:lc-source-reader")
    for sa in ("lc-gateway", "default", "lc-source-reader"):
        proc = subprocess.run(["kubectl", "-n", "lc-edge", "get", "secrets",
                               "--as=system:serviceaccount:lc-edge:" + sa],
                              text=True, capture_output=True)
        if not proc.returncode or "Forbidden" not in proc.stderr:
            raise RuntimeError("expected RBAC Forbidden")
    print("Restricted admission and API allow/deny OK", flush=True)


def traffic():
    pods = [pod(sa, row["zone"], row.get("port", 8080)) for sa, row in MATRIX.items()]
    gateway = next(p["spec"] for p in pods if p["metadata"]["name"] == "lc-gateway")
    gateway["volumes"] = [{"name": "auth", "secret": {"secretName": "lc-gateway-auth"}}]
    gateway["containers"][0]["volumeMounts"] = [{"name": "auth", "mountPath": "/auth", "readOnly": True}]
    isolated = pod("lc-gateway", "edge", 8080, "isolated")
    del isolated["metadata"]["labels"]["lifechronicle.io/sa"]
    pods.append(isolated)
    # Outside the ten zones, a peer with neither ingress nor egress restrictions
    # isolates each direction of the default deny.
    peer = pod("r1-peer", "edge", 8080)
    peer["metadata"]["namespace"] = "default"
    pods.append(peer)
    kubectl("-n", "default", "create", "serviceaccount", "r1-peer")
    kubectl("create", "-f", "-", data=yaml.safe_dump_all(pods))
    kubectl("wait", "-A", "pods", "-l", "suite=r1-02", "--for=condition=Ready", "--timeout=180s")
    items = json.loads(kubectl("get", "pods", "-A", "-l", "suite=r1-02", "-o", "json"))["items"]
    ips = {p["metadata"]["name"]: p["status"]["podIP"] for p in items}
    targets = {sa: [ips[sa], row.get("port", 8080)] for sa, row in MATRIX.items()}
    targets.update({sa: [ips[sa], 8080] for sa in ("isolated", "r1-peer")})

    def check(sa):
        row = MATRIX.get(sa, {})
        ns = "default" if sa == "r1-peer" else "lc-" + row.get("zone", "edge")
        destinations = targets if row else {n: targets[n] for n in ("isolated", "r1-peer")}
        actual = json.loads(kubectl("-n", ns, "exec", sa, "--", "python", "-c", CLIENT,
                                    json.dumps(destinations), "dns" if row.get("dns") else "-"))
        expected = set(row.get("grants", {})) | {sa}
        if set(actual) != expected:
            raise RuntimeError(f"{sa}: unexpected connectivity difference {expected ^ set(actual)}")
        print(sa, "TCP allow and deny OK", flush=True)

    with concurrent.futures.ThreadPoolExecutor(4) as pool:
        list(pool.map(check, targets))
    print("INF-C010/C011/C017 TCP fixtures only")


if __name__ == "__main__":
    if os.environ.get("OWNED") != "true" or kubectl("config", "current-context") != "kind-" + os.environ["CLUSTER"]:
        raise RuntimeError("expected owned CI cluster")
    import rotation
    rotation.certificates(kubectl)
    access()
    traffic()
    rotation.credentials(kubectl)
