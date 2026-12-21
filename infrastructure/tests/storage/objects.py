"""In-cluster bootstrap and native S3 operations."""
import json
from pathlib import Path
import subprocess

import boto3
from botocore.config import Config

URL = "https://objects.lc-storage.svc:9000"
KEYS = Path("/keys")
SERIES = "series/raw/probe"
LAKE = "warehouse/events/probe"
OTHER = "restricted/probe"
DATA = b"synthetic-v1"
BUCKETS = ("bronze", "silver", "gold", "flink-state", "temporal-export", "backup", "backup-ledger", "backup-catalog")
RULES = {
    "lc-ingestion": ("bronze/series/raw/", ["PutObject"]),
    "lc-lake-sink": ("bronze/warehouse/events/", ["PutObject", "GetObject"]),
    "lc-cold-query": ("bronze/warehouse/events/", ["GetObject"]),
    "state": ("flink-state/proof/", ["GetObject", "PutObject", "DeleteObject", "AbortMultipartUpload"]),
}
for database in ("ledger", "catalog"):
    prefix = f"backup-{database}/postgres/"
    RULES["archive-" + database] = (prefix, ["GetObject", "PutObject", "AbortMultipartUpload"])
    RULES["restore-" + database] = (prefix, ["GetObject"])


def key(name):
    return (KEYS / name).read_text()


def client(user):
    return boto3.client("s3", endpoint_url=URL, aws_access_key_id=user,
                        aws_secret_access_key=key(user), verify="/keys/ca.crt",
                        region_name="us-east-1", config=Config(s3={"addressing_style": "path"},
                        connect_timeout=4, read_timeout=8, retries={"max_attempts": 1}))


def policy(name):
    path, actions = RULES[name]
    arn = "arn:aws:s3:::"
    rules = [dict(Effect="Allow", Action=["s3:" + a for a in actions], Resource=[arn + path + "*"])]
    if name == "state" or name.startswith(("archive-", "restore-")):
        bucket = path.split("/", 1)[0]
        rules.extend([dict(Effect="Allow", Action=["s3:ListBucket"], Resource=[arn + bucket]),
                      dict(Effect="Allow", Action=["s3:GetBucketLocation"], Resource=[arn + bucket])])
    return {"Version": "2012-10-17", "Statement": rules}


def bootstrap():
    print("Preparing eight versioned buckets", flush=True)
    s = client("platform")
    for b in BUCKETS:
        s.create_bucket(Bucket=b)
        s.put_bucket_versioning(Bucket=b, VersioningConfiguration={"Status": "Enabled"})
        s.put_bucket_encryption(Bucket=b, ServerSideEncryptionConfiguration={"Rules": [
            {"ApplyServerSideEncryptionByDefault": {"SSEAlgorithm": "AES256"}}]})
        s.put_bucket_lifecycle_configuration(Bucket=b, LifecycleConfiguration={"Rules": [
            dict(ID="scratch", Status="Enabled", Filter={"Prefix": "_scratch/"},
                 Expiration={"Days": 7})]})
        assert s.get_bucket_versioning(Bucket=b)["Status"] == "Enabled"
        assert s.get_bucket_lifecycle_configuration(Bucket=b)["Rules"][0]["Status"] == "Enabled"
    for b, path in [("bronze", SERIES), ("bronze", LAKE), ("bronze", OTHER), ("silver", LAKE)]:
        s.put_object(Bucket=b, Key=path, Body=DATA)
        verify(s, path, b)
    home = Path("/tmp/mc")
    (home / "certs/CAs").mkdir(parents=True, exist_ok=True)
    (home / "certs/CAs/ca.crt").write_text(key("ca.crt"))
    (home / "config.json").write_text(json.dumps({"version": "10", "aliases": {"local": dict(
        url=URL, accessKey="platform", secretKey=key("platform"), api="S3v4", path="on")}}))

    def mc(*args, data=None):
        proc = subprocess.run(["mc", "--config-dir", home, "admin", *args], input=data,
                              capture_output=True, text=True)
        if proc.returncode:
            raise RuntimeError("mc " + args[1])

    for name in RULES:
        path = home / (name + ".json")
        path.write_text(json.dumps(policy(name)))
        mc("user", "add", "local", name, data=key(name) + "\n")
        mc("policy", "create", "local", name, path)
        mc("policy", "attach", "local", name, "--user", name)


def verify(s, path, bucket="bronze"):
    result = s.get_object(Bucket=bucket, Key=path)
    assert result["Body"].read() == DATA
    assert result["ServerSideEncryption"] == "AES256" and result["VersionId"] not in ("", "null")
    return result["VersionId"]


def probe(user, op):
    s = client(user)
    path = SERIES if user == "lc-ingestion" else LAKE
    if op == "list-bucket":
        s.list_objects_v2(Bucket="bronze")
    elif op == "delete":
        s.delete_object(Bucket="bronze", Key=path)
    elif op in ("series-get", "lake-get"):
        verify(s, SERIES if op == "series-get" else LAKE)
    elif op in ("other-prefix", "cross-bucket") and user == "lc-cold-query":
        verify(s, OTHER if op == "other-prefix" else LAKE, "bronze" if op == "other-prefix" else "silver")
    else:
        target = {"other-prefix": OTHER, "series-put": SERIES, "lake-put": LAKE,
                  "put": LAKE, "cross-bucket": LAKE}[op]
        response = s.put_object(Bucket="silver" if op == "cross-bucket" else "bronze",
                                Key=target, Body=DATA)
        assert response["VersionId"] and response["ServerSideEncryption"] == "AES256"
        return response["VersionId"]
