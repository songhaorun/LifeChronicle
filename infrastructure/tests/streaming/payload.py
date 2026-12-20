"""Construct a synthetic RawEventRecord from the phase-0 wire fixture."""
import json
import sys
import time
import yaml

from streaming import ROOT

sys.path.insert(0, str(ROOT.parent / "contract-tests"))
import generate_vectors as wire



def fixture():
    vector = json.loads((ROOT.parent / "contract-tests/vectors/phase0-v1.json").read_text())
    fields = vector["kafka_key_fields"]
    registry = yaml.safe_load((ROOT.parent / "registry/streams/app.foreground/v1.yaml").read_text())
    data = {**vector["event"], "user_id": fields[0]}
    values = [data[field] for field in registry["partitioning"]["fields"]]
    if not all(values) or values != fields:
        raise ValueError("missing or changed Registry key")
    key = wire.kafka_key(values)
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
    return {"key": key, "raw": raw, "fixture": wire.field_string(1, "synthetic")}
