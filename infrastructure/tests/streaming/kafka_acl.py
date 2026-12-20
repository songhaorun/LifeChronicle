#!/usr/bin/env python3
"""Protocol adapter: only native Topic/GroupAuthorizationException means deny."""
import json
from pathlib import Path
import subprocess
import sys

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
from streaming import CHART, PROCESS, STREAM, k, owned

CLIENTS = yaml.safe_load((CHART / "clients.yaml").read_text())
RAW = "lc.raw.events.v1"
HOT = "lc.device.latest-state.v1"


def namespace(sa):
    return STREAM if sa == "lc-ingestion" else PROCESS


def probe(sa, op):
    user = CLIENTS[sa]
    topic = (user.get("read") or user["write"])[0]
    topic = {"produce": RAW, "consume": RAW, "write-raw": RAW, "read-hot": HOT,
             "read-lake": RAW, "verify": RAW}.get(op, topic)
    # Derived contract is not frozen. Only send an opaque fixture to the isolated error topic.
    if op == "produce-derived":
        topic = "lc.processing.errors.v1"
    if op == "consume" and sa == "lc-flink-output":
        topic = "lc.processing.errors.v1"
    return k("-n", namespace(sa), "exec", sa, "--", "java", "-XX:ActiveProcessorCount=1",
             "-Xmx160m", "-cp", "/probe:/opt/kafka/libs/*", "KafkaProbe",
             op, topic, user.get("group", "-")).splitlines()[-1]


if __name__ == "__main__":
    owned()
    request = json.load(sys.stdin)
    if request["stage"] != "R1-03" or request["endpoint"] != "lc-kafka":
        raise ValueError("unsupported backend")
    result = probe(request["account"], request["operation"])
    if result in ("deny:TopicAuthorizationException", "deny:GroupAuthorizationException"):
        print("deny")
    elif result == "allow":
        print("allow")
    else:
        raise RuntimeError("inconclusive broker response")
