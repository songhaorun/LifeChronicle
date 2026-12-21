"""Prove progress after actual state restoration and a rejected upgrade."""
import copy
import json
import re
import subprocess

from flink import NS, RESOURCE, JM, TM
from streaming import apply, get, k, owned, render, until


def pods(selector):
    return get(NS, "pods", "-l", ",".join(f"{key}={v}" for key, v in selector.items()))["items"]


def status():
    return get(NS, RESOURCE).get("status", {}).get("jobStatus", {})


def checkpoint(minimum=0, bucket="lc-state"):
    job = status()
    if job.get("state") != "RUNNING":
        return None
    try:
        path = f"/api/v1/namespaces/{NS}/services/proof-rest:8081/proxy/jobs/{job['jobId']}/checkpoints"
        completed = json.loads(k("get", "--raw", path))["latest"]["completed"]
    except (subprocess.CalledProcessError, KeyError):
        return None
    if completed and completed["id"] > minimum:
        if not completed["external_path"].startswith(f"s3a://{bucket}/proof/checkpoints/"):
            raise RuntimeError("unexpected checkpoint location")
        print("completed S3 checkpoint", completed["id"], flush=True)
        return completed["id"]


def restored():
    for task in pods(TM):
        if task["status"]["phase"] != "Running":
            continue
        logs = k("-n", NS, "logs", task["metadata"]["name"], "-c", "flink-main-container")
        seen = 0
        for marker, n, total in re.findall(r"(?m)^(RESTORED|SUM) (\d+) (\d+)\s*$", logs):
            n = int(n)
            if int(total) != n * (n + 1) // 2:
                raise RuntimeError("inconsistent state")
            if marker == "RESTORED" and n > 1:
                seen = n
            if seen and n > seen:
                print("restored offset and verified sum", seen, n, total, flush=True)
                return seen


def remove():
    k("-n", NS, "delete", RESOURCE, "--timeout=180s")
    until(lambda: not pods(TM) and not pods(JM), "old deployment terminated")


def failure():
    for pod in pods(JM):
        p = subprocess.run(["kubectl", "-n", NS, "logs", pod["metadata"]["name"],
                            "-c", "flink-main-container"], capture_output=True, text=True)
        if "MissingUpgradeClass" in p.stdout and ("ClassNotFoundException" in p.stdout
                                                   or "ProgramInvocationException" in p.stdout):
            return True
    return False


def run_recovery():
    completed = until(checkpoint, "durable checkpoint")
    task, = pods(TM)
    if task["spec"]["serviceAccountName"] != "flink-task":
        raise RuntimeError("expected separate worker identity")
    k("-n", NS, "delete", "pod", task["metadata"]["name"], "--timeout=90s")
    until(restored, "worker restored with non-empty state")
    until(lambda: checkpoint(completed), "new checkpoint after worker loss")
    # A savepoint-mode suspension asks the operator to stop with a savepoint.
    k("-n", NS, "patch", RESOURCE, "--type=merge", "-p", '{"spec":{"job":{"state":"suspended"}}}')

    def saved():
        # Operator 1.16 records upgrade snapshots here even when snapshot CRs
        # replace the deprecated savepointInfo history.
        location = status().get("upgradeSavepointPath") or ""
        if location.startswith("s3a://lc-state/proof/savepoints/") and not pods(TM):
            return location

    path = until(saved, "savepoint on S3")
    print("operator completed savepoint suspension")
    remove()
    good, = [o for o in render("local") if o["kind"] == "FlinkDeployment"]
    good["spec"]["job"]["initialSavepointPath"] = path
    bad = copy.deepcopy(good)
    bad["spec"]["job"]["entryClass"] = "MissingUpgradeClass"
    apply(bad)
    until(failure, "expected invalid upgrade failure", 180)
    remove()
    # Eliminate any dependence on a running store's memory or a task-local directory.
    k("-n", NS, "rollout", "restart", "deployment/proof-storage")
    k("-n", NS, "rollout", "status", "deployment/proof-storage", "--timeout=150s")
    apply(good)
    until(restored, "savepoint rollback")
    until(checkpoint, "checkpoint after rollback")
    print("INF-C006 TaskManager recovery and rollback from persisted savepoint passed")


if __name__ == "__main__":
    owned()
    run_recovery()
