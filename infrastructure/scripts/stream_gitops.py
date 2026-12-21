"""Adopt prebootstrapped CRs without granting cluster-wide write permissions."""
import json
import os

import yaml

from foundation import application, inventory, sync
from streaming import STREAM, PROCESS, VERS, apply, get, k, render, until

MANAGEMENT = "lc-gitops"


def reconcile(component):
    name = "lc-" + component + "-platform"
    ns = STREAM if component == "kafka" else PROCESS
    objects = [o for o in render("local") if o["metadata"]["namespace"] == ns]
    adopt(name, ns, objects, "streaming", dict(component=component, streaming=VERS))


def adopt(name, ns, objects, chart, values):
    sha = os.environ["REVISION"]
    assert len({o["apiVersion"].split("/")[0] for o in objects}) == 1
    assert all(o["metadata"]["namespace"] == ns for o in objects)
    group = "rbac.authorization.k8s.io"
    api_group = objects[0]["apiVersion"].split("/")[0]
    kinds = sorted({o["kind"] for o in objects})
    resources = [kind.lower() + "s" for kind in kinds]
    subject = dict(kind="ServiceAccount", name="argocd-application-controller", namespace=MANAGEMENT)
    rules = [dict(apiGroups=[api_group], resources=[kind.lower() + "s"], verbs=["patch", "update"],
                  resourceNames=[o["metadata"]["name"] for o in objects if o["kind"] == kind])
             for kind in kinds]
    for kind, meta, grants in [
        ("ClusterRole", dict(name=name), [dict(apiGroups=[api_group], resources=resources,
                                               verbs=["get", "list", "watch"])]),
        ("Role", dict(name=name, namespace=ns), rules),
    ]:
        apply(dict(apiVersion=group + "/v1", kind=kind, metadata=meta, rules=grants),
              dict(apiVersion=group + "/v1", kind=kind + "Binding", metadata=meta, subjects=[subject],
                   roleRef=dict(apiGroup=group, kind=kind, name=name)))
    app = yaml.safe_load(application(sha))
    app["metadata"]["name"] = name
    spec = app["spec"]
    spec["project"] = name
    spec["destination"]["namespace"] = ns
    spec["source"].update(path="infrastructure/helm/" + chart,
                          helm=dict(valueFiles=[f"../../environments/local/{chart}.yaml"],
                                    valuesObject=values))
    project = dict(apiVersion=app["apiVersion"], kind="AppProject", metadata=app["metadata"],
                   spec=dict(destinations=[spec["destination"]], sourceRepos=[spec["source"]["repoURL"]],
                             namespaceResourceWhitelist=[dict(group=api_group, kind=kind) for kind in kinds]))
    # Reinitialize discovery after adding new CRDs to a running Core installation.
    k("-n", MANAGEMENT, "rollout", "restart", "statefulset/argocd-application-controller")
    k("-n", MANAGEMENT, "rollout", "status", "statefulset/argocd-application-controller", "--timeout=120s")
    apply(project, app)
    until(lambda: get(MANAGEMENT, "application/" + name).get("status", {}).get("sync", {}).get("revision") == sha,
          "GitOps comparison", 120)

    def argo(*args):
        return k("-n", MANAGEMENT, *args)

    for attempt in (1, 2):
        sync(argo, sha, attempt, inventory(yaml.safe_dump_all(objects)), name)


if __name__ == "__main__":
    from streaming import owned
    import sys
    owned()
    reconcile(sys.argv[1])
