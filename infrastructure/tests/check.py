"""Offline invariants for the R1-01 release."""
from pathlib import Path
import re
import sys

import yaml
import matrix

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from foundation import CHART, LOCK, inventory, converged, application, bootstrap_egress, render, run

if not __debug__:
    raise RuntimeError("assertions required")

zones = set("edge control streaming processing storage private-api public-api plugins observability gitops".split())
profiles = {"local": ("kind", "ephemeral", "single"),
            "development": ("k3s", "persistent", "single"),
            "staging": ("kubernetes", "persistent", "ha"),
            "production": ("kubernetes", "persistent", "ha")}
for env, profile in profiles.items():
    manifest = render(env)
    docs = list(yaml.safe_load_all(manifest))
    matrix.check(CHART, docs, zones)
    expected = inventory(manifest)
    rows = [dict(group=g, kind=k, namespace=n, name=m, status="Synced")
            for g, k, n, m in expected]
    assert converged(rows, expected)
    assert not converged(rows[:-1], expected)
    assert not converged(rows + rows[:1], expected)
    assert not converged([*rows[:-1], rows[0]], expected)
    rows[0]["status"] = "OutOfSync"
    assert not converged(rows, expected)
    namespaces = {d["metadata"]["name"]: d for d in docs if d["kind"] == "Namespace"}
    policies = {d["metadata"]["namespace"]: d for d in docs if d["kind"] == "NetworkPolicy" and d["metadata"]["name"] == "default-deny"}
    assert set(namespaces) == set(policies) == {"lc-" + z for z in zones}
    for name, ns in namespaces.items():
        labels = ns["metadata"]["labels"]
        assert tuple(labels["lifechronicle.io/" + key] for key in
                     ("environment", "distribution", "storage", "topology")) == (env, *profile)
        policy = policies[name]
        assert policy["spec"] == {"podSelector": {}, "policyTypes": ["Ingress", "Egress"]}
        for obj, wave in [(ns, "-20"), (policy, "-10")]:
            assert obj["metadata"]["annotations"]["argocd.argoproj.io/sync-wave"] == wave
    print("INF-C001", env, "lint/schema/render OK")

chart = yaml.safe_load((CHART / "Chart.yaml").read_text())
assert not chart.get("dependencies") and set(LOCK["operators"]) == {"cert-manager", "external-secrets"}
assert LOCK["charts"] == {chart["name"]: chart["version"], **LOCK["operators"]}
for version in [*LOCK["charts"].values(), *(LOCK[k] for k in ("kind", "kubectl", "helm", "argocd"))]:
    assert re.fullmatch(r"\d+\.\d+\.\d+", version)
assert set(LOCK["images"]) == {"argocd", "node", "redis", "probe", "controller", "webhook",
                               "cainjector", "acmesolver", "external-secrets"}
for image in LOCK["images"].values():
    assert re.fullmatch(r"[\w./-]+:v?\d+\.\d+\.\d+(-alpine)?@sha256:[0-9a-f]{64}", image)
assert LOCK["images"]["node"].startswith("kindest/node:v" + LOCK["kubectl"] + "@")
assert LOCK["images"]["argocd"].startswith("quay.io/argoproj/argocd:v" + LOCK["argocd"] + "@")
sha = run("git", "rev-parse", "HEAD")
assert yaml.safe_load(application(sha))["spec"]["source"]["targetRevision"] == sha
print("INF-C002 locks OK")

api = [("10.96.0.1", 443), ("172.18.0.2", 6443)]
git = ["140.82.112.0/20", "0.0.0.0/0", "10.0.0.0/8"]
policies = list(bootstrap_egress(api, git))
assert len(policies) == 4
for policy in policies:
    assert policy["metadata"]["namespace"] == "lc-gitops"
    spec = policy["spec"]
    component = spec["podSelector"]["matchLabels"]["app.kubernetes.io/name"]
    assert spec["policyTypes"] == ["Egress"]
    cidrs = {peer["ipBlock"]["cidr"] for rule in spec["egress"]
             for peer in rule["to"] if "ipBlock" in peer}
    assert cidrs == ({"140.82.112.0/20"} if component == "argocd-repo-server"
                     else {"10.96.0.1/32", "172.18.0.2/32"})
    assert all(rule["to"] and rule["ports"] for rule in spec["egress"])
    assert {p["protocol"] for rule in spec["egress"] for p in rule["ports"]
            if p["port"] == 53} == {"UDP", "TCP"}

# A moving ref or malformed hash must never reach the cluster.
for bad in ("main", "HEAD", "a" * 39, "0" * 40 + "\n"):
    try:
        application(bad)
    except ValueError:
        continue
    raise AssertionError("floating revision accepted")

project = yaml.safe_load((CHART.parents[1] / "bootstrap/argocd/project.yaml").read_text())
spec = yaml.safe_load(application(sha))["spec"]
assert spec["project"] == project["metadata"]["name"]
assert project["spec"]["sourceRepos"] == [spec["source"]["repoURL"]]
assert project["spec"]["clusterResourceWhitelist"] == [{"group": "", "kind": "Namespace"}]
assert project["spec"]["namespaceResourceWhitelist"] == [
    {"group": "networking.k8s.io", "kind": "NetworkPolicy"}, {"group": "", "kind": "ServiceAccount"}]
assert LOCK["kubernetes"]["minimum"] == LOCK["kubectl"] == LOCK["kubernetes"]["maximum"]
assert set(LOCK["formatMajors"]) == set("postgresql kafka flink clickhouse iceberg temporal".split())
assert all(type(n) is int and n > 0 for n in LOCK["formatMajors"].values())
assert all(re.fullmatch("[a-f0-9]{64}", digest) for digest in LOCK["sha256"].values())

from diagnostics import redact

sample = ('server.secretkey is missing\nhttps://user:fake@host/path?token=demo '
          'Bearer synthetic password="hide me" {"api_key":"test-value"} ::error:: ' + 'x ' * 500)
safe = redact(sample)
assert len(safe) <= 400 and safe.startswith("server.secretkey is missing")
assert not any(value in safe for value in ["fake", "demo", "synthetic", "hide", "test-value", "::", "\n"])

import acl
import privacy

privacy.tracked()
assert privacy.sensitive(b"password=" + b"Z" * 32)
assert privacy.sensitive(b"kind: " + b"Secret\n")
assert privacy.sensitive(b"ghp_" + b"1" * 36)
cases = list(acl.cases())
assert len(cases) == len(set(cases))
assert {case[2] for case in cases} == set(acl.BOUNDARIES)
assert ("E10-01", "lc-public-api", "lc-snapshot-read", "publish", "deny") in cases
assert ("R1-04", "lc-cold-query", "lc-objects", "put", "deny") in cases
print(len(cases), "native ACL cases defined (not executed)")
