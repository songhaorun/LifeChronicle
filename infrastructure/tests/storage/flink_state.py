"""Reuse the R1-03 job and checkpoint verifier against the R1-04 bucket."""
import sys
from cluster import HERE, NS
sys.path.insert(0, str(HERE.parent / "streaming"))
import flink
import recovery
from streaming import apply, get, install, k, policy, render, rule, until


def verify(keys):
    install("flinkOperator")
    flink.permissions()
    flink.private("proof-state", {"access": "state", "secret": keys["state"]})
    flink.files(keys["ca.crt"].encode())
    server = {"lifechronicle.io/sa": "lc-objects"}
    peers = [flink.JM, flink.TM]
    for index, sel in enumerate(peers):
        apply(policy(flink.NS, "checkpoint-" + str(index), sel, [rule("to", NS, server, 9000)]))
    apply(policy(NS, "checkpoint", server, [], [rule("from", flink.NS, sel, 9000) for sel in peers]))
    job, = [o for o in render("local") if o["kind"] == "FlinkDeployment"]
    conf = job["spec"]["flinkConfiguration"]
    conf["s3.endpoint"] = "https://objects.lc-storage.svc:9000"
    for field in ("high-availability.storageDir", "execution.checkpointing.dir",
                  "execution.checkpointing.savepoint-dir"):
        conf[field] = conf[field].replace("s3a://lc-state/", "s3a://flink-state/")
    apply(job)
    until(lambda: recovery.status().get("state") == "RUNNING", "Flink on MinIO", 240)
    until(lambda: recovery.checkpoint(bucket="flink-state"), "checkpoint on MinIO")
    k("-n", flink.NS, "patch", flink.RESOURCE, "--type=merge", "-p", '{"spec":{"job":{"state":"suspended"}}}')
    until(lambda: (recovery.status().get("upgradeSavepointPath") or "").startswith(
          "s3a://flink-state/proof/savepoints/") and not recovery.pods(flink.TM), "savepoint on MinIO")
    print("INF-C006 MinIO checkpoint and savepoint verified")
