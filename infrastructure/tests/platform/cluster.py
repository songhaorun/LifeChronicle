#!/usr/bin/env python3
"""Disposable kind probes. Credentials are mounted only for the selected principal."""
import hashlib
import json
import secrets
import os
from pathlib import Path
import subprocess
import sys

import yaml

ROOT = Path(__file__).resolve().parents[2]
MATRIX = yaml.safe_load((ROOT / "helm/lifechronicle/matrix.yaml").read_text())
IMAGE = "lc-platform:" + os.environ["REVISION"]


def namespace(sa):
    return "lc-" + MATRIX[sa]["zone"]


def kube(sa, *args, data=None):
    subprocess.run(["kubectl", "-n", namespace(sa), *args], input=data, text=True, check=True)


def deploy(sa, files, cmd, port=None):
    labels = {"lifechronicle.io/sa": sa, "app": sa}
    kube(sa, "create", "secret", "generic", sa + "-platform",
         *["--from-file=" + f for f in ["ca.crt", *files]])
    container = dict(name="probe", image=IMAGE, imagePullPolicy="Never", command=cmd,
                     workingDir="/fixture", env=[dict(name="LC_CERTS", value="/fixture")],
                     resources=dict(requests=dict(cpu="20m", memory="48Mi"), limits=dict(cpu="500m", memory="192Mi")),
                     volumeMounts=[dict(name="fixture", mountPath="/fixture", readOnly=True)],
                     securityContext=dict(allowPrivilegeEscalation=False, readOnlyRootFilesystem=True,
                                          capabilities={"drop": ["ALL"]}))
    if port:
        container["readinessProbe"] = dict(tcpSocket=dict(port=port), periodSeconds=2)
        kube(sa, "apply", "-f", "-", data=json.dumps(dict(
            apiVersion="v1", kind="Service", metadata=dict(name=sa),
            spec=dict(selector=labels, ports=[dict(port=port)]))))
    spec = dict(serviceAccountName=sa, automountServiceAccountToken=False,
                securityContext=dict(runAsNonRoot=True, runAsUser=10001,
                                     seccompProfile=dict(type="RuntimeDefault")),
                containers=[container], volumes=[dict(name="fixture", secret=dict(secretName=sa+"-platform"))])
    kube(sa, "apply", "-f", "-", data=json.dumps(dict(
        apiVersion="v1", kind="Pod", metadata=dict(name=sa, labels=labels), spec=spec)))


def setup():
    opa, cache = "lc-opa-control", "lc-valkey"
    deploy(opa, ["server.crt", "server.key", "verify.pem", "bundle.tar.gz"],
           ["opa", "run", "-s", "-a", "0.0.0.0:8181", "--authentication=tls",
            "--authorization=basic", "--tls-cert-file=server.crt", "--tls-private-key-file=server.key",
            "--tls-ca-cert-file=ca.crt", "--verification-key=verify.pem", "-b", "bundle.tar.gz",
            "--log-level=error"], 8181)
    deploy(cache, ["cache.crt", "cache.key", "users.acl", "cache.conf"],
           ["valkey-server", "cache.conf"], 6379)
    callers = [sa for sa, row in MATRIX.items() if opa in row["grants"]]
    for sa in callers:
        files = [sa+".crt", sa+".key"]
        if cache in MATRIX[sa]["grants"]:
            files.append(sa+".password")
        deploy(sa, files, ["sleep", "1800"])
    for sa in [opa, cache, *callers]:
        kube(sa, "wait", "--for=condition=Ready", "pod/"+sa, "--timeout=90s")


def cold_restart():
    cache, query = "lc-valkey", "lc-query"
    old = Path(query+".password").read_text().strip()
    new = secrets.token_hex(32)
    digest = lambda value: hashlib.sha256(value.encode()).hexdigest()
    acl = Path("users.acl")
    acl.write_text(acl.read_text().replace(digest(old), digest(new)))
    Path(query+".password").write_text(new)
    for sa in (cache, query):
        kube(sa, "delete", "pod", sa, "--wait=true")
        kube(sa, "delete", "secret", sa+"-platform")
    deploy(cache, ["cache.crt", "cache.key", "users.acl", "cache.conf"],
           ["valkey-server", "cache.conf"], 6379)
    deploy(query, [query+".crt", query+".key", query+".password"], ["sleep", "1800"])
    for sa in (cache, query):
        kube(sa, "wait", "--for=condition=Ready", "pod/"+sa, "--timeout=90s")
    kube(query, "exec", "-i", query, "--", "python", "-c", """
import os, subprocess, sys, time
host = 'lc-valkey.lc-storage.svc'
cmd = ['valkey-cli', '-e', '--raw', '--tls', '--cacert', 'ca.crt', '--sni', host,
       '-h', host, '--user', 'lc-query', 'GET', 'query:probe']
def read(password):
    return subprocess.run(cmd, capture_output=True, text=True,
                          env=dict(os.environ, VALKEYCLI_AUTH=password), timeout=5)
old = sys.stdin.read()
with open('lc-query.password') as f:
    password = f.read()
# Pod readiness does not imply the replacement Service route is ready yet.
deadline = time.monotonic() + 45
while True:
    try:
        current = read(password)
        if current.returncode == 0:
            break
        if 'WRONGPASS' in current.stdout + current.stderr:
            raise RuntimeError('replacement credentials not active')
    except subprocess.TimeoutExpired:
        pass
    if time.monotonic() >= deadline:
        raise RuntimeError('replacement TLS service unavailable')
    time.sleep(1)
if current.stdout.strip():
    raise RuntimeError('expected cold miss')
prior = read(old)
if not prior.returncode or 'WRONGPASS' not in prior.stdout + prior.stderr:
    raise RuntimeError('missing native rejection of retired credential')
""", data=old)
    print("Valkey replacement Pod rejected old password and returned cold miss")


if __name__ == "__main__":
    if sys.argv[1:] == ["setup"]:
        setup()
    elif sys.argv[1:] == ["restart"]:
        cold_restart()
    else:
        case = json.load(sys.stdin)
        sa, peer = case["account"], case["endpoint"]
        host = peer + "." + namespace(peer) + ".svc"
        kube(sa, "exec", "-i", sa, "--", "env", "LC_HOST="+host,
             "CACHE_TTL_SECONDS="+os.getenv("CACHE_TTL_SECONDS", "60"), "python",
             "/adapter.py", data=json.dumps(case))
