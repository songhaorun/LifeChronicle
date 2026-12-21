"""R1-01 tools for a dedicated local kind cluster."""
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import secrets
import socket
import subprocess
import sys
import time
import uuid

import yaml
import operators

ROOT = Path(__file__).resolve().parents[1]
LOCK = yaml.safe_load((ROOT / "versions.yaml").read_text())
CHART = ROOT / "helm/lifechronicle"
NS = "lc-gitops"


def run(*args, data=None):
    return subprocess.run(args, input=data, text=True, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE if data and "stringData" in data else None,
                          check=True).stdout.strip()


def download(key, url, path):
    run("curl", "-fsSL", "--retry", "3", url, "-o", path)
    if hashlib.sha256(path.read_bytes()).hexdigest() != LOCK["sha256"][key]:
        raise ValueError(f"{key} checksum")


def install(directory):
    directory.mkdir(parents=True, exist_ok=True)
    urls = {
        "kind": f"https://github.com/kubernetes-sigs/kind/releases/download/v{LOCK['kind']}/kind-linux-amd64",
        "kubectl": f"https://dl.k8s.io/release/v{LOCK['kubectl']}/bin/linux/amd64/kubectl",
        "helm": f"https://get.helm.sh/helm-v{LOCK['helm']}-linux-amd64.tar.gz",
    }
    for key, url in urls.items():
        path = directory / (key if key != "helm" else "helm.tar.gz")
        download(key, url, path)
        if key == "helm":
            run("tar", "-xzf", path, "-C", directory, "--strip-components=1", "linux-amd64/helm")
        (directory / key).chmod(0o755)


def core(directory):
    path = directory / "core.yaml"
    version = LOCK["argocd"]
    download("core", f"https://raw.githubusercontent.com/argoproj/argo-cd/v{version}/manifests/core-install.yaml", path)
    manifest = path.read_text().replace("namespace: argocd", "namespace: lc-gitops")
    for original, key in [(f"quay.io/argoproj/argocd:v{version}", "argocd"),
                          ("public.ecr.aws/docker/library/redis:7.2.7-alpine", "redis")]:
        if original not in manifest:
            raise ValueError(key)
        manifest = manifest.replace(original, LOCK["images"][key])
    images = re.findall(r"^ +image: (\S+)", manifest, re.M)
    if len(images) != 6 or set(images) != {LOCK["images"][k] for k in ("redis", "argocd")}:
        raise ValueError("unexpected image")
    return manifest


def render(env):
    values = ROOT / "environments" / env / "values.yaml"
    run("helm", "lint", "--strict", CHART, "-f", values)
    return run("helm", "template", "lc-root", CHART, "-n", NS, "-f", values,
               "--kube-version", LOCK["kubectl"])


def application(sha):
    if not re.fullmatch("[0-9a-f]{40}", sha):
        raise ValueError("expected full commit")
    return (ROOT / "bootstrap/root-application/root.yaml").read_text().replace("${REVISION}", sha)


def inventory(manifest):
    objects = list(yaml.safe_load_all(manifest))
    keys = {(o["apiVersion"].rpartition("/")[0], o["kind"],
             o["metadata"].get("namespace", ""), o["metadata"]["name"]) for o in objects}
    if not keys or len(keys) != len(objects):
        raise ValueError("empty or duplicate desired resource")
    return keys


def converged(resources, expected):
    actual = {(r.get("group", ""), r["kind"], r.get("namespace", ""), r["name"])
              for r in resources if r.get("status") == "Synced"}
    return len(resources) == len(expected) and actual == expected


def sync(k, sha, attempt, expected, app_name="lc-root"):
    marker = uuid.uuid4().hex
    op = {"sync": {"revision": sha}, "info": [{"name": "request", "value": marker}]}
    k("patch", "application", app_name, "--type=merge", "-p", json.dumps({"operation": op}))
    deadline = time.monotonic() + 300
    while time.monotonic() < deadline:
        app = json.loads(k("get", "application", app_name, "-o", "json"))
        status = app.get("status", {})
        state = status.get("operationState", {})
        if state.get("operation", {}).get("info") == op["info"]:
            phase = state.get("phase")
            if phase in ("Failed", "Error"):
                raise RuntimeError(f"sync {attempt}: {phase}")
            if phase == "Succeeded" and state["syncResult"]["revision"] == sha:
                break
        time.sleep(3)
    else:
        raise TimeoutError(f"sync {attempt}")
    # Invalidate the manifest cache and wait for the controller to consume the request.
    k("annotate", "application", app_name, "argocd.argoproj.io/refresh=hard", "--overwrite")
    while time.monotonic() < deadline:
        app = json.loads(k("get", "application", app_name, "-o", "json"))
        status = app["status"]
        resources = status.get("resources", [])
        if ("argocd.argoproj.io/refresh" not in app["metadata"].get("annotations", {})
                and status.get("sync", {}).get("revision") == sha
                and status["sync"]["status"] == "Synced"
                and status.get("health", {}).get("status") == "Healthy"
                and converged(resources, expected)):
            print(f"INF-C003 app={app_name} sync={attempt} {sha} Synced/Healthy {len(expected)}/{len(expected)}")
            return
        time.sleep(3)
    raise TimeoutError("refresh or drift")


def bootstrap_egress(api_ips, git_ranges):
    """Allow only the bootstrap control plane to reach its dependencies."""
    def selector(component):
        return {"matchLabels": {"app.kubernetes.io/name": "argocd-" + component}}

    def rule(peers, port, protocols=("TCP",)):
        if not peers:
            raise ValueError("empty egress destination")
        return {"to": peers, "ports": [{"protocol": p, "port": port} for p in protocols]}

    dns = rule([{
        "namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "kube-system"}},
        "podSelector": {"matchLabels": {"k8s-app": "kube-dns"}},
    }], 53, ("TCP", "UDP"))
    api = [rule([{"ipBlock": {"cidr": str(ipaddress.IPv4Network(ip))}}], port)
           for ip, port in api_ips]
    if not api:
        raise ValueError("missing Kubernetes API endpoint")
    git = [ipaddress.ip_network(cidr) for cidr in git_ranges]
    https = rule([{"ipBlock": {"cidr": str(net)}} for net in git
                  if net.version == 4 and net.is_global and net.prefixlen >= 16], 443)
    redis = rule([{"podSelector": selector("redis")}], 6379)
    repo = rule([{"podSelector": selector("repo-server")}], 8081)
    for component, rules in {
        "application-controller": [dns, *api, redis, repo],
        "applicationset-controller": [dns, *api, repo],
        "repo-server": [dns, redis, https],
        "redis": [dns, *api],
    }.items():
        yield {
            "apiVersion": "networking.k8s.io/v1", "kind": "NetworkPolicy",
            "metadata": {"namespace": NS, "name": "bootstrap-" + component},
            "spec": {"podSelector": selector(component), "policyTypes": ["Egress"],
                     "egress": rules},
        }


def bootstrap_ingress():
    for target, port, sources in [
        ("redis", 6379, ["application-controller", "repo-server"]),
        ("repo-server", 8081, ["application-controller", "applicationset-controller"]),
    ]:
        def selector(name):
            return {"matchLabels": {"app.kubernetes.io/name": "argocd-" + name}}

        yield {
            "apiVersion": "networking.k8s.io/v1", "kind": "NetworkPolicy",
            "metadata": {"namespace": NS, "name": "accept-" + target},
            "spec": {"podSelector": selector(target), "policyTypes": ["Ingress"],
                     "ingress": [{"from": [{"podSelector": selector(s)} for s in sources],
                                  "ports": [{"port": port, "protocol": "TCP"}]}]},
        }


def restrict_core(objects, desired):
    """Keep the cluster cache readable and scope mutation to managed resources."""
    controller = "argocd-application-controller"
    group = "rbac.authorization.k8s.io"
    role = next(o for o in objects if o and o["kind"] == "ClusterRole"
                and o["metadata"]["name"] == controller)
    zones = [o["metadata"]["name"] for o in desired if o["kind"] == "Namespace"]
    role["rules"] = [
        {"apiGroups": [api], "resources": resources, "verbs": ["get", "list", "watch"]}
        for api, resources in [("", ["namespaces", "serviceaccounts"]),
                               ("networking.k8s.io", ["networkpolicies"])]]
    role["rules"].append({"apiGroups": [""], "resources": ["namespaces"],
                          "resourceNames": zones, "verbs": ["patch", "update"]})
    bindings = []
    for zone in zones:
        meta = {"name": "lc-chart-writer", "namespace": zone}
        rules = []
        for kind in ("ServiceAccount", "NetworkPolicy"):
            subset = [o for o in desired if o["kind"] == kind and o["metadata"]["namespace"] == zone]
            api = subset[0]["apiVersion"].rpartition("/")[0]
            resource = {"ServiceAccount": "serviceaccounts", "NetworkPolicy": "networkpolicies"}[kind]
            rules.append({"apiGroups": [api], "resources": [resource],
                          "resourceNames": [o["metadata"]["name"] for o in subset],
                          "verbs": ["patch", "update"]})
        bindings.append({"apiVersion": group + "/v1", "kind": "Role", "metadata": meta, "rules": rules})
        bindings.append({"apiVersion": group + "/v1", "kind": "RoleBinding", "metadata": meta,
                        "subjects": [{"kind": "ServiceAccount", "name": controller, "namespace": NS}],
                        "roleRef": {"apiGroup": group, "kind": "Role", "name": meta["name"]}})
    # Only Redis's password initializer needs an API token.
    redis = next(o for o in objects if o and o["kind"] == "Deployment"
                 and o["metadata"]["name"] == "argocd-redis")["spec"]["template"]["spec"]
    redis["automountServiceAccountToken"] = False
    redis["volumes"] = [{"name": "init-api", "projected": {"sources": [
        {"serviceAccountToken": {"path": "token", "expirationSeconds": 600}},
        {"configMap": {"name": "kube-root-ca.crt", "items": [{"key": "ca.crt", "path": "ca.crt"}]}},
        {"downwardAPI": {"items": [{"path": "namespace", "fieldRef": {"fieldPath": "metadata.namespace"}}]}}
    ]}}]
    redis["initContainers"][0]["volumeMounts"] = [
        {"name": "init-api", "mountPath": "/var/run/secrets/kubernetes.io/serviceaccount", "readOnly": True}]
    return bindings


def rebuild(name, directory):
    if not re.fullmatch("lc-r1-[a-z0-9-]{1,40}", name):
        raise ValueError("dedicated cluster name required")
    endpoint = os.getenv("DOCKER_HOST") or run(
        "docker", "context", "inspect", "--format", "{{.Endpoints.docker.Host}}")
    if os.getenv("DOCKER_CONTEXT") or not endpoint.startswith(("unix://", "npipe://")):
        raise ValueError("local Docker only")
    sha = run("git", "rev-parse", "HEAD")
    root = application(sha)
    docker = run("docker", "version", "--format", "{{.Server.Version}}")
    if int(docker.split(".")[0]) < LOCK["dockerMinimumMajor"]:
        raise ValueError("unsupported Docker version")
    print("Docker", docker)
    for key, args in [("helm", ["version", "--short"]), ("kind", ["version"]),
                      ("kubectl", ["version", "--client"])]:
        version = run(key, *args)
        if not re.search(r"v" + re.escape(LOCK[key]) + r"(?:\s|\+|$)", version):
            raise ValueError(version)
        print(version)
    config = directory / "config"
    os.environ["KUBECONFIG"] = str(config)
    controllers = operators.render(directory, ROOT, LOCK, run, download)
    manifest = core(directory)
    zones = render("local")
    if name not in run("kind", "get", "clusters").splitlines():
        run("kind", "create", "cluster", "--name", name, "--image", LOCK["images"]["node"],
            "--wait", "180s", "--kubeconfig", config)
    else:
        run("kind", "export", "kubeconfig", "--name", name, "--kubeconfig", config)

    def k(*args, data=None):
        return run("kubectl", "--context", "kind-" + name, "-n", NS, *args, data=data)

    print(k("wait", "--for=condition=Ready", "nodes", "--all", "--timeout=120s"))
    if k("get", "--raw=/readyz") != "ok":
        raise RuntimeError("/readyz")
    print("/readyz ok", k("config", "view", "--minify", "-o", "jsonpath={.clusters[0].cluster.server}"))
    actual = json.loads(k("version", "-o", "json"))["serverVersion"]["gitVersion"]
    if actual != "v" + LOCK["kubectl"]:
        raise ValueError(f"unexpected Kubernetes version {actual}")
    print("Kubernetes", actual)
    k("get", "storageclass", "standard")
    desired = list(yaml.safe_load_all(zones))
    # Helm sorts by Kind, so apply the boundary before any additional policy.
    for wave in ("-20", "-10", "0"):
        batch = [obj for obj in desired if obj["metadata"].get("annotations", {}).get(
            "argocd.argoproj.io/sync-wave", "0") == wave]
        run("kubectl", "--context", "kind-" + name, "apply", "-f", "-", data=yaml.safe_dump_all(batch))
    run("kubectl", "--context", "kind-" + name, "apply", "-f", ROOT / "bootstrap/identity.yaml")
    # Account for service translation before or after policy evaluation.
    def default_get(resource, *args):
        return json.loads(run("kubectl", "--context", "kind-" + name, "-n", "default",
                              "get", resource, *args, "-o", "json"))

    api_ips = [(default_get("service", "kubernetes")["spec"]["clusterIP"], 443)]
    slices = default_get("endpointslices", "-l", "kubernetes.io/service-name=kubernetes")
    for item in slices["items"]:
        api_ips.extend((ip, 6443) for ep in item["endpoints"] for ip in ep["addresses"])
    def cluster(*args, data=None):
        return run("kubectl", "--context", "kind-" + name, *args, data=data)

    def apply(objects):
        cluster("apply", "--server-side", "-f", "-", data=json.dumps(
            {"apiVersion": "v1", "kind": "List", "items": objects}))

    git_ranges = sorted({addr[0] + "/32" for *_, addr in socket.getaddrinfo(
        "github.com", 443, socket.AF_INET, socket.SOCK_STREAM)})
    bootstrap = list(bootstrap_egress(api_ips, git_ranges))
    api = [r for r in bootstrap[0]["spec"]["egress"]
           if any("ipBlock" in p or "namespaceSelector" in p for p in r["to"])]
    operators.install(controllers, api, cluster, apply, ROOT)
    operators.provision(ROOT, cluster)
    k("apply", "-f", "-", data=yaml.safe_dump_all([*bootstrap, *bootstrap_ingress()]))
    # Use the same DNS result for the Pod and its /32 rule. Keep HTTPS host verification.
    aliases = [{"ip": str(net.network_address), "hostnames": ["github.com"]}
               for net in map(ipaddress.ip_network, git_ranges) if net.is_global]
    objects = list(yaml.safe_load_all(manifest))
    apply(restrict_core(objects, desired))
    for obj in objects:
        if obj and obj["kind"] == "ConfigMap" and obj["metadata"]["name"] == "argocd-cm":
            obj.setdefault("data", {})["resource.respectRBAC"] = "normal"
        if obj and obj["kind"] == "Deployment" and obj["metadata"]["name"] == "argocd-repo-server":
            obj["spec"]["template"]["spec"]["hostAliases"] = aliases
    k("apply", "--server-side", "-f", "-", data=yaml.safe_dump_all([o for o in objects if o]))
    # Core lacks argocd-server, which normally initializes this setting.
    # Only query presence. Send the ephemeral value via stdin, never argv.
    present = k("get", "secret", "argocd-secret", "-o",
                'go-template={{with .data}}{{if index . "server.secretkey"}}yes{{end}}{{end}}')
    if present != "yes":
        k("patch", "secret", "argocd-secret", "--type=merge", "--patch-file=/dev/stdin",
          data=json.dumps({"stringData": {"server.secretkey": secrets.token_hex(32)}}))
    enabled = k("get", "configmap", "argocd-cm", "-o",
                'go-template={{index .data "cluster.inClusterEnabled"}}')
    if enabled == "false":
        raise RuntimeError("Argo CD in-cluster destination disabled")
    print("Argo CD in-cluster destination enabled")
    for crd in (n for n in LOCK["crds"] if n.endswith(".argoproj.io")):
        k("wait", "--for=condition=Established", "crd/" + crd, "--timeout=120s")
    for resource in ["deploy/argocd-redis", "deploy/argocd-repo-server",
                     "deploy/argocd-applicationset-controller", "sts/argocd-application-controller"]:
        print(k("rollout", "status", resource, "--timeout=240s"))
    repo_url = yaml.safe_load(root)["spec"]["source"]["repoURL"]
    k("exec", "deploy/argocd-repo-server", "-c", "argocd-repo-server", "--",
      "timeout", "30", "git", "ls-remote", "--exit-code", repo_url, "HEAD")
    print("repo-server Git HTTPS OK")
    k("apply", "-f", ROOT / "bootstrap/argocd/project.yaml")
    k("apply", "-f", "-", data=root)
    # Core has no API server to provision a default project. Wait for the
    # controller cache to see the project and successfully compare this SHA.
    deadline = time.monotonic() + 120
    while time.monotonic() < deadline:
        status = json.loads(k("get", "application", "lc-root", "-o", "json")).get("status", {})
        current = status.get("sync", {})
        if current.get("revision") == sha and current.get("status") in ("Synced", "OutOfSync"):
            break
        time.sleep(3)
    else:
        raise TimeoutError("initial comparison")
    for attempt in (1, 2):
        sync(k, sha, attempt, inventory(zones))
    report = directory / "smoke.json"
    report.write_text(json.dumps({"revision": sha, "cluster": name, "syncs": 2, "versions": LOCK}))
    print("INF-C004", name, report, LOCK["images"])


if __name__ == "__main__":
    if sys.argv[1] == "install":
        install(Path(sys.argv[2]))
    elif sys.argv[1] == "rebuild":
        state = ROOT.parent / ".tools" / sys.argv[2]
        if not re.fullmatch("lc-r1-[a-z0-9-]{1,40}", sys.argv[2]):
            raise ValueError("invalid name")
        state.mkdir(mode=0o700, parents=True, exist_ok=True)
        rebuild(sys.argv[2], state.resolve())
    else:
        raise ValueError("unknown command")
