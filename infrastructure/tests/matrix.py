"""Compare rendered permissions against an independent §5.1 allow list."""
import yaml

CLIENTS = {
    "gateway": "ingestion control-api",
    "ingestion": "control-api opa-control ack-db kafka objects valkey",
    "control-api": "control-db valkey opa-control",
    "opa-control": "",
    "flink": "kafka control-api",
    "flink-output": "kafka",
    "hot-sink": "kafka clickhouse",
    "lake-sink": "kafka catalog objects",
    "cold-query": "catalog objects audit",
    "projection": "derived opa-control delay snapshot-write",
    "query": "control-api clickhouse cold-query valkey opa-control",
    "public-api": "snapshot-read opa-control",
}


def check(chart, docs, zones):
    matrix = yaml.safe_load((chart / "matrix.yaml").read_text())
    wanted = {"lc-" + sa: {"lc-" + peer for peer in (targets + " otel").split()}
              for sa, targets in CLIENTS.items()}
    assert {sa: set(row["grants"]) for sa, row in matrix.items() if row["grants"]} == wanted
    assert {sa for sa, row in matrix.items() if row.get("dns")} == set(wanted)
    assert all(row["rbac"] == [] for row in matrix.values())
    assert matrix["lc-public-api"]["grants"]["lc-snapshot-read"] == "read"
    assert matrix["lc-projection"]["grants"]["lc-snapshot-write"] == "publish"
    assert matrix["lc-cold-query"]["grants"]["lc-objects"] == "lake-get"
    accounts = {("lc-" + row["zone"], sa) for sa, row in matrix.items()}
    accounts.update(("lc-" + z, "default") for z in zones)
    edges = {(src, dst, way) for src, dsts in wanted.items() for dst in dsts for way in ("Ingress", "Egress")}
    dns = set(wanted)
    for doc in docs:
        meta = doc["metadata"]
        name = meta["name"]
        if doc["kind"] == "Namespace":
            assert meta["labels"]["pod-security.kubernetes.io/enforce"] == "restricted"
            continue
        ns = meta["namespace"]
        if doc["kind"] == "ServiceAccount":
            assert doc["automountServiceAccountToken"] is False
            accounts.remove((ns, name))
            continue
        assert doc["kind"] == "NetworkPolicy"
        if name == "default-deny":
            continue
        spec = doc["spec"]
        way, = spec["policyTypes"]
        assert set(spec) == {"policyTypes", "podSelector", way.lower()}
        local = spec["podSelector"]["matchLabels"]["lifechronicle.io/sa"]
        assert ns == "lc-" + matrix[local]["zone"]
        rule, = spec[way.lower()]
        peer, = rule["to" if way == "Egress" else "from"]
        zone = peer["namespaceSelector"]["matchLabels"]["kubernetes.io/metadata.name"]
        labels = peer["podSelector"]["matchLabels"]
        if zone == "kube-system":
            assert labels == {"k8s-app": "kube-dns"} and way == "Egress"
            assert {(p["protocol"], p["port"]) for p in rule["ports"]} == {("UDP", 53), ("TCP", 53)}
            dns.remove(local)
        else:
            remote = labels["lifechronicle.io/sa"]
            assert zone == "lc-" + matrix[remote]["zone"]
            src, dst = (local, remote) if way == "Egress" else (remote, local)
            edges.remove((src, dst, way))
            assert rule["ports"] == [{"protocol": "TCP", "port": matrix[dst]["port"]}]
    assert not accounts and not edges and not dns
