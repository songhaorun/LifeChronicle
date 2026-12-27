"""Owned kind only. Exercise authenticated clients, loss of ISR and disk recovery."""
import base64
import json
from pathlib import Path
import subprocess
import sys

from kafka_acl import CLIENTS, namespace, probe
from streaming import (ROOT, STATE, STREAM, PROCESS, apply, api, policy,
                       image, get, k, owned, until, wait, run)
from foundation import download

from payload import fixture

HERE = Path(__file__).parent


def obj(kind, name, ns, version="v1", **data):
    return dict(apiVersion=version, kind=kind, metadata=dict(name=name, namespace=ns), **data)


def store(ns, clients):
    # Reuse the pinned R1-02 controller with namespace-only RBAC and a bound token.
    reader = "events-reader"
    group = "rbac.authorization.k8s.io"
    role = "events-reader-" + ns
    apply(obj("ServiceAccount", reader, ns, automountServiceAccountToken=False),
          obj("Role", role, STREAM, group + "/v1",
              rules=[dict(apiGroups=[""], resources=["secrets"], verbs=["get"],
                          resourceNames=clients + ["events-cluster-ca-cert"])]),
          obj("RoleBinding", role, STREAM, group + "/v1",
              roleRef=dict(apiGroup=group, kind="Role", name=role),
              subjects=[dict(kind="ServiceAccount", name=reader, namespace=ns)]))
    names = ["serviceaccount/external-secrets", "role/external-secrets-controller",
             "rolebinding/external-secrets-controller", "deployment/external-secrets"]
    apply(policy(ns, "events-eso", {"lifechronicle.io/sa": "external-secrets"}, api()))
    for name in names:
        source = get("lc-edge", name)
        clone = obj(source["kind"], source["metadata"]["name"], ns, source["apiVersion"])
        for key in ("rules", "subjects", "roleRef", "spec"):
            if key in source:
                clone[key] = json.loads(json.dumps(source[key]).replace("lc-edge", ns)
                                        .replace("lc-source-reader", reader))
        apply(clone)
    wait(ns, "deployment/external-secrets", "Available")
    provider = dict(remoteNamespace=STREAM, server=dict(url="https://kubernetes.default.svc",
                    caProvider=dict(type="ConfigMap", name="kube-root-ca.crt", key="ca.crt")),
                    auth=dict(serviceAccount=dict(name=reader)))
    apply(obj("SecretStore", "events", ns, "external-secrets.io/v1",
              spec=dict(provider=dict(kubernetes=provider))))
    wait(ns, "secretstore/events")
    for sa in clients:
        refs = [dict(secretKey=key, remoteRef=dict(key=source, property=key))
                for key, source in [("user.crt", sa), ("user.key", sa), ("ca.crt", "events-cluster-ca-cert")]]
        apply(obj("ExternalSecret", sa, ns, "external-secrets.io/v1",
                  spec=dict(refreshInterval="30s", secretStoreRef=dict(name="events", kind="SecretStore"),
                            target=dict(name=sa + "-tls", creationPolicy="Owner"), data=refs)))
        wait(ns, "externalsecret/" + sa)


def clients():
    jar = STATE / "kafka.jar"
    from streaming import VERS
    version = VERS["kafka"]["version"]
    download("kafkaClient", f"https://repo.maven.apache.org/maven2/org/apache/kafka/kafka-clients/{version}/kafka-clients-{version}.jar", jar)
    run("javac", "--release", "17", "-cp", jar, "-d", STATE, HERE / "KafkaProbe.java")
    data = fixture()
    del data["raw"]
    data["KafkaProbe.class"] = (STATE / "KafkaProbe.class").read_bytes()
    for ns in (STREAM, PROCESS):
        targets = [sa for sa in CLIENTS if namespace(sa) == ns]
        store(ns, targets)
        apply(obj("ConfigMap", "probe", ns, binaryData={key: base64.b64encode(v).decode() for key,v in data.items()}))
        for sa in targets:
            spec = dict(serviceAccountName=sa, automountServiceAccountToken=False,
                        securityContext=dict(runAsNonRoot=True, runAsUser=1001, seccompProfile=dict(type="RuntimeDefault")),
                        volumes=[dict(name="auth", secret=dict(secretName=sa + "-tls")),
                                 dict(name="probe", configMap=dict(name="probe"))],
                        containers=[dict(name="client", image=image("kafka"), command=["sleep", "3600"],
                                         securityContext=dict(allowPrivilegeEscalation=False, capabilities=dict(drop=["ALL"])),
                                         volumeMounts=[dict(name=n, mountPath="/" + n, readOnly=True) for n in ("auth", "probe")])])
            pod = obj("Pod", sa, ns, spec=spec)
            pod["metadata"]["labels"] = {"lifechronicle.io/sa": sa}
            apply(pod)
            wait(ns, "pod/" + sa)


def brokers():
    return {int(p["metadata"]["name"].split("-")[-1]): p["metadata"]["name"]
            for p in get(STREAM, "pods", "-l", "lifechronicle.io/kraft=broker")["items"]}


def isr(count):
    def describe():
        try:
            leader, size = map(int, probe("lc-ingestion", "isr").split(":"))
            if size == count and leader >= 0:
                return (leader, size)
        except subprocess.CalledProcessError:
            return None
    return until(describe, f"ISR={count}")[0]


def collector_response(result):
    """Synthetic ingress boundary. Only a committed offset permits success."""
    prefix, _, detail = result.partition(":")
    if prefix == "ack" and detail.isascii() and detail.isdigit():
        return 200, int(detail)
    return 503, None


def durability():
    leader = isr(3)
    event = fixture()["raw"]
    ack = probe("lc-ingestion", "produce-registered", value=event)
    code, offset = collector_response(ack)
    if code != 200:
        raise RuntimeError("missing durable ACK")
    name = brokers()[leader]
    old = get(STREAM, "pod/" + name)["metadata"]["uid"]
    k("-n", STREAM, "delete", "pod", name, "--timeout=120s")
    until(lambda: name in brokers().values() and get(STREAM, "pod/" + name)["metadata"]["uid"] != old, "replacement")
    wait(STREAM, "pod/" + name)
    leader = isr(3)
    if probe("lc-flink", "verify", offset, event) != "allow":
        raise RuntimeError("record lost after broker restart")
    print("INF-C005 acknowledged record verified after broker replacement")
    from cache_recovery import verify
    def confirmed_event():
        if probe("lc-flink", "verify", offset, event) != "allow":
            raise RuntimeError("acknowledged event unavailable")
        return [offset, str(event)]
    verify(confirmed_event)
    # Pause only the pool reconciler. Three separate controllers keep metadata available.
    co = "deployment/strimzi-cluster-operator"
    k("-n", STREAM, "scale", co, "--replicas=0")
    try:
        until(lambda: not get(STREAM, "pods", "-l", "name=strimzi-cluster-operator")["items"], "pause")
        followers = [name for node, name in brokers().items() if node != leader]
        if len(followers) != 2:
            raise RuntimeError("expected two followers")
        k("-n", STREAM, "delete", "pod", *followers, "--timeout=120s")
        isr(1)
        result = probe("lc-ingestion", "produce-registered")
        if collector_response(result) != (503, None):
            raise RuntimeError("false success with insufficient ISR")
        if result not in ("NO_ACK:NotEnoughReplicasException", "NO_ACK:NotEnoughReplicasAfterAppendException"):
            raise RuntimeError("missing native replication failure evidence")
        isr(1)
        print("INF-C014 leader available, ISR=1, collector success withheld", result)
    finally:
        k("-n", STREAM, "scale", co, "--replicas=1")
    isr(3)
    if collector_response(probe("lc-ingestion", "produce-registered"))[0] != 200:
        raise RuntimeError("production did not recover")


if __name__ == "__main__":
    owned()
    clients()
    acl = subprocess.run([sys.executable, HERE.parent / "acl.py", "--stage", "R1-03",
                          "--adapter", HERE / "kafka_acl.py"])
    durability()
    for sa in CLIENTS:
        if probe(sa, "inspect") != "allow":
            raise RuntimeError("authorized operations or replication mismatch for " + sa)
        print(sa, "all registered topic grants and partitions verified")
    acl.check_returncode()
