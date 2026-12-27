"""Adopt already bootstrapped runtime objects at the exact CI revision."""
from collections import defaultdict
import os
from pathlib import Path

import yaml

from foundation import ROOT, LOCK, application, inventory, sync, run
from streaming import apply, docs, get, k, owned, until

ARGO = "lc-gitops"
STORAGE = "lc-storage"
RESOURCES = {"Service": "services", "ConfigMap": "configmaps", "Deployment": "deployments",
             "StatefulSet": "statefulsets", "NetworkPolicy": "networkpolicies"}


def platform():
    sha = os.environ["REVISION"]
    overrides = dict(platformProbes=LOCK["platformProbes"], policyRevision=sha, credentialRevision=sha)
    objects = docs(run("helm", "template", "lc-platform", ROOT / "helm/platform",
                       "-f", ROOT / "environments/local/platform.yaml", "-f", "-",
                       data=yaml.safe_dump(overrides)))
    source = dict(path="infrastructure/helm/platform", helm=dict(
        valueFiles=["../../environments/local/platform.yaml"], valuesObject=overrides))
    return objects, source


def adopt(name, objects, source):
    owned()
    sha = os.environ["REVISION"]
    if run("git", "rev-parse", "HEAD") != sha:
        raise RuntimeError("unexpected checkout")
    expected = inventory(yaml.safe_dump_all(objects))
    rules = defaultdict(list)
    readers = set()
    kinds = set()
    for group, kind, namespace, resource in sorted(expected):
        if namespace not in (STORAGE, "lc-control") or kind not in RESOURCES:
            raise ValueError("unexpected GitOps resource")
        readers.add((group, RESOURCES[kind]))
        kinds.add((group, kind))
        rules[namespace].append(dict(apiGroups=[group], resources=[RESOURCES[kind]],
                                     resourceNames=[resource], verbs=["patch", "update"]))
    rbac = "rbac.authorization.k8s.io"
    subject = dict(kind="ServiceAccount", name="argocd-application-controller", namespace=ARGO)
    for ns, grants in [*rules.items(), (None, [
            dict(apiGroups=[group], resources=[plural], verbs=["get", "list", "watch"])
            for group, plural in sorted(readers)])]:
        role = "Role" if ns else "ClusterRole"
        meta = dict(name=name)
        if ns:
            meta["namespace"] = ns
        apply(dict(apiVersion=rbac + "/v1", kind=role, metadata=meta, rules=grants),
              dict(apiVersion=rbac + "/v1", kind=role+"Binding", metadata=meta,
                   subjects=[subject], roleRef=dict(apiGroup=rbac, kind=role, name=name)))
    app = yaml.safe_load(application(sha))
    app["metadata"]["name"] = name
    spec = app["spec"]
    spec["destination"]["namespace"] = STORAGE
    spec["project"] = name
    spec["source"] = dict(repoURL=spec["source"]["repoURL"], targetRevision=sha, **source)
    project = dict(apiVersion=app["apiVersion"], kind="AppProject", metadata=app["metadata"],
                   spec=dict(destinations=[dict(spec["destination"], namespace=ns) for ns in rules],
                             sourceRepos=[spec["source"]["repoURL"]],
                             namespaceResourceWhitelist=[dict(group=g, kind=t) for g, t in sorted(kinds)]))
    k("-n", ARGO, "rollout", "restart", "statefulset/argocd-application-controller")
    k("-n", ARGO, "rollout", "status", "statefulset/argocd-application-controller", "--timeout=120s")
    apply(project, app)
    until(lambda: get(ARGO, "application/"+name).get("status", {}).get("sync", {}).get("revision") == sha,
          "initial comparison "+name, 150)
    for attempt in (1, 2):
        sync(lambda *args: k("-n", ARGO, *args), sha, attempt, expected, name)


def temporal(objects):
    selected = [o for o in objects if o["kind"] in ("Deployment", "ConfigMap", "Service")]
    folder = "infrastructure/temporal/local"
    if docs((ROOT.parent / folder / "runtime.yaml").read_text()) != selected:
        raise RuntimeError("regenerate Temporal runtime from the locked chart")
    adopt("workflows", selected, dict(path=folder))
