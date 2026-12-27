"""Run operator-managed physical backup and recovery into a fresh namespace."""
import base64
import json
import re
from copy import deepcopy
import time

from cluster import NS, HERE, apply, cases, credential, get, k, ns, pod, resource, secret
from platforms import install, network, render, restart, wait_for

PG = "postgresql.cnpg.io/v1"
DBS = {"control": ("lc-control-api", "control_api"), "ack": ("lc-ingestion", "ingestion")}
ROLES = dict([*DBS.values(), ("lc-lake-sink", "writer"), ("lc-cold-query", "reader")])


def sql(query, db="postgres", zone=NS, name="ledger"):
    return k("-n", zone, "exec", "-i", name + "-1", "-c", "postgres", "--",
             "psql", "-XAtq", "-v", "ON_ERROR_STOP=1", "-U", "postgres", "-d", db, "-v", "owner=" + db + "_owner", data=query)


def storage_keys(keys, zone, mode):
    apply(resource("Secret", mode, zone, stringData={"id": mode, "key": keys[mode], "ca.crt": keys["ca.crt"]}))


def ready(name, zone=NS):
    k("-n", zone, "wait", "--for=condition=Ready", "cluster.postgresql.cnpg.io/" + name, "--timeout=300s")


def setup(keys):
    install("cnpg")
    for group in ("ledger", "catalog"):
        storage_keys(keys, NS, "archive-" + group)
    passwords = {role: credential() for role in ROLES.values()}
    for role, value in passwords.items():
        apply(resource("Secret", role.replace("_", "-") + "-login", type="kubernetes.io/basic-auth",
                       stringData=dict(username=role, password=value)))
    for name in ("ledger", "catalog"):
        network(NS, name, name == "ledger")
    manifests = [o for o in render("local") if o["apiVersion"] == PG]
    apply(*manifests)
    for name in ("ledger", "catalog"):
        ready(name)
        pair = ("control_api", "ingestion") if name == "ledger" else ("writer", "reader")
        wait_for("managed roles", lambda: sql(f"select count(*) from pg_roles where rolname in {pair}",
                                             name=name) == "2")
    for db in DBS:
        sql((HERE / "migrations" / (db + "-001-expand.sql")).read_text())
        sql((HERE / "migrations/state-002-expand.sql").read_text(), db)
        k("-n", NS, "rollout", "status", "deployment/" + db + "-pool", "--timeout=150s")
    for sa, role in ROLES.items():
        group = "ledger" if role in ("control_api", "ingestion") else "catalog"
        ca = get(NS, "secret", group + "-ca")["data"]["ca.crt"]
        data = {"login": passwords[role], "db.crt": base64.b64decode(ca).decode()}
        if sa in keys:
            k("-n", ns(sa), "delete", "pod", sa)
            data.update({sa: keys[sa], "ca.crt": keys["ca.crt"]})
        secret(sa, data)
        pod(sa)
    return {o["metadata"]["name"]: o["spec"] for o in manifests if o["kind"] == "Cluster"}


def backup(name):
    apply(resource("Backup", name, NS, PG, spec={"cluster": {"name": name}}))

    def done():
        phase = get(NS, "backup.postgresql.cnpg.io", name).get("status", {}).get("phase")
        if phase == "failed":
            raise RuntimeError(name + " backup failed")
        return phase == "completed"
    wait_for(name + " base backup", done, 300)


def archive(name):
    segment = sql("SELECT pg_walfile_name(pg_switch_wal())", name=name)
    wait_for("WAL archived", lambda: sql(
        f"SELECT last_archived_wal >= '{segment}' FROM pg_stat_archiver", name=name) == "t")


def restore(keys, name, spec, target):
    zone = "restore-" + name
    apply(dict(apiVersion="v1", kind="Namespace", metadata=dict(name=zone, labels={
          "pod-security.kubernetes.io/enforce": "restricted"})))
    apply(resource("NetworkPolicy", "default-deny", zone, "networking.k8s.io/v1",
                   spec=dict(podSelector={}, policyTypes=["Ingress", "Egress"])))
    network(zone, name)
    storage_keys(keys, zone, "restore-" + name)
    store = deepcopy(spec["backup"]["barmanObjectStore"])
    store["endpointCA"]["name"] = "restore-" + name
    for field in store["s3Credentials"].values():
        field["name"] = "restore-" + name
    config = {field: spec[field] for field in ("imageName", "storage", "instances", "resources", "postgresql")}
    config["externalClusters"] = [dict(name=name + "-source", barmanObjectStore=dict(store, serverName=name))]
    config["bootstrap"] = dict(recovery=dict(source=name + "-source", recoveryTarget=dict(targetTime=target)))
    apply(resource("Cluster", name, zone, PG, spec=config))
    ready(name, zone)
    return zone


def pitr(keys, spec):
    for db, (_, role) in DBS.items():
        assert sql(f"SELECT count(*) FROM state.audit WHERE actor='{role}' AND action='INSERT'", db) == "1"
        sql((HERE / "migrations/state-002-migrate.sql").read_text(), db)
        assert sql("SELECT generation FROM state.markers WHERE id=1", db) == "1"
        sql((HERE / "migrations/state-002-contract.sql").read_text(), db)
    backup("ledger")
    for db in DBS:
        sql("insert into state.markers(id) values (2)", db)
    target = sql("SELECT clock_timestamp()")
    time.sleep(1)
    for db in DBS:
        sql("insert into state.markers(id) values (3)", db)
    archive("ledger")
    restart(NS, "ledger-1")
    zone = restore(keys, "ledger", spec, target)
    for db in DBS:
        query = "SELECT id FROM state.markers ORDER BY id"
        assert sql(query, db, zone) == "1\n2"
        assert sql(query, db) == "1\n2\n3"
        print("INF-C012", db, target, "restored 1,2 source 1,2,3")


def lake(keys, spec, restart_objects):
    from cluster import invoke
    name = "catalog"
    sql((HERE / "migrations/catalog-001-expand.sql").read_text(), name, name=name)
    backup(name)
    reader = "lc-cold-query"
    cmd = ["python", "/suite/native.py"]
    assert sql("SELECT count(*) FROM restricted.iceberg_tables", name, name=name) == "1"
    cases("lc-catalog")

    pointer = "SELECT metadata_location FROM bronze.iceberg_tables WHERE table_name='events'"
    saved = sql(pointer, name, name=name)
    assert saved.startswith("s3://bronze/warehouse/events/metadata/")
    target = sql("SELECT clock_timestamp()", name=name)

    def inventory(action, location):
        return int(invoke("lc-objects", "python", "-c",
            "import sys,objects; objects.URL='https://localhost:9000'; "
            "print(objects.recovery_point(*sys.argv[1:]))", action, target, location))

    count = inventory("backup", saved)
    sql("CREATE TABLE after_target(id int)", name, name=name)
    archive(name)
    restart(NS, "catalog-1")
    restart_objects()
    assert invoke(reader, *cmd, reader, "lc-catalog", "tables-read") == "allow"
    zone = restore(keys, name, spec, target)
    restored = sql(pointer, name, zone, name)
    assert restored == saved
    assert inventory("restore", restored) == count
    print("INF-C013", count, "versioned objects copied, restored and hashed", target)
    assert re.fullmatch(r"s3://bronze/warehouse/events/metadata/[a-f0-9-]+\.metadata\.json", restored)
    evidence = json.loads(invoke(reader, "python", "-c",
        "import sys,json,lake; print(json.dumps(lake.inspect_pointer(sys.argv[1])))", restored))
    assert len(evidence) == 2 and all(type(item["snapshot"]) is int for item in evidence)
    from cache_recovery import verify
    def authoritative_snapshot():
        current = sql(pointer, name, name=name)
        records = json.loads(invoke(reader, "python", "-c",
            "import sys,json,lake; print(json.dumps(lake.inspect_pointer(sys.argv[1])))", current))
        if current != saved or records != evidence:
            raise RuntimeError("Iceberg facts differ")
        return [current, records, *[sql("SELECT id FROM state.markers ORDER BY id", db) for db in DBS]]
    verify(authoritative_snapshot)
    for item in evidence:
        print("INF-C013", item["topic"], item["partition"], item["offset"],
              "snapshot", item["snapshot"], "files", item["files"], "records", item["records"])
    assert sql("SELECT to_regclass('public.after_target') IS NULL", name, zone, name) == "t"
    assert sql("SELECT to_regclass('public.after_target') IS NOT NULL", name, name=name) == "t"
    assert sql(pointer, name, name=name) == saved
    print("INF-C013 catalog pointer, historical snapshots, source offsets and Parquet hashes verified")
