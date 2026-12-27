"""Stage signed candidates on loopback before promotion. No live admin API."""
from contextlib import contextmanager
import json
from pathlib import Path
import shutil
import subprocess
import time

import adapter

adapter.HOST = "localhost"
BODY = dict(schema="v1", action="synthetic-probe", zone="public")


@contextmanager
def candidate(path):
    # A unique loopback port keeps failed candidates off the active endpoint.
    cmd = ["opa", "run", "-s", "-a", "127.0.0.1:18181", "--authentication=tls",
           "--authorization=basic", "--tls-cert-file=server.crt", "--tls-private-key-file=server.key",
           "--tls-ca-cert-file=ca.crt", "--verification-key=verify.pem", "-b", path,
           "--log-level=error"]
    proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        for _ in range(60):
            if proc.poll() is not None:
                raise RuntimeError("candidate rejected at load")
            try:
                response = adapter.policy("lc-public-api", "decide", BODY, port=18181)
                break
            except OSError:
                time.sleep(.1)
        else:
            raise TimeoutError("candidate readiness")
        if response != {"version": "v1", "allow": True}:
            raise ValueError("decision contract mismatch")
        yield
    finally:
        proc.terminate()
        proc.wait(timeout=10)


def build(source, name):
    return subprocess.run(["opa", "build", "-b", "-r", name, "--signing-key", "signing.key",
                           "-o", name+".tar.gz", source], capture_output=True)


def verify(source):
    shutil.copytree(source, "next")
    rule = Path("next/decision.rego")
    original = rule.read_text()
    rule.write_text("package lc\ninvalid := {")
    invalid = build("next", "invalid")
    if not invalid.returncode or b"rego_parse_error" not in invalid.stderr + invalid.stdout:
        raise RuntimeError("invalid Rego not rejected")
    rule.write_text(original.replace('"version": "v1"', '"version": "v2"'))
    build("next", "schema2").check_returncode()
    try:
        with candidate("schema2.tar.gz"):
            raise RuntimeError("incompatible decision promoted")
    except ValueError as exc:
        if str(exc) != "decision contract mismatch":
            raise
    if not adapter.authorized("lc-public-api", BODY):
        raise RuntimeError("active revision unavailable")
    # New revision revokes only private synthetic probes. Verify the old grant on rollback.
    rule.write_text(original.replace("eligible(zone) if {", 'eligible(zone) if {\n zone != "private"'))
    build("next", "revision2").check_returncode()
    for path, allow in [("revision2.tar.gz", False), ("bundle.tar.gz", True)]:
        with candidate(path):
            response = adapter.policy("lc-query", "decide", dict(BODY, zone="private"), port=18181)
            if response != {"version": "v1", "allow": allow}:
                raise RuntimeError("rollback behavior mismatch")
            with subprocess.Popen(["tar", "xOf", path, "/.manifest"], stdout=subprocess.PIPE,
                                  stderr=subprocess.DEVNULL) as tar:
                revision = json.load(tar.stdout)["revision"]
            print("verified signed policy revision", revision)


if __name__ == "__main__":
    import sys
    verify(sys.argv[1])
