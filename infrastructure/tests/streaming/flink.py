"""Exercise real Flink recovery on a dedicated, PVC-backed HTTPS S3 endpoint."""
import base64
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import tempfile

from streaming import (PROCESS as NS, STATE, api, apply, get, image, install, k, owned,
                       policy, render, rule, run, until, wait)

S3 = {"lifechronicle.io/sa": "proof-storage"}
JM = {"component": "jobmanager", "app": "proof"}
TM = {"component": "taskmanager", "app": "proof"}
OP = {"lifechronicle.io/sa": "flink-operator"}
HA = "rbac.authorization.k8s.io"
RESOURCE = "flinkdeployment/proof"


def resource(kind, name, version="v1", **fields):
    return dict(apiVersion=version, kind=kind, metadata=dict(name=name, namespace=NS), **fields)


def private(name, values):
    # API validation errors can echo fields. No stderr or secret material in argv.
    data = json.dumps(resource("Secret", name, stringData=values))
    k("create", "-f", "-", data=data)


def permissions():
    apply(resource("ServiceAccount", "proof-storage", automountServiceAccountToken=False),
          resource("ServiceAccount", "flink-task"),
          resource("Role", "proof-discovery", HA + "/v1", rules=[
              dict(apiGroups=[""], resources=["configmaps"], verbs=["get", "list", "watch"])]),
          resource("RoleBinding", "proof-discovery", HA + "/v1",
                   roleRef=dict(apiGroup=HA, kind="Role", name="proof-discovery"),
                   subjects=[dict(kind="ServiceAccount", name="flink-task", namespace=NS)]))
    for selector, name in [(JM, "job"), (TM, "task")]:
        outgoing = [*api(), rule("to", NS, S3, 8443)]
        incoming = []
        for peer, ports in [(JM, [6123, 6124, 8081]), (TM, [6121, 6122])]:
            outgoing.append(rule("to", NS, peer, *ports))
            incoming.append(rule("from", NS, peer, *([6123, 6124, 8081] if selector == JM else [6121, 6122])))
        if selector == JM:
            incoming.append(rule("from", NS, OP, 8081))
        apply(policy(NS, "proof-" + name, selector, outgoing, incoming))
    apply(policy(NS, "proof-storage", S3, [], [rule("from", NS, s, 8443) for s in (JM, TM)]))


def storage():
    cert = resource("Certificate", "proof-storage", "cert-manager.io/v1", spec=dict(
        secretName="proof-storage", dnsNames=["state.lc-processing.svc"], duration="2h",
        issuerRef=dict(name="lc-local"), privateKey=dict(algorithm="ECDSA", size=256, rotationPolicy="Always")))
    cert["metadata"]["namespace"] = "lc-control"
    apply(cert)
    wait("lc-control", "certificate/proof-storage")
    pem = get("lc-control", "secret/proof-storage")["data"]
    access, secret = secrets.token_hex(10), secrets.token_hex(32)
    identity = dict(name="proof", credentials=[dict(accessKey=access, secretKey=secret)],
                    actions=[a + ":lc-state" for a in ("Read", "List", "Write", "Tagging")])
    private("proof-state", {"access": access, "secret": secret})
    private("proof-server", {"tls.crt": base64.b64decode(pem["tls.crt"]).decode(),
                             "tls.key": base64.b64decode(pem["tls.key"]).decode(),
                             "s3.json": json.dumps(dict(identities=[identity]))})
    apply(resource("PersistentVolumeClaim", "proof-storage", spec=dict(
        accessModes=["ReadWriteOnce"], resources=dict(requests=dict(storage="3Gi")))),
          resource("Service", "state", spec=dict(selector=S3, ports=[dict(port=8443)])))
    server = dict(name="s3", image=image("seaweed"), command=["/usr/bin/weed"],
                  args=["mini", "-dir=/data", "-ip=127.0.0.1", "-ip.bind=0.0.0.0",
                        "-bucket=lc-state", "-s3.config=/auth/s3.json", "-s3.port.https=8443",
                        "-s3.cert.file=/auth/tls.crt", "-s3.key.file=/auth/tls.key", "-webdav=false",
                        "-mq.broker=false", "-s3.autoCreateBucket=false"],
                  securityContext=dict(allowPrivilegeEscalation=False, capabilities=dict(drop=["ALL"])),
                  readinessProbe=dict(tcpSocket=dict(port=8443), periodSeconds=3),
                  volumeMounts=[dict(name="data", mountPath="/data"), dict(name="auth", mountPath="/auth", readOnly=True)])
    spec = dict(serviceAccountName="proof-storage", automountServiceAccountToken=False,
                securityContext=dict(runAsNonRoot=True, runAsUser=1000, fsGroup=1000,
                                     seccompProfile=dict(type="RuntimeDefault")),
                containers=[server], volumes=[dict(name="data", persistentVolumeClaim=dict(claimName="proof-storage")),
                                              dict(name="auth", secret=dict(secretName="proof-server"))])
    apply(resource("Deployment", "proof-storage", "apps/v1", spec=dict(
        selector=dict(matchLabels=S3), strategy=dict(type="Recreate"),
        template=dict(metadata=dict(labels=S3), spec=spec))))
    wait(NS, "deployment/proof-storage", "Available", 150)
    return base64.b64decode(pem["ca.crt"])


def files(ca):
    with tempfile.TemporaryDirectory() as temp:
        folder = Path(temp)
        # Compile against the exact libraries shipped in the locked runtime.
        run("docker", "pull", image("flink"))
        container = run("docker", "create", image("flink"))
        try:
            run("docker", "cp", container + ":/opt/flink/lib", folder)
        finally:
            run("docker", "container", "rm", container)
        run("javac", "--release", "17", "-cp", str(folder / "lib/*"), "-d", folder,
            Path(__file__).with_name("Recovery.java"))
        jar = folder / "recovery.jar"
        run("jar", "--create", "--file", jar, "-C", folder, "Recovery.class", "-C", folder, "Recovery$Sum.class")
        trust = folder / "trust.jks"
        subprocess.run(["keytool", "-importcert", "-noprompt", "-storetype", "JKS", "-keystore", trust,
                        "-storepass:env", "STORE_PASS", "-alias", "proof"], input=ca,
                       env={**os.environ, "STORE_PASS": secrets.token_hex(16)}, check=True)
        apply(resource("ConfigMap", "proof-files", binaryData={
            f.name: base64.b64encode(f.read_bytes()).decode() for f in (jar, trust)}))


if __name__ == "__main__":
    owned()
    install("flinkOperator")
    permissions()
    files(storage())
    deployment, = [o for o in render("local") if o["kind"] == "FlinkDeployment"]
    apply(deployment)
    def running():
        status = get(NS, RESOURCE).get("status", {})
        if status.get("jobManagerDeploymentStatus") == "ERROR":
            raise RuntimeError("Flink operator rejected deployment")
        return status.get("jobStatus", {}).get("state") == "RUNNING"
    until(running, "running Job", 210)
