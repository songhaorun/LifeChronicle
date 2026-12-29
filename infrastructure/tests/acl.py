"""Run future service-native probes. Denials must be authenticated ACL responses."""
import argparse
import json
import re
from pathlib import Path
import subprocess
import yaml

# No names here allocate real Topics or freeze E10 contracts.
BOUNDARIES = {
    "lc-kafka": ("R1-03", ["unregistered-topic", "create-topic", "other-consumer-group"]),
    "lc-ack-db": ("R1-04", ["control-db", "ddl", "admin"]),
    "lc-control-db": ("R1-04", ["ack-db", "ddl", "admin"]),
    "lc-clickhouse": ("R1-04", ["other-db", "ddl"]),
    "lc-catalog": ("R1-04", ["other-table", "admin"]),
    "lc-objects": ("R1-04", ["other-prefix", "delete", "list-bucket"]),
    "lc-valkey": ("R1-05", ["other-prefix", "flushall"]),
    "lc-opa-control": ("R1-05", ["policy-write", "data-dump"]),
    "lc-control-api": ("R2", ["control-write", "admin"]),
    "lc-derived": ("E10-01", ["raw-topic", "publish"]),
    "lc-delay": ("E10-01", ["admin", "bypass-delay"]),
    "lc-snapshot-write": ("E10-01", ["read", "admin"]),
    "lc-snapshot-read": ("E10-01", ["publish", "admin"]),
}
EXTRA = {
    "produce-derived": ["consume", "write-raw"],
    "lake-get": ["put", "series-get"], "lake-put": ["series-put"],
    "series-put": ["lake-put", "series-get"], "tables-read": ["commit"],
    "hot-read": ["insert"], "hot-insert": ["select"],
    "query-cache-read": ["set"], "produce-registered": ["consume"],
    "consume-registered": ["produce"], "consume-hot": ["produce", "read-lake"], "consume-lake": ["produce", "read-hot"],
}


def cases():
    matrix = yaml.safe_load((Path(__file__).parents[1] / "helm/lifechronicle/matrix.yaml").read_text())
    for sa, row in matrix.items():
        for peer, scope in row["grants"].items():
            if peer in BOUNDARIES:
                stage, exclusions = BOUNDARIES[peer]
                yield stage, sa, peer, scope, "allow"
                for deny in exclusions + EXTRA.get(scope, []):
                    yield stage, sa, peer, deny, "deny"


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--list", action="store_true")
    parser.add_argument("--adapter", type=Path)
    parser.add_argument("--endpoint", choices=sorted(BOUNDARIES))
    parser.add_argument("--stage", choices=sorted({stage for stage, _ in BOUNDARIES.values()}))
    args = parser.parse_args()
    if not args.list and not args.adapter:
        parser.error("native adapter required")
    failures = []
    for stage, sa, peer, operation, expected in cases():
        if args.endpoint and args.endpoint != peer:
            continue
        if args.stage and args.stage != stage:
            continue
        request = dict(stage=stage, account=sa, endpoint=peer, operation=operation)
        if args.list:
            print(json.dumps(dict(request, expected=expected)))
            continue
        result = subprocess.run([args.adapter.resolve()], input=json.dumps(request), text=True,
                                capture_output=True, timeout=45)
        if result.returncode or result.stdout.strip() != expected:
            errors = re.findall(r"(?m)^error:[A-Za-z]+Exception$", result.stderr)
            print("native ACL mismatch or unavailable", request, errors[:1], flush=True)
            failures.append(request)
            continue
        evidence = ""
        if stage == "R1-05" and expected == "deny":
            evidence = "NOPERM" if peer == "lc-valkey" else "OPA_UNAUTHORIZED"
            if "deny:" + evidence not in result.stderr.splitlines():
                raise SystemExit("missing platform denial evidence")
        if stage == "R1-04" and expected == "deny":
            evidence = {"lc-objects": "AccessDenied", "lc-clickhouse": "ACCESS_DENIED_497"}.get(peer, "42501")
            if "deny:" + evidence not in result.stderr.splitlines():
                raise SystemExit("missing native storage denial evidence")
        if stage == "R1-03" and expected == "deny":
            evidence = ("GroupAuthorizationException" if operation == "other-consumer-group"
                        else "TopicAuthorizationException")
            if "deny:" + evidence not in result.stderr.splitlines():
                raise SystemExit("missing native denial evidence")
        print(stage, sa, peer, operation, expected, evidence)
    if failures:
        raise SystemExit(f"{len(failures)} native ACL operations failed")
