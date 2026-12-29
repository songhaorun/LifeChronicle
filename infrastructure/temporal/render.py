"""Render isolated CNPG persistence and a checksum-verified upstream chart."""
import argparse
import hashlib
from pathlib import Path
import subprocess
import sys

import yaml

ROOT = Path(__file__).resolve().parents[1]
LOCK = yaml.safe_load((ROOT / "versions.yaml").read_text())
TEMPORAL = LOCK["platformProbes"]["temporal"]


def persistence(profile):
    roles = []
    for db in ("temporal", "temporal_visibility"):
        roles.append(dict(name=db, ensure="present", login=True,
                          passwordSecret=dict(name=db.replace("_", "-")+"-login")))
    spec = dict(imageName=LOCK["storage"]["postgres"], instances=profile["instances"],
                storage=dict(size=profile["size"]), managed=dict(roles=roles),
                postgresql=dict(parameters=dict(ssl_min_protocol_version="TLSv1.3",
                                                max_connections="200", log_min_error_statement="panic"),
                                pg_hba=["hostnossl all all all reject",
                                        "hostssl sameuser temporal,temporal_visibility all scram-sha-256",
                                        "hostssl all temporal,temporal_visibility all reject"]),
                bootstrap=dict(initdb=dict(database="workflow_admin", owner="workflow_admin")),
                affinity=dict(podAntiAffinityType="required" if profile["instances"] > 1 else "preferred"))
    spec["backup"] = dict(barmanObjectStore=dict(
        destinationPath="s3://backup-workflows/postgres/", endpointURL="https://objects.lc-storage.svc:9000",
        endpointCA=dict(name="archive-workflows", key="ca.crt"),
        s3Credentials=dict(accessKeyId=dict(name="archive-workflows", key="id"),
                           secretAccessKey=dict(name="archive-workflows", key="key")),
        wal=dict(compression="gzip")))
    for kind, name, body in [
        ("Cluster", "workflows", spec),
        ("ScheduledBackup", "workflows-nightly", dict(schedule="0 0 3 * * *", cluster=dict(name="workflows"))),
        *[("Database", r["name"].replace("_", "-"),
           dict(name=r["name"], owner=r["name"], cluster=dict(name="workflows"))) for r in roles],
    ]:
        yield dict(apiVersion="postgresql.cnpg.io/v1", kind=kind,
                   metadata=dict(namespace="lc-storage", name=name), spec=body)


def render(chart, env):
    if hashlib.sha256(chart.read_bytes()).hexdigest() != TEMPORAL["sha256"]:
        raise ValueError("Temporal chart digest mismatch")
    profile = yaml.safe_load((ROOT / "environments" / env / "storage.yaml").read_text())
    yield from persistence(profile)
    values = yaml.safe_load(Path(__file__).with_name("values.yaml").read_text())
    values["server"]["replicaCount"] = profile["instances"]
    for component, key in (("server", "server"), ("admintools", "admin")):
        repo, tag = TEMPORAL[key].split(":", 1)
        values[component]["image"] = dict(repository=repo, tag=tag)
    output = subprocess.run(["helm", "template", "workflows", chart, "-n", "lc-storage",
                             "--kube-version", LOCK["kubectl"], "--skip-tests", "-f", "-"],
                            input=yaml.safe_dump(values), capture_output=True, text=True)
    if output.returncode:
        raise ValueError(output.stderr)
    for obj in yaml.safe_load_all(output.stdout):
        if not obj:
            continue
        if obj["kind"] in ("Deployment", "Job"):
            pod = obj["spec"]["template"]["spec"]
            pod["automountServiceAccountToken"] = False
            for c in pod.get("initContainers", []) + pod["containers"]:
                if c["image"] not in (TEMPORAL["server"], TEMPORAL["admin"]):
                    raise ValueError("unlocked image")
        yield obj


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--runtime", action="store_true")
    parser.add_argument("chart", type=Path)
    parser.add_argument("environment", choices=["local", "development", "staging", "production"])
    args = parser.parse_args()
    objects = list(render(args.chart, args.environment))
    if args.runtime:
        objects = [o for o in objects if o["kind"] in ("Deployment", "ConfigMap", "Service")]
    yaml.safe_dump_all(objects, sys.stdout, default_style=None, width=120)
