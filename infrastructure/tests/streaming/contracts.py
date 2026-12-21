"""Compare all four streaming releases with the normative protocol and native cases."""
import re
import sys
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import acl
from kafka import fixture
from kafka_acl import CLIENTS
from streaming import CHART, ROOT, VERS, image, render

if not __debug__:
    raise RuntimeError("contract assertions required")


def contract():
    text = (ROOT.parent / "docs/protocol/event-stream-spec.md").read_text()
    rows = text.split("### 8.1 ")[1].split("### 8.2 ")[0].splitlines()
    result = {}
    for line in rows:
        if line.startswith("| `lc."):
            name, key, value, writer, readers = [s.strip().strip("`") for s in line.strip("|").split("|")]
            result[name] = [key.lower().replace(" + ", "_").replace(" ", "_"), value, writer, readers]
    return result


def check(env):
    resources = render(env)
    def select(kind):
        selected = [o for o in resources if o["kind"] == kind]
        result = {o["metadata"]["name"]: o["spec"] for o in selected}
        assert len(result) == len(selected)
        return result

    topics = select("KafkaTopic")
    registry = contract()
    assert set(topics) == set(registry)
    large = env in ("staging", "production")
    for obj in resources:
        if obj["kind"] != "KafkaTopic":
            continue
        meta = obj["metadata"]
        annotations = meta["annotations"]
        assert meta["labels"]["strimzi.io/cluster"] == "events"
        assert annotations["lifechronicle.io/key-encoding"] == "utf8-u32be-length-v1"
        assert [annotations["lifechronicle.io/" + field] for field in
                ("key", "value", "producer", "consumer")] == registry[meta["name"]]
    for name, spec in topics.items():
        config = spec["config"]
        assert spec["replicas"] == 3 and config["min.insync.replicas"] == 2
        assert config["cleanup.policy"] == ("compact" if name == "lc.device.latest-state.v1" else "delete")
        assert spec["partitions"] == (12 if large else 3)
        assert config["compression.type"] == "zstd"
        assert config["retention.ms"] == (30 if large else 7) * 86400000
    users = select("KafkaUser")
    assert set(users) == set(CLIENTS)
    for sa, user in users.items():
        assert user["authentication"] == {"type": "tls"}
        rules = user["authorization"]["acls"]
        expected = {(t, verb.title()) for verb in ("read", "write") for t in CLIENTS[sa].get(verb, [])}
        assert expected and all(t in topics for t, _ in expected)
        seen = set()
        for rule in rules:
            r = rule["resource"]
            assert r["patternType"] == "literal" and "*" not in r["name"]
            if r["type"] == "group":
                assert r["name"] == CLIENTS[sa]["group"] and rule["operations"] == ["Read", "Describe"]
            else:
                assert r["type"] == "topic" and rule["operations"][1:] == ["Describe"]
                seen.add((r["name"], rule["operations"][0]))
        assert seen == expected and len(rules) == len(expected) + int("group" in CLIENTS[sa])
    cluster = select("Kafka")["events"]["kafka"]
    assert cluster["image"] == image("kafka") and cluster["authorization"]["type"] == "simple"
    assert cluster["version"] == VERS["kafka"]["version"]
    for flag in ("auto.create.topics.enable", "allow.everyone.if.no.acl.found", "unclean.leader.election.enable"):
        assert cluster["config"][flag] is False
    assert cluster["config"]["min.insync.replicas"] == 2
    listener, = cluster["listeners"]
    assert listener["tls"] and listener["type"] == "internal" and listener["authentication"]["type"] == "tls"
    pools = select("KafkaNodePool")
    assert set(pools) == {"controller", "broker"}
    for name, pool in pools.items():
        assert pool["roles"] == [name] and pool["replicas"] == 3
        assert pool["storage"]["type"] == "persistent-claim" and not pool["storage"]["deleteClaim"]
        if large:
            assert pool["storage"]["class"] == "lc-snapshot-ssd"
            assert pool["template"]["pod"]["affinity"]["podAntiAffinity"]["requiredDuringSchedulingIgnoredDuringExecution"]
    flink = select("FlinkDeployment")["proof"]
    assert flink["image"] == image("flink") and flink["job"]["upgradeMode"] == "savepoint"
    config = flink["flinkConfiguration"]
    assert flink["jobManager"]["replicas"] == (2 if large else 1)
    assert config["high-availability.type"] == "kubernetes"
    assert config["execution.checkpointing.mode"] == "EXACTLY_ONCE"
    assert flink["job"]["allowNonRestoredState"] is False
    paths = {config[k] for k in ("execution.checkpointing.dir", "execution.checkpointing.savepoint-dir",
                                 "high-availability.storageDir")}
    assert len(paths) == 3 and all(p.startswith("s3a://lc-state/proof/") for p in paths)
    assert config["s3.endpoint"].startswith("https://") and config["s3.connection.ssl.enabled"] == "true"
    print(env, "stream contracts OK")


if __name__ == "__main__":
    assert yaml.safe_load((CHART / "Chart.yaml").read_text())["version"] == VERS["chart"]
    for key in ("strimzi", "flinkOperator", "kafka", "flink", "seaweed"):
        assert VERS[key]["version"] in image(key) and re.fullmatch(r"[\w./-]+:[\w.-]+@sha256:[a-f0-9]{64}", image(key))
    assert contract() == yaml.safe_load((CHART / "topics.yaml").read_text())
    assert len(contract()) == 12
    assert len([c for c in acl.cases() if c[0] == "R1-03"]) == 28
    assert set(CLIENTS["lc-ingestion"]["write"]) == {
        name for name, row in contract().items() if "Ingestion" in row[2]}
    assert set(CLIENTS["lc-hot-sink"]["read"]) == {
        name for name, row in contract().items() if "ClickHouse" in row[3]}
    assert set(CLIENTS["lc-lake-sink"]["read"]) == {
        name for name, row in contract().items() if any(role in row[3] for role in ("Bronze", "Silver", "Lake Sink"))}
    assert set(CLIENTS["lc-flink"]["read"]) == {"lc.raw.events.v1", "lc.corrections.v1"}
    assert set(CLIENTS["lc-flink-output"]["write"]) == {
        name for name, row in contract().items() if "Flink" in row[2] or row[2] == "各处理器"}
    assert not (set(CLIENTS["lc-hot-sink"]["read"]) & set(CLIENTS["lc-lake-sink"]["read"]))
    fixture()
    for env in ("local", "development", "staging", "production"):
        check(env)
