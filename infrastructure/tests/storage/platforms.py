import hashlib
import json
import time
import yaml

from cluster import (ROOT, LOCKS, NS, apply, get, k, resource, run)
from streaming import api, rule, policy


def install(name):
    entry = LOCKS[name]
    version = entry["version"]
    url = (f"https://github.com/cloudnative-pg/cloudnative-pg/releases/download/v{version}/cnpg-{version}.yaml"
           if name == "cnpg" else
           f"https://raw.githubusercontent.com/Altinity/clickhouse-operator/release-{version}/deploy/operator/clickhouse-operator-install-bundle.yaml")
    path = ROOT.parent / ".tools" / (name + ".yaml")
    run("curl", "-fsSL", "--retry", "3", url, "-o", path)
    assert hashlib.sha256(path.read_bytes()).hexdigest() == entry["sha256"]
    objects = [o for o in yaml.load_all(path.read_text(), Loader=yaml.CSafeLoader) if o]
    crds = [o for o in objects if o["kind"] == "CustomResourceDefinition"]
    apply(*crds)
    k("wait", "--for=condition=Established", "--timeout=120s", *["crd/" + o["metadata"]["name"] for o in crds])
    if name == "altinity":
        from cluster import credential
        admin, = [o for o in objects if o["kind"] == "Secret"]
        admin["stringData"]["password"] = credential()
    deploy, = [o for o in objects if o["kind"] == "Deployment"]
    for c in deploy["spec"]["template"]["spec"]["containers"]:
        locked = entry["exporter" if "metrics-exporter" in c["image"] else "image"]
        assert locked.split("@")[0] == c["image"]
        c["image"] = locked
    apply(*[o for o in objects if o not in crds])
    meta = deploy["metadata"]
    k("-n", meta["namespace"], "rollout", "status", "deployment/" + meta["name"], "--timeout=180s")


def render(env, **extra):
    chart = ROOT / "helm/storage"
    assert yaml.safe_load((chart / "Chart.yaml").read_text())["version"] == LOCKS["chart"]
    values = ["-f", ROOT / "environments" / env / "storage.yaml", "-f", "-"]
    data = json.dumps({"storage": LOCKS, **extra})
    run("helm", "lint", "--strict", chart, *values, data=data)
    return list(yaml.safe_load_all(run("helm", "template", "storage", chart, *values, data=data)))


def wait_for(description, check, timeout=180):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if check():
            return
        time.sleep(4)
    raise RuntimeError(description)


def network(zone, cluster, pools=False):
    labels = {"cnpg.io/cluster": cluster}
    obj = {"lifechronicle.io/sa": "lc-objects"}
    ingress = [rule("from", "cnpg-system", {"app.kubernetes.io/name": "cloudnative-pg"}, 8000),
               rule("from", zone, labels, 5432, 8000)]
    if pools:
        clients = (("ack-pool", "lc-ingestion", "lc-streaming"),
                   ("control-pool", "lc-control-api", "lc-control"))
        for name, user, source in clients:
            pool = {"cnpg.io/poolerName": name}
            app = {"lifechronicle.io/sa": user}
            apply(policy(zone, name, pool, [*api(), rule("to", zone, labels, 5432)],
                         [rule("from", source, app, 5432)]),
                  policy(source, name, app, [rule("to", zone, pool, 5432)]))
            ingress.append(rule("from", zone, pool, 5432))
    if cluster == "catalog" and zone == NS:
        for account in ("lc-lake-sink", "lc-cold-query"):
            client = {"lifechronicle.io/sa": account}
            ingress.append(rule("from", "lc-processing", client, 5432))
            apply(policy("lc-processing", "catalog-" + account, client, [rule("to", zone, labels, 5432)]))
    apply(policy(zone, cluster, labels, [*api(), rule("to", zone, labels, 5432, 8000),
                                        rule("to", NS, obj, 9000)], ingress),
          policy(NS, "backup-" + cluster + "-" + zone, obj, [], [rule("from", zone, labels, 9000)]))


def restart(zone, name):
    old = get(zone, "pod", name)["metadata"]["uid"]
    k("-n", zone, "delete", "pod", name)
    wait_for(name, lambda: any(p["metadata"]["name"] == name and p["metadata"]["uid"] != old and
             any(c["type"] == "Ready" and c["status"] == "True" for c in p["status"].get("conditions", []))
             for p in get(zone, "pods")["items"]))


def gitops(component):
    from stream_gitops import adopt
    group = {"hot": "clickhouse.altinity.com", "ledger": "postgresql.cnpg.io"}[component]
    objects = [o for o in render("local") if o["apiVersion"].split("/")[0] == group]
    adopt("lc-storage-" + component, NS, objects, "storage", dict(component=component, storage=LOCKS))
