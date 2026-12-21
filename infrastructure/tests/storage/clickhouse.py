import hashlib
import subprocess
from cluster import HERE, NS, apply, cases, cert, credential, get, invoke, k, pod, resource, secret
from platforms import api, install, network, policy, render, restart, rule, wait_for
from hot import READ


def verify():
    install("altinity")
    server, keeper = {"storage": "hot"}, {"storage": "keeper"}
    operator = {"app": "clickhouse-operator"}
    ingress = [rule("from", "kube-system", operator, 8123), rule("from", NS, server, 9000, 9009)]
    tls = cert("private-hot.lc-storage.svc")
    users = {}
    for sa, zone in [("lc-hot-sink", "lc-processing"), ("lc-query", "lc-private-api")]:
        user = sa.replace("-", "_")
        login = credential()
        users[user] = hashlib.sha256(login.encode()).hexdigest()
        secret(sa, {"login": login, "ca.crt": tls["ca.crt"]})
        app = {"lifechronicle.io/sa": sa}
        ingress.append(rule("from", zone, app, 9440))
        apply(policy(zone, "private-hot", app, [rule("to", NS, server, 9440)]))
        pod(sa)
    dns = [r for r in api() if any(p["port"] == 53 for p in r["ports"])]
    apply(resource("Secret", "hot-server-tls", stringData=tls),
          policy(NS, "hot", server, [*dns, rule("to", NS, keeper, 9181),
                                     rule("to", NS, server, 9000, 9009)], ingress),
          policy(NS, "keeper", keeper, [*dns, rule("to", NS, keeper, 9234)],
                 [rule("from", NS, keeper, 9234), rule("from", NS, server, 9181)]))
    docs = [o for o in render("local") if o["apiVersion"] != "postgresql.cnpg.io/v1"]
    apply(*[o for o in docs if o["kind"] != "ClickHouseInstallation"])
    k("-n", NS, "rollout", "status", "statefulset/keeper", "--timeout=180s")
    apply(*[o for o in docs if o["kind"] == "ClickHouseInstallation"])

    def running():
        return [p["metadata"]["name"] for p in get(NS, "pods", "-l", "storage=hot")["items"]
                if any(c["type"] == "Ready" and c["status"] == "True" for c in p["status"].get("conditions", []))]
    wait_for("private hot ready", running, 240)
    name, = running()

    def sql(statement):
        return k("-n", NS, "exec", "-i", name, "-c", "clickhouse", "--", "clickhouse-client",
                 "--multiquery", data=statement)

    sql((HERE / "migrations/hot-001-expand.sql").read_text())
    assert sql("SELECT id FROM excluded.sentinel") == "1"
    for user, digest in users.items():
        grant = "SELECT" if user == "lc_query" else "INSERT"
        sql(f"CREATE USER {user} IDENTIFIED WITH sha256_hash BY '{digest}'; "
            f"GRANT {grant} ON private_hot.events TO {user}")
    cases("lc-clickhouse")
    assert sql(READ) == "1\t7"
    assert invoke("lc-hot-sink", "python", "/suite/native.py", "lc-hot-sink",
                  "lc-clickhouse", "hot-insert") == "allow"
    assert sql(READ) == "1\t7"
    try:
        result = subprocess.run(["kubectl", "-n", NS, "exec", "-i", name, "-c", "clickhouse", "--",
                                 "clickhouse-client", "--insert_quorum=2", "--insert_quorum_timeout=3000"],
                                input="INSERT INTO private_hot.events VALUES (today(),1,2,1,9)",
                                text=True, capture_output=True, timeout=20)
        assert result.returncode and "TOO_FEW_LIVE_REPLICAS" in result.stderr
    finally:
        assert sql(READ) == "1\t7"
    restart(NS, name)
    assert invoke("lc-query", "python", "/suite/native.py", "lc-query", "lc-clickhouse", "hot-read") == "allow"
    from cluster import isolation
    isolation([("private-hot", 9440, "lc-query")], hot=True)
    print("INF-C005 hot FINAL, duplicate, insufficient quorum and restart verified")
