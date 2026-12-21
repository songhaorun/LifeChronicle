"""Helpers restricted to the disposable Actions kind cluster."""
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile
import yaml

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / "scripts"))
from streaming import owned, k, ROOT, LOCK, run, get

MATRIX = yaml.safe_load((ROOT / "helm/lifechronicle/matrix.yaml").read_text())
NS = "lc-storage"
LOCKS = LOCK["storage"]


def ns(sa):
    return "lc-" + MATRIX[sa]["zone"]


def credential():
    return secrets.token_hex(20)


def cert(host):
    with tempfile.TemporaryDirectory() as tmp:
        p = Path(tmp)
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:3072", "-nodes", "-days", "1",
            "-subj", "/CN=" + host, "-addext", "subjectAltName=DNS:" + host + ",DNS:localhost",
            "-keyout", p / "key", "-out", p / "crt"], check=True, capture_output=True)
        return {"private.key": (p / "key").read_text(), "public.crt": (p / "crt").read_text(),
                "ca.crt": (p / "crt").read_text()}


def resource(kind, name, zone=NS, api="v1", **fields):
    return dict(apiVersion=api, kind=kind, metadata=dict(name=name, namespace=zone), **fields)


def apply(*items):
    k("apply", "--server-side", "-f", "-", data=json.dumps(dict(apiVersion="v1", kind="List", items=items)))


def secret(sa, data):
    apply(resource("Secret", sa + "-storage", ns(sa), stringData=data))


def invoke(sa, *command):
    return k("-n", ns(sa), "exec", sa, "--", *command)


def pod(sa, command=None, disk=False, env=None, credentials=True):
    volumes = [dict(name="keys", secret={"secretName": sa + "-storage"}),
               dict(name="tmp", emptyDir={"medium": "Memory"})]
    if disk:
        volumes.append(dict(name="data", persistentVolumeClaim={"claimName": sa}))
    if not credentials:
        volumes = volumes[1:]
    mounts = [dict(name=v["name"], mountPath="/" + v["name"], readOnly=v["name"] == "keys")
              for v in volumes]
    container = dict(name="storage", image="storage:" + os.environ["REVISION"], imagePullPolicy="Never",
                     command=command or ["sleep", "infinity"], workingDir="/suite",
                     env=[dict(name=n, value=v) for n, v in {"HOME": "/tmp", **(env or {})}.items()],
                     volumeMounts=mounts, securityContext=dict(allowPrivilegeEscalation=False,
                     readOnlyRootFilesystem=True, capabilities={"drop": ["ALL"]}))
    if disk:
        container["readinessProbe"] = {"tcpSocket": {"port": 9000}, "periodSeconds": 2}
    item = resource("Pod", sa, ns(sa), spec=dict(serviceAccountName=sa, automountServiceAccountToken=False,
                    containers=[container], volumes=volumes,
                    securityContext=dict(runAsUser=65532, fsGroup=65532, runAsNonRoot=True,
                                         seccompProfile={"type": "RuntimeDefault"})))
    item["metadata"]["labels"] = {"lifechronicle.io/sa": sa}
    apply(item)
    k("-n", ns(sa), "wait", "--for=condition=Ready", "pod/" + sa, "--timeout=100s")


def cases(endpoint):
    subprocess.run([sys.executable, HERE.parent / "acl.py", "--stage", "R1-04", "--endpoint",
                    endpoint, "--adapter", HERE / "adapter.py"], check=True)


def isolation(targets, hot=False):
    """Only a timeout to an independently reachable Service is network evidence."""
    for sa in ["lc-public-api", "lc-opa-control"] + ([] if hot else ["lc-query"]):
        pod(sa, credentials=False)
        for service, port, owner in targets:
            address = get(NS, "service", service)["spec"]["clusterIP"]
            code = f"import socket; socket.create_connection(('{address}', {port}), 3).close()"
            invoke(owner, "python", "-c", code)
            result = invoke(sa, "python", "-c", "try:\n    " + code +
                            "\nexcept TimeoutError:\n    print('blocked')")
            assert result == "blocked", (sa, service)
            print("INF-C010/016", sa, service, "blocked")
