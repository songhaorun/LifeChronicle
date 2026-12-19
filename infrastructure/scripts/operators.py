"""Digest-checked local controllers with namespace-scoped issuers and stores."""
import yaml

NAMESPACES = {"cert-manager": "lc-control", "external-secrets": "lc-edge"}


def narrow(obj):
    name = obj["metadata"]["name"]
    kind = obj["kind"]
    if kind in ("ClusterRole", "ClusterRoleBinding"):
        if name in ("cert-manager-controller-issuers", "cert-manager-controller-certificates"):
            obj["kind"] = kind.removeprefix("Cluster")
            obj["metadata"]["namespace"] = "lc-control"
            if "roleRef" in obj:
                obj["roleRef"]["kind"] = "Role"
            else:
                obj["rules"] = [r for r in obj["rules"] if "orders" not in r["resources"]]
                if name == "cert-manager-controller-certificates":
                    # The upstream ingress-shim role also supplies the request lifecycle.
                    obj["rules"].append({"apiGroups": ["cert-manager.io"],
                                         "resources": ["certificaterequests"],
                                         "verbs": ["create", "delete"]})
        elif name == "cert-manager-cainjector":
            if kind == "ClusterRole":
                obj["rules"] = [
                    {"apiGroups": ["admissionregistration.k8s.io"],
                     "resources": ["mutatingwebhookconfigurations", "validatingwebhookconfigurations"],
                     "verbs": verbs, **extra}
                    for verbs, extra in [(["get", "list", "watch"], {}),
                                         (["update", "patch"], {"resourceNames": ["cert-manager-webhook"]})]]
        elif name == "cert-manager-controller-approve:cert-manager-io" and kind == "ClusterRole":
            obj["rules"][0]["resourceNames"] = ["issuers.cert-manager.io/lc-control.lc-self",
                                                "issuers.cert-manager.io/lc-control.lc-local"]
        elif name not in ("cert-manager-controller-approve:cert-manager-io",
                          "cert-manager-webhook:subjectaccessreviews"):
            return False
    if kind == "Role" and name == "external-secrets-controller":
        for rule in obj["rules"]:
            if "serviceaccounts/token" in rule["resources"]:
                rule["resourceNames"] = ["lc-source-reader"]
    return name not in ("external-secrets-view", "external-secrets-edit")


def render(directory, root, lock, run, download):
    version = lock["charts"]["external-secrets"]
    urls = {
        "cert-manager": "https://quay.io/v2/jetstack/charts/cert-manager/blobs/sha256:" + lock["sha256"]["cert-manager"],
        "external-secrets": f"https://github.com/external-secrets/external-secrets/releases/download/helm-chart-{version}/external-secrets-{version}.tgz",
    }
    result = []
    for release, ns in NAMESPACES.items():
        chart = directory / (release + ".tgz")
        download(release, urls[release], chart)
        meta = yaml.safe_load(run("helm", "show", "chart", chart))
        if (meta["name"] != release or meta["version"].lstrip("v") != lock["charts"][release]
                or meta["appVersion"] != "v" + lock["operators"][release]):
            raise ValueError("operator version mismatch")
        values = root / "operators" / (release + ".yaml")
        raw = run("helm", "template", release, chart, "-n", ns, "-f", values,
                  "--kube-version", lock["kubectl"])
        keys = ["controller", "cainjector", "webhook", "acmesolver"] if release == "cert-manager" else [release]
        for key in keys:
            image = lock["images"][key]
            original = image.split("@")[0]
            if raw.count(original) != 1:
                raise ValueError("unexpected operator image " + key)
            raw = raw.replace(original, image)
        for obj in yaml.load_all(raw, Loader=yaml.CSafeLoader):
            name = obj["metadata"]["name"]
            if obj["kind"] == "CustomResourceDefinition":
                if name not in lock["crds"] and name.endswith(".generators.external-secrets.io"):
                    continue
                storage = [v["name"] for v in obj["spec"]["versions"] if v["storage"] and v["served"]]
                if storage != [lock["crds"][name]]:
                    raise ValueError(name)
            if obj["kind"] == "Deployment":
                template = obj["spec"]["template"]
                spec = template["spec"]
                template["metadata"]["labels"]["lifechronicle.io/sa"] = spec["serviceAccountName"]
                for container in spec["containers"] + spec.get("initContainers", []):
                    if container["image"] not in lock["images"].values():
                        raise ValueError(name)
            if narrow(obj):
                result.append(obj)
    crds = {o["metadata"]["name"] for o in result if o["kind"] == "CustomResourceDefinition"}
    if crds != {n for n in lock["crds"] if not n.endswith(".argoproj.io")}:
        raise ValueError("unexpected CRDs")
    return result


def policy(obj, api):
    meta = obj["metadata"]
    sa = obj["spec"]["template"]["spec"]["serviceAccountName"]
    spec = {"podSelector": {"matchLabels": {"lifechronicle.io/sa": sa}},
            "policyTypes": ["Egress"], "egress": api}
    if sa == "cert-manager-webhook":
        spec["policyTypes"].append("Ingress")
        spec["ingress"] = [{"from": [{"ipBlock": {"cidr": ip + "/32"}} for ip, port in api_ips(api)
                                     if port == 6443], "ports": [{"protocol": "TCP", "port": 10250}]}]
        if not spec["ingress"][0]["from"]:
            raise ValueError("missing webhook source")
    return {"apiVersion": "networking.k8s.io/v1", "kind": "NetworkPolicy",
            "metadata": {"name": "api-" + sa, "namespace": meta["namespace"]}, "spec": spec}


def api_ips(rules):
    for rule in rules:
        for peer in rule["to"]:
            if "ipBlock" in peer:
                yield peer["ipBlock"]["cidr"].split("/")[0], rule["ports"][0]["port"]


def install(objects, api, k, apply, root):
    crds = [o for o in objects if o["kind"] == "CustomResourceDefinition"]
    workloads = [o for o in objects if o["kind"] == "Deployment"]
    apply(crds)
    k("wait", "--for=condition=Established", "--timeout=120s",
      *["crd/" + o["metadata"]["name"] for o in crds])
    apply(list(yaml.safe_load_all((root / "operators/access.yaml").read_text())))
    apply([policy(o, api) for o in workloads])
    apply([o for o in objects if o["kind"] != "CustomResourceDefinition"])
    for obj in workloads:
        meta = obj["metadata"]
        print(k("-n", meta["namespace"], "rollout", "status", "deployment/" + meta["name"], "--timeout=180s"))


def provision(root, k):
    """Wait for real reconciliation. Never pass generated data through argv."""
    import json
    import secrets
    import time

    def ready(resource, name, ns):
        print(k("-n", ns, "wait", "--for=condition=Ready", resource + "/" + name, "--timeout=120s"))

    local = list(yaml.safe_load_all((root / "operators/local.yaml").read_text()))
    deadline = time.monotonic() + 90
    while time.monotonic() < deadline:
        config = json.loads(k("get", "validatingwebhookconfiguration", "cert-manager-webhook", "-o", "json"))
        if all(w["clientConfig"].get("caBundle") for w in config["webhooks"]):
            break
        time.sleep(2)
    else:
        raise TimeoutError("cert-manager webhook CA")
    if not k("-n", "lc-edge", "get", "secret", "lc-gateway-source", "--ignore-not-found", "-o", "name"):
        source = {"apiVersion": "v1", "kind": "Secret",
                  "metadata": {"name": "lc-gateway-source", "namespace": "lc-edge"},
                  "stringData": {"active": secrets.token_hex(32), "previous": ""}}
        k("create", "-f", "-", data=json.dumps(source))
    for obj in local + [yaml.safe_load((root / "operators/credential.yaml").read_text())]:
        k("apply", "--server-side", "-f", "-", data=json.dumps(obj))
        ready(obj["kind"].lower(), obj["metadata"]["name"], obj["metadata"]["namespace"])
