#!/usr/bin/env python3
"""Authenticated service probes. Transport and authentication errors always fail."""
import json
import os
from pathlib import Path
import ssl
import subprocess
import sys
from urllib import request, error

ROOT = Path(os.environ["LC_CERTS"])
HOST = os.getenv("LC_HOST", "localhost")


def policy(account, operation, body, *, port=8181):
    ctx = ssl.create_default_context(cafile=str(ROOT / "ca.crt"))
    ctx.load_cert_chain(ROOT / (account + ".crt"), ROOT / (account + ".key"))
    method, path = {
        "decide": ("POST", "data/lc/decision/" + account),
        "policy-write": ("PUT", "policies/probe"),
        "data-dump": ("GET", "data"),
    }[operation]
    payload = json.dumps({"input": body}).encode() if method == "POST" else None
    if method == "PUT":
        payload = b"package probe\n"
    req = request.Request(f"https://{HOST}:{port}/v1/{path}", payload,
                          {"Content-Type": "application/json"}, method=method)
    with request.urlopen(req, context=ctx, timeout=3) as response:
        return json.load(response)["result"]


def authorized(account, body):
    try:
        result = policy(account, "decide", body)
        return (isinstance(result, dict) and set(result) == {"allow", "version"}
                and result["allow"] is True and result["version"] == "v1")
    except (OSError, ValueError, KeyError, TypeError):
        return False


def cache(account, *args):
    cmd = ["valkey-cli", "-c", "-e", "--raw", "--tls", "--cacert", str(ROOT / "ca.crt"),
           "--sni", HOST, "-h", HOST, "--user", account, *args]
    password = (ROOT / (account + ".password")).read_text().strip()
    p = subprocess.run(cmd, env=dict(os.environ, VALKEYCLI_AUTH=password),
                       capture_output=True, text=True, timeout=4)
    if p.returncode:
        if (p.stdout + p.stderr).strip().startswith("NOPERM "):
            raise PermissionError("NOPERM")
        raise RuntimeError("Valkey operation failed")
    return p.stdout.strip()


def probe(account, endpoint, op):
    if endpoint == "lc-opa-control":
        zone = {"lc-public-api": "public", "lc-projection": "projection"}.get(account, "private")
        body = dict(schema="v1", action="synthetic-probe", zone=zone)
        if not authorized(account, body) or policy(account, "decide", {}) != dict(version="v1", allow=False):
            raise RuntimeError("decision mismatch")
        if op != "decide":
            try:
                policy(account, op, body)
            except error.HTTPError as exc:
                if exc.code == 401 and json.load(exc)["code"] == "unauthorized":
                    return "OPA_UNAUTHORIZED"
                raise
            raise RuntimeError("unexpected API access")
        return
    prefix = {"lc-query": "query", "lc-control-api": "control", "lc-ingestion": "ingestion"}[account]
    key = prefix + ":probe"
    if cache(account, "PING") != "PONG":
        raise RuntimeError("missing authenticated response")
    if op in {"other-prefix", "flushall", "set"}:
        args = {"other-prefix": ["GET", "control:probe" if prefix != "control" else "ingestion:probe"],
                "flushall": ["FLUSHALL"], "set": ["SET", key, "bad"]}[op]
        try:
            cache(account, *args)
        except PermissionError:
            return "NOPERM"
        raise RuntimeError("unexpected cache grant")
    if op == prefix + "-cache-rw":
        ttl = int(os.getenv("CACHE_TTL_SECONDS", "60"))
        if not 1 <= ttl <= 86400:
            raise ValueError("invalid expiry")
        if cache(account, "SET", key, "fixture", "EX", str(ttl)) != "OK":
            raise RuntimeError("write failed")
    elif op != "query-cache-read":
        raise ValueError(op)
    if cache(account, "GET", key) != "fixture":
        raise RuntimeError("read mismatch")


if __name__ == "__main__":
    case = json.load(sys.stdin)
    reason = probe(case["account"], case["endpoint"], case["operation"])
    if reason:
        print("deny:" + reason, file=sys.stderr)
    print("deny" if reason else "allow")
