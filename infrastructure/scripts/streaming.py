"""Render locked streaming operators and install only on an owned CI kind cluster."""
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time

import yaml

from foundation import ROOT, LOCK, run, bootstrap_egress

VERS = LOCK["streaming"]
STATE = ROOT.parent / ".tools" / "streaming"
CHART = ROOT / "helm/streaming"
STREAM = "lc-streaming"
PROCESS = "lc-processing"


def image(key):
    return VERS[key]["image"]


def docs(raw):
    return [o for o in yaml.load_all(raw, Loader=yaml.CSafeLoader) if o]


def render(env):
    args = ["-f", ROOT / "environments" / env / "streaming.yaml", "-f", "-"]
    values = json.dumps({"streaming": VERS})
    run("helm", "lint", "--strict", CHART, *args, data=values)
    return docs(run("helm", "template", "events", CHART, *args, data=values))


def operator(key):
    kafka = key == "strimzi"
    version = VERS[key]["version"]
    url = (f"https://github.com/strimzi/strimzi-kafka-operator/releases/download/{version}/strimzi-kafka-operator-helm-3-chart-{version}.tgz"
           if kafka else f"https://codeload.github.com/apache/flink-kubernetes-operator/tar.gz/refs/tags/release-{version}")
    STATE.mkdir(exist_ok=True, parents=True)
    path = STATE / (key + ".tgz")
    if not path.exists() or hashlib.sha256(path.read_bytes()).hexdigest() != VERS[key]["sha256"]:
        run("curl", "-fsSL", "--retry", "3", url, "-o", path)
    if hashlib.sha256(path.read_bytes()).hexdigest() != VERS[key]["sha256"]:
        raise ValueError("operator checksum " + key)
    if not kafka:
        folder = f"flink-kubernetes-operator-release-{version}/helm/flink-kubernetes-operator"
        run("tar", "xzf", path, "-C", STATE, folder)
        path = STATE / folder
    if yaml.safe_load(run("helm", "show", "chart", path))["version"] != version:
        raise ValueError("chart version")
    ns, name = (STREAM, "strimzi") if kafka else (PROCESS, "flink")
    objects = docs(run("helm", "template", name, path, "-n", ns, "--include-crds",
                       "--kube-version", LOCK["kubectl"], "-f", ROOT / "operators" / (name + ".yaml")))
    for obj in objects:
        if obj["kind"] == "CustomResourceDefinition":
            storage = [v["name"] for v in obj["spec"]["versions"] if v["storage"] and v["served"]]
            if storage != [VERS[key]["crds"]]:
                raise ValueError(obj["metadata"]["name"])
        if obj["kind"] != "Deployment":
            continue
        template = obj["spec"]["template"]
        spec = template["spec"]
        template["metadata"]["labels"]["lifechronicle.io/sa"] = spec["serviceAccountName"]
        container, = spec["containers"]
        container["image"] = image(key)
        if kafka:
            env = container["env"]
            for e in env[:]:
                if "quay.io/" not in e.get("value", ""):
                    continue
                value = e["value"]
                if "strimzi/operator:" in value:
                    e["value"] = image(key)
                elif "strimzi/kafka:" in value:
                    if "=" in value:
                        table = dict(VERS["kafka"]["compatibility"])
                        table[VERS["kafka"]["version"]] = image("kafka")
                        if set(table) != {line.split("=")[0] for line in value.split()}:
                            raise ValueError("missing Strimzi image mapping")
                        e["value"] = "\n".join(f"{v}={ref}" for v, ref in table.items())
                    else:
                        e["value"] = image("kafka")
                else:
                    env.remove(e)
    return objects


def k(*args, data=None):
    return run("kubectl", "--context", "kind-" + os.environ["CLUSTER"], *args, data=data)


def get(ns, kind, *args):
    return json.loads(k("-n", ns, "get", kind, *args, "-o", "json"))


def apply(*objects):
    k("apply", "--server-side", "-f", "-", data=json.dumps({"kind": "List", "apiVersion": "v1", "items": objects}))


def wait(ns, resource, condition="Ready", timeout=300):
    print(k("-n", ns, "wait", "--for=condition=" + condition, resource, f"--timeout={timeout}s"), flush=True)


def until(fn, label, seconds=240):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        value = fn()
        if value:
            return value
        time.sleep(4)
    raise TimeoutError(label)


def owned():
    name = "lc-r1-" + os.environ["GITHUB_RUN_ID"] + "-" + os.environ["GITHUB_RUN_ATTEMPT"]
    if (os.environ["GITHUB_ACTIONS"] != "true" or os.environ["OWNED"] != "true"
            or name != os.environ["CLUSTER"] or k("config", "current-context") != "kind-" + name):
        raise RuntimeError("dedicated CI cluster required")


def policy(ns, name, labels, outgoing, incoming=()):
    spec = {"podSelector": {"matchLabels": labels}, "policyTypes": ["Egress"], "egress": outgoing}
    if incoming:
        spec["policyTypes"].append("Ingress")
        spec["ingress"] = incoming
    return {"apiVersion": "networking.k8s.io/v1", "kind": "NetworkPolicy",
            "metadata": {"name": name, "namespace": ns}, "spec": spec}


def rule(direction, ns, labels, *ports):
    return {direction: [{"namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": ns}},
                         "podSelector": {"matchLabels": labels}}],
            "ports": [{"port": p, "protocol": "TCP"} for p in ports]}


def api():
    rules = get("lc-control", "networkpolicy/api-cert-manager")["spec"]["egress"]
    return rules


def install(key):
    objects = operator(key)
    crds = [o for o in objects if o["kind"] == "CustomResourceDefinition"]
    apply(*crds)
    k("wait", "--for=condition=Established", "--timeout=120s", *["crd/" + o["metadata"]["name"] for o in crds])
    deploy, = [o for o in objects if o["kind"] == "Deployment"]
    ns = deploy["metadata"]["namespace"]
    sa = deploy["spec"]["template"]["spec"]["serviceAccountName"]
    rules = api()
    if key == "strimzi":
        rules.append(rule("to", STREAM, {"strimzi.io/name": "events-kafka"}, 9090, 9091))
    else:
        rules.append(rule("to", PROCESS, {"component": "jobmanager", "app": "proof"}, 8081))
    apply(policy(ns, "api-" + sa, {"lifechronicle.io/sa": sa}, rules))
    apply(*(o for o in objects if o not in crds))
    wait(ns, "deployment/" + deploy["metadata"]["name"], "Available", 120)


def kafka():
    install("strimzi")
    internal = {"strimzi.io/name": "events-kafka"}
    entity = {"strimzi.io/name": "events-entity-operator"}
    operator_peer = {"lifechronicle.io/sa": "strimzi-cluster-operator"}
    inbound = [rule("from", STREAM, internal, 9090, 9091),
               rule("from", STREAM, entity, 9091), rule("from", STREAM, operator_peer, 9090, 9091)]
    apply(policy(STREAM, "events-internal", internal,
                 [api()[0], rule("to", STREAM, internal, 9090, 9091)], inbound),
          policy(STREAM, "events-admin", entity, [*api(), rule("to", STREAM, internal, 9091)]))
    matrix = yaml.safe_load((ROOT / "helm/lifechronicle/matrix.yaml").read_text())
    for sa in yaml.safe_load((CHART / "clients.yaml").read_text()):
        ns = "lc-" + matrix[sa]["zone"]
        label = {"lifechronicle.io/sa": sa}
        apply(policy(ns, "events-" + sa, label, [rule("to", STREAM, internal, 9093)]),
              policy(STREAM, "accept-" + sa, internal, [], [rule("from", ns, label, 9093)]))
    objects = render("local")
    apply(*(o for o in objects if o["kind"] == "KafkaNodePool"))
    apply(*(o for o in objects if o["kind"] == "Kafka"))
    wait(STREAM, "kafka/events", timeout=300)
    apply(*(o for o in objects if o["kind"] in ("KafkaTopic", "KafkaUser")))
    for kind in ("kafkatopics", "kafkausers"):
        print(k("-n", STREAM, "wait", "--for=condition=Ready", "--timeout=180s", kind, "--all"))


if __name__ == "__main__":
    if sys.argv[1:] == ["check"]:
        for env in ("local", "development", "staging", "production"):
            print(env, len(render(env)))
        for key in ("strimzi", "flinkOperator"):
            print(key, len(operator(key)))
    elif sys.argv[1:] == ["kafka"]:
        owned()
        kafka()
    else:
        raise SystemExit("usage: streaming.py check|kafka")
