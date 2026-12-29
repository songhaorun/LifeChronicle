"""Temporal against an isolated CNPG Cluster in the owned kind acceptance job."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "tests/storage"), str(ROOT / "temporal")]
from cluster import NS, apply, credential, get, k, owned, resource
from platforms import install, network, policy, restart, rule, wait_for
from postgres import ready, sql
from render import TEMPORAL, render

SERVER = {"app.kubernetes.io/instance": "workflows", "app.kubernetes.io/name": "temporal"}
PG = {"cnpg.io/cluster": "workflows"}
WORKER = {"component": "workflow-probe"}
FRONTEND = "workflows-temporal-frontend.lc-storage.svc"


def certificates():
    with tempfile.TemporaryDirectory() as tmp:
        def openssl(*args):
            subprocess.run(["openssl", *args], cwd=tmp, check=True, capture_output=True)
        openssl("req", "-x509", "-newkey", "rsa:2048", "-nodes", "-subj", "/CN=fixture",
                "-days", "1", "-keyout", "ca.key", "-out", "ca.crt")
        for name, host in [("workflow-frontend", FRONTEND),
                           ("workflow-internode", "workflow-internode.lc-storage.svc"),
                           ("workflow-client", "workflow-probe")]:
            openssl("req", "-newkey", "rsa:2048", "-nodes", "-subj", "/CN="+host,
                    "-keyout", "tls.key", "-out", "req")
            Path(tmp, "ext").write_text("subjectAltName=DNS:"+host+"\n")
            openssl("x509", "-req", "-in", "req", "-CA", "ca.crt", "-CAkey", "ca.key",
                    "-CAcreateserial", "-days", "1", "-extfile", "ext", "-out", "tls.crt")
            apply(resource("Secret", name, type="kubernetes.io/tls",
                           stringData={f: Path(tmp, f).read_text() for f in ("tls.key", "tls.crt", "ca.crt")}))


def boundaries():
    dns = rule("to", "kube-system", {"k8s-app": "kube-dns"}, 53)
    dns["ports"].append(dict(port=53, protocol="UDP"))
    ports = [7233, 7234, 7235, 7239, 6933, 6934, 6935, 6939]
    network(NS, "workflows")
    frontend = {**SERVER, "app.kubernetes.io/component": "frontend"}
    apply(policy(NS, "workflow-persistence", PG, [], [rule("from", NS, SERVER, 5432)]),
          policy(NS, "workflow-server", SERVER,
                 [dns, rule("to", NS, PG, 5432), rule("to", NS, SERVER, *ports)],
                 [rule("from", NS, SERVER, *ports)]),
          policy(NS, "workflow-frontend", frontend, [], [rule("from", NS, WORKER, 7233)]),
          policy(NS, "workflow-probe", WORKER, [dns, rule("to", NS, frontend, 7233)]))


def database(objects):
    install("cnpg")
    boundaries()
    for role in ("temporal", "temporal_visibility"):
        apply(resource("Secret", role.replace("_", "-")+"-login", type="kubernetes.io/basic-auth",
                       stringData=dict(username=role, password=credential())))
    cluster, = [o for o in objects if o["kind"] == "Cluster"]
    # No external archive destination exists in the disposable local profile.
    cluster["spec"].pop("backup")
    apply(cluster)
    ready("workflows")
    wait_for("managed roles", lambda: sql(
        "select count(*) from pg_roles where rolname in ('temporal','temporal_visibility')",
        name="workflows") == "2")
    apply(*[o for o in objects if o["kind"] == "Database"])
    wait_for("workflow databases", lambda: sql(
        "select count(*) from pg_database where datname in ('temporal','temporal_visibility')",
        name="workflows") == "2")
    for db in ("temporal", "temporal_visibility"):
        sql(f"REVOKE CONNECT ON DATABASE {db} FROM PUBLIC; GRANT CONNECT ON DATABASE {db} TO {db}",
            name="workflows")


def job(objects, suffix):
    obj, = [o for o in objects if o["kind"] == "Job" and o["metadata"]["name"].endswith(suffix)]
    apply(obj)
    name = obj["metadata"]["name"]
    def complete():
        status = get(NS, "job", name).get("status", {})
        if status.get("failed", 0) > 3:
            raise RuntimeError(name)
        return status.get("succeeded") == 1
    wait_for(name, complete, 300)


def worker():
    apply(resource("ServiceAccount", "workflow-probe", automountServiceAccountToken=False))
    container = dict(name="worker", image="lc-platform:"+os.environ["REVISION"], imagePullPolicy="Never",
                     command=["lc-probe", "worker", "fixture"], env=[dict(name="LC_KIND", value="yes")],
                     resources=dict(requests=dict(cpu="50m", memory="64Mi"),
                                    limits=dict(cpu="500m", memory="256Mi")),
                     securityContext=dict(allowPrivilegeEscalation=False, readOnlyRootFilesystem=True,
                                          capabilities={"drop": ["ALL"]}),
                     volumeMounts=[dict(name="tls", mountPath="/tls", readOnly=True)])
    spec = dict(serviceAccountName="workflow-probe", automountServiceAccountToken=False,
                securityContext=dict(runAsNonRoot=True, runAsUser=10001, seccompProfile=dict(type="RuntimeDefault")),
                volumes=[dict(name="tls", secret=dict(secretName="workflow-client"))], containers=[container])
    apply(resource("Deployment", "workflow-probe", NS, "apps/v1", spec=dict(
        replicas=1, selector=dict(matchLabels=dict(WORKER, role="worker")), template=dict(metadata=dict(labels=dict(WORKER, role="worker")), spec=spec))))
    container["command"] = ["sleep", "1800"]
    apply(resource("Pod", "workflow-client", spec=spec) | {"metadata": dict(
        namespace=NS, name="workflow-client", labels={"component": "workflow-probe", "role": "client"})})


def run():
    owned()
    objects = list(render(Path(os.environ["RUNNER_TEMP"]) / "temporal.tgz", "local"))
    database(objects)
    certificates()
    apply(*[o for o in objects if o["kind"] in ("ServiceAccount", "ConfigMap", "Service")])
    job(objects, "schema")
    for db, expected in (("temporal", TEMPORAL["schema"]), ("temporal_visibility", TEMPORAL["visibility"])):
        version = sql("SELECT curr_version FROM schema_version", db, name="workflows")
        if version != expected:
            raise RuntimeError("unexpected schema version for "+db)
        print(db, "schema", version)
    deployments = [o for o in objects if o["kind"] == "Deployment"]
    apply(*deployments)

    def rollout(name):
        k("-n", NS, "rollout", "status", "deployment/"+name, "--timeout=240s")

    for obj in deployments:
        rollout(obj["metadata"]["name"])
    job(objects, "namespace")
    from platform_gitops import temporal
    temporal(objects)
    worker()
    rollout("workflow-probe")
    k("-n", NS, "wait", "pod/workflow-client", "--for=condition=Ready", "--timeout=90s")

    def probe(command):
        return k("-n", NS, "exec", "workflow-client", "--", "lc-probe", command, "fixture")

    probe("start")
    def waiting():
        try:
            probe("waiting")
            return True
        except subprocess.CalledProcessError:
            return False
    wait_for("first task", waiting)
    k("-n", NS, "scale", "deployment/workflow-probe", "--replicas=0")
    # Deployment status excludes terminating Pods, which may still be polling.
    wait_for("worker offline", lambda: not get(
        NS, "pods", "-l", "component=workflow-probe,role=worker")["items"])
    probe("resume")
    probe("offline")
    restart(NS, "workflows-1")
    for obj in deployments:
        name = obj["metadata"]["name"]
        k("-n", NS, "rollout", "restart", "deployment/"+name)
        rollout(name)
    k("-n", NS, "scale", "deployment/workflow-probe", "--replicas=1")
    rollout("workflow-probe")
    probe("verify")
    print("INF-C007 recovered and replayed across Worker, CNPG and Temporal restart")


if __name__ == "__main__":
    run()
