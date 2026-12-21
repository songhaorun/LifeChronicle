"""Fail on an unpinned image, missing case or accidental profile drift."""
from collections import Counter
import re
import sys

from platforms import render
from cluster import HERE, LOCKS

sys.path.insert(0, str(HERE.parent))
import acl

assert __debug__
assert Counter(p for s, _, p, _, _ in acl.cases() if s == "R1-04") == {
    "lc-objects": 17, "lc-catalog": 7, "lc-clickhouse": 8, "lc-control-db": 4, "lc-ack-db": 4}
assert sum(s == "R1-03" for s, *_ in acl.cases()) == 28
for key in ("python", "go", "postgres", "pooler", "clickhouse"):
    assert re.fullmatch(r".+:.*@sha256:[0-9a-f]{64}", LOCKS[key])
for key in ("minio", "mc", "altinity", "cnpg"):
    assert re.fullmatch("[a-f0-9]{64}", LOCKS[key]["sha256"])
for env in ("local", "development", "staging", "production"):
    docs = render(env)
    assert docs == render(env)
    clusters = {o["metadata"]["name"]: o["spec"] for o in docs if o["kind"] == "Cluster"}
    assert set(clusters) == {"ledger", "catalog"}
    for spec in clusters.values():
        assert spec["instances"] == (3 if env in ("production", "staging") else 1)
        assert spec["imageName"] == LOCKS["postgres"]
        assert spec["backup"]["barmanObjectStore"]["endpointCA"]
    assert len([o for o in docs if o["kind"] == "ScheduledBackup"]) == 2
    assert len([o for o in docs if o["kind"] == "Pooler"]) == 2
    hot, = [o["spec"] for o in docs if o["kind"] == "ClickHouseInstallation"]
    topology = hot["configuration"]["clusters"][0]["layout"]
    ha = env in ("production", "staging")
    assert topology == dict(shardsCount=2 if ha else 1, replicasCount=2 if ha else 1)
    assert len(hot["configuration"]["zookeeper"]["nodes"]) == (3 if ha else 1)
    assert ("affinity" in hot["templates"]["podTemplates"][0]["spec"]) == ha
    for group, spec in clusters.items():
        backup = spec["backup"]["barmanObjectStore"]
        assert backup["destinationPath"] == f"s3://backup-{group}/postgres/"
        assert backup["data"]["immediateCheckpoint"] == (not ha)
        assert backup["s3Credentials"]["secretAccessKey"]["name"] == "archive-" + group
    print(env, "storage profile OK")

objects = [o for o in render("local", objectImage="storage:" + "1" * 40)
           if o["metadata"]["name"] == "lc-objects" and o["kind"] == "StatefulSet"]
assert len(objects) == 1
assert set(objects[0]["spec"]["persistentVolumeClaimRetentionPolicy"].values()) == {"Retain"}

from rebuild import RebuildInput
path = "s3://bronze/warehouse/events/data/part-1.parquet"
RebuildInput(1, (path,), "lc.raw.events.v1", 0, 1, 1)
for files in ((), (path, path), (path.replace("bronze", "silver"),)):
    try:
        RebuildInput(1, files, "lc.raw.events.v1", 0, 1, 1)
    except ValueError:
        continue
    raise AssertionError("invalid hot rebuild input accepted")
