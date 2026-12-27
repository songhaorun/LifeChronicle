"""Exercise the actual six-node TLS chart after the standalone rotation tests."""
import hashlib
import os
from pathlib import Path
import secrets
import subprocess
import sys

from platform_gitops import STORAGE, adopt, platform
from streaming import ROOT, apply, get, k, owned, until

CACHE = "lc-valkey"
OPA = "lc-opa-control"
TESTS = ROOT / "tests"
ADMIN = secrets.token_hex(32)


def admin(node, *args, auth=ADMIN, user="operator"):
    # Only the disposable runner has the administrative password.
    return k("-n", STORAGE, "exec", "-i", f"{CACHE}-{node}", "--", "sh", "-ec",
             'export VALKEYCLI_AUTH="$(cat)"; exec valkey-cli --tls --cacert /etc/platform/ca.crt '
             '--sni localhost -e --raw --user "$@"', "cli", user, *map(str, args), data=auth)


def provision():
    replication = secrets.token_hex(32)
    Path("replication.conf").write_text("masteruser replica\nmasterauth " + replication + "\n")
    with Path("users.acl").open("a") as stream:
        for user, password, permissions in [
            ("replica", replication, "+ping +psync +replconf"),
            ("operator", ADMIN, "+ping +info +role +cluster +ttl ~control:probe"),
        ]:
            digest = hashlib.sha256(password.encode()).hexdigest()
            stream.write(f"user {user} on #{digest} -@all {permissions}\n")
    for ns, sa in [(STORAGE, CACHE), ("lc-control", OPA)]:
        k("-n", ns, "delete", "pod", sa, "--wait=true")
        k("-n", ns, "delete", "service", sa)
    k("-n", STORAGE, "delete", "secret", CACHE+"-platform")
    k("-n", STORAGE, "create", "secret", "generic", CACHE+"-platform",
      *["--from-file="+f for f in ("users.acl", "replication.conf", "cache.crt", "cache.key", "ca.crt")])
    objects, source = platform()
    apply(*objects)
    rollout()
    k("-n", "lc-control", "rollout", "status", "deployment/"+OPA, "--timeout=180s")
    return objects, source


def rollout():
    k("-n", STORAGE, "rollout", "status", "statefulset/"+CACHE, "--timeout=240s")


def field(index, section, key):
    return dict(line.split(":", 1) for line in admin(index, *section).splitlines() if ":" in line).get(key)


def healthy(i):
    return field(i, ("cluster", "info"), "cluster_state") == "ok"


def linked(i):
    return field(i, ("info", "replication"), "master_link_status") == "up"


def address(i):
    return get(STORAGE, "pod/"+CACHE+"-"+str(i))["status"]["podIP"]


def bootstrap():
    ids = [admin(i, "cluster", "myid") for i in range(6)]
    if len(set(ids)) != 6:
        raise RuntimeError("expected six distinct nodes")
    for i in range(1, 6):
        admin(0, "cluster", "meet", address(i), 6379, 16379)
    until(lambda: all(field(i, ("cluster", "info"), "cluster_known_nodes") == "6"
                      for i in range(6)), "peer discovery", 100)
    for index, (primary, replica) in enumerate([(0, 2), (1, 3), (5, 4)]):
        admin(primary, "cluster", "addslotsrange", index * 5461, (index+1)*5461-1 if index < 2 else 16383)
        admin(replica, "cluster", "replicate", ids[primary])
    until(lambda: all(healthy(i) for i in range(6)) and all(linked(i) for i in (2, 3, 4)),
          "three masters and three replicas")
    return ids


def verify_acl():
    subprocess.run([sys.executable, TESTS / "acl.py", "--stage", "R1-05",
                    "--adapter", TESTS / "platform/cluster.py"], check=True)


def exercise():
    owned()
    objects, source = provision()
    ids = bootstrap()
    # Keys query:probe and control:probe hash to 7360 and 13004 respectively.
    ttl = int(get(STORAGE, "configmap/lc-cache-client")["data"]["CACHE_TTL_SECONDS"])
    os.environ["CACHE_TTL_SECONDS"] = str(ttl)
    admin(1, "SET", "query:probe", "fixture", "EX", 600, user="seed",
          auth=Path("seed.password").read_text().strip())
    verify_acl()
    if not 0 < int(admin(5, "TTL", "control:probe")) <= ttl:
        raise RuntimeError("missing configured TTL on original master")
    until(lambda: field(5, ("info", "replication"), "connected_slaves") == "1"
          or field(5, ("info", "replication"), "connected_replicas") == "1", "replication")
    print("Chart ACL and TTL verified. Removing slot owner 5", flush=True)
    k("-n", STORAGE, "scale", "statefulset/"+CACHE, "--replicas=5")
    k("-n", STORAGE, "wait", "--for=delete", "pod/lc-valkey-5", "--timeout=120s")
    until(lambda: healthy(4) and admin(4, "role").splitlines()[0] == "master",
          "automatic promotion", 90)
    if admin(4, "cluster", "myid") != ids[4]:
        raise RuntimeError("unexpected promoted member")
    # Read through the same client service before any post-failure SET.
    k("-n", "lc-control", "exec", "lc-control-api", "--", "env", "LC_HOST=lc-valkey.lc-storage.svc",
      "python", "-c", "import sys;sys.path.insert(0,'/');from adapter import cache;"
      "assert cache('lc-control-api','GET','control:probe')=='fixture'")
    print("Automatic failover: replica 4 serves existing control key through TLS", flush=True)
    verify_acl()
    k("-n", STORAGE, "scale", "statefulset/"+CACHE, "--replicas=6")
    rollout()
    admin(0, "cluster", "meet", address(5), 6379, 16379)
    until(lambda: linked(5) and healthy(5), "old master rejoined as replica")
    if admin(5, "cluster", "myid") != ids[5]:
        raise RuntimeError("lost PVC identity")
    print("Restored six nodes and original PVC identity", flush=True)
    os.chdir(ROOT.parent)
    adopt("lc-platform", objects, source)


if __name__ == "__main__":
    exercise()
