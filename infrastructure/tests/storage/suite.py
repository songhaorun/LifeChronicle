import base64
import os
import secrets

from cluster import (NS, apply, cases, cert, credential, invoke, k, ns, owned, pod,
                     resource, run, secret)


def objects():
    users = ["lc-ingestion", "lc-lake-sink", "lc-cold-query"]
    server = "lc-objects"
    keys = cert("objects.lc-storage.svc")
    keys.update({name: credential() for name in [*users, "platform", "archive-ledger", "archive-catalog",
                                               "restore-ledger", "restore-catalog", "state"]})
    keys.update(user="platform", kms="local:" + base64.b64encode(secrets.token_bytes(32)).decode())
    secret(server, keys)
    apply(resource("PersistentVolumeClaim", server, spec=dict(accessModes=["ReadWriteOnce"],
                   resources={"requests": {"storage": "4Gi"}})),
          resource("Service", "objects", spec=dict(selector={"lifechronicle.io/sa": server},
                   ports=[dict(port=9000)])))

    def start():
        pod(server, ["minio", "server", "--certs-dir", "/keys", "/data"], True,
            {"MINIO_BROWSER": "off", "MINIO_ROOT_USER_FILE": "/keys/user",
             "MINIO_ROOT_PASSWORD_FILE": "/keys/platform", "MINIO_KMS_SECRET_KEY_FILE": "/keys/kms"})

    start()
    admin = "import objects as o; o.URL='https://localhost:9000'; "
    invoke(server, "python", "-c", admin + "o.bootstrap()")
    for sa in users:
        secret(sa, {sa: keys[sa], "ca.crt": keys["ca.crt"]})
        pod(sa)
    cases(server)
    for sa in users:
        assert invoke(sa, "python", "/suite/native.py", sa, server, "cross-bucket") == "deny:AccessDenied"
    check = admin + "print([o.verify(o.client('platform'), p) for p in (o.SERIES, o.LAKE, o.OTHER)])"
    versions = invoke(server, "python", "-c", check)
    k("-n", NS, "delete", "pod", server)
    start()
    assert invoke(server, "python", "-c", check) == versions
    print("INF-C005 S3 TLS, SSE, versions and three object contents verified")
    def restart_objects():
        k("-n", NS, "delete", "pod", server)
        start()
    return keys, restart_objects


if __name__ == "__main__":
    owned()
    run("kind", "load", "docker-image", "storage:" + os.environ["REVISION"], "--name", os.environ["CLUSTER"])
    from platforms import gitops
    if os.environ["COMPONENT"] == "hot":
        import clickhouse
        clickhouse.verify()
        gitops("hot")
        raise SystemExit(0)
    import postgres
    keys, restart_objects = objects()
    specs = postgres.setup(keys)
    from cluster import isolation
    isolation([("control-pool", 5432, "lc-control-api"), ("ack-pool", 5432, "lc-ingestion"),
               ("catalog-rw", 5432, "lc-cold-query"), ("objects", 9000, "lc-lake-sink")])
    import flink_state
    checks = {
        "control": lambda: cases("lc-control-db"),
        "ack": lambda: cases("lc-ack-db"),
        "pitr": lambda: postgres.pitr(keys, specs["ledger"]),
        "lake": lambda: postgres.lake(keys, specs["catalog"], restart_objects),
        "flink": lambda: flink_state.verify(keys),
        "gitops": lambda: gitops("ledger"),
    }
    failed = []
    for name, check in checks.items():
        print("Running", name)
        try:
            check()
        except Exception as exc:
            import traceback
            traceback.print_exc()
            failed.append(name)
    if failed:
        raise RuntimeError("storage acceptance failed: " + ", ".join(failed))
