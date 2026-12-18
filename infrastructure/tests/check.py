"""Offline invariants for the R1-01 release."""
from pathlib import Path
import re
import sys

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from foundation import CHART, LOCK, application, render, run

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
    assert len(docs) == 20
    namespaces = {d["metadata"]["name"]: d for d in docs if d["kind"] == "Namespace"}
    policies = {d["metadata"]["namespace"]: d for d in docs if d["kind"] == "NetworkPolicy"}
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
assert not chart.get("dependencies") and not LOCK["operators"]
assert LOCK["charts"] == {chart["name"]: chart["version"]}
for version in [chart["version"], *(LOCK[k] for k in ("kind", "kubectl", "helm", "argocd"))]:
    assert re.fullmatch(r"\d+\.\d+\.\d+", version)
assert set(LOCK["images"]) == {"argocd", "node", "redis"}
for image in LOCK["images"].values():
    assert re.fullmatch(r"[\w./-]+:v?\d+\.\d+\.\d+(-alpine)?@sha256:[0-9a-f]{64}", image)
assert LOCK["images"]["node"].startswith("kindest/node:v" + LOCK["kubectl"] + "@")
assert LOCK["images"]["argocd"].startswith("quay.io/argoproj/argocd:v" + LOCK["argocd"] + "@")
sha = run("git", "rev-parse", "HEAD")
assert yaml.safe_load(application(sha))["spec"]["source"]["targetRevision"] == sha
print("INF-C002 locks OK")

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
    {"group": "networking.k8s.io", "kind": "NetworkPolicy"}]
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
