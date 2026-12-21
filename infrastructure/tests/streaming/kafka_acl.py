#!/usr/bin/env python3
"""Protocol adapter: only native Topic/GroupAuthorizationException means deny."""
import base64
import json
import re
from pathlib import Path
import sys

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
from streaming import CHART, PROCESS, STREAM, k, owned

from payload import fixture

CLIENTS = yaml.safe_load((CHART / "clients.yaml").read_text())
RAW = "lc.raw.events.v1"
HOT = "lc.device.latest-state.v1"


def namespace(sa):
    return STREAM if sa == "lc-ingestion" else PROCESS


def probe(sa, op, offset=-1, value=None):
    user = CLIENTS[sa]
    topic = (user.get("read") or user["write"])[0]
    topic = {"produce": RAW, "consume": RAW, "write-raw": RAW, "read-hot": HOT,
             "read-lake": RAW, "verify": RAW}.get(op, topic)
    if op == "inspect":
        topic = ",".join(user.get("read") or user["write"])
    # Derived contract is not frozen. Only send an opaque fixture to the isolated error topic.
    if op == "produce-derived":
        topic = "lc.processing.errors.v1"
    if op == "consume" and sa == "lc-flink-output":
        topic = "lc.processing.errors.v1"
    if value is None and op in ("produce-registered", "produce", "write-raw"):
        value = fixture()["raw"]
    data = base64.b64encode(value or b"").decode()
    return k("-n", namespace(sa), "exec", "-i", sa, "--", "java", "-XX:ActiveProcessorCount=1",
             "-Xmx160m", "-cp", "/probe:/opt/kafka/libs/*", "KafkaProbe",
             op, topic, user.get("group", "-"), str(offset), data=data).splitlines()[-1]


def verdict(result, operation):
    required = ("GroupAuthorizationException" if operation == "other-consumer-group"
                else "TopicAuthorizationException")
    if result == "deny:" + required:
        return "deny"
    if result == "allow" or re.fullmatch(r"ack:[0-9]+", result):
        return "allow"
    raise RuntimeError("inconclusive broker response")


if __name__ == "__main__":
    owned()
    request = json.load(sys.stdin)
    if request["stage"] != "R1-03" or request["endpoint"] != "lc-kafka":
        raise ValueError("unsupported backend")
    result = probe(request["account"], request["operation"])
    if re.fullmatch(r"error:[a-zA-Z]+Exception", result):
        print(result, file=sys.stderr)
    outcome = verdict(result, request["operation"])
    if outcome == "deny":
        print(result, file=sys.stderr)
    print(outcome)
