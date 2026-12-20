"""Construct a synthetic RawEventRecord from the phase-0 wire fixture."""
import json
import sys
import time

import yaml

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

sys.path.insert(0, str(ROOT.parent / "contract-tests"))
import generate_vectors as wire


def encoded_key(fields, expected_width):
    if len(fields) != expected_width or not all(isinstance(v, str) and v for v in fields):
        raise ValueError("missing key field")
    return wire.kafka_key(fields)


def fixture():
    vector = json.loads((ROOT.parent / "contract-tests/vectors/phase0-v1.json").read_text())
    fields = vector["kafka_key_fields"]
    registry = yaml.safe_load((ROOT.parent / "registry/streams/app.foreground/v1.yaml").read_text())
    data = {**vector["event"], "user_id": fields[0]}
    values = [data[field] for field in registry["partitioning"]["fields"]]
    if not all(values) or values != fields:
        raise ValueError("missing or changed Registry key")
    key = encoded_key(values, 3)
    expected = vector["expected"]
    if key.hex() != expected["kafka_key_hex"]:
        raise ValueError("ES-C009 golden key")
    event = bytes.fromhex(vector["protobuf_event_hex"]) + wire.field_string(5, fields[0])
    now = wire.timestamp_wire(int(time.time()), 0)
    raw = (wire.field_message(1, event) + wire.field_string(2, vector["batch"]["batch_id"])
           + wire.field_message(3, now) + wire.field_message(4, now)
           + wire.field_bytes(5, bytes.fromhex(expected["submitted_sha256_hex"]))
           + wire.field_bytes(6, bytes.fromhex(expected["canonical_sha256_hex"]))
           + wire.field_string(7, "synthetic"))
    return {"key": key, "raw": raw, "error-key": encoded_key(["lc.raw.events.v1", "0"], 2),
            "fixture": wire.field_string(1, "synthetic")}
