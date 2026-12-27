"""Compile the cache-only ACL from externally provisioned per-principal passwords."""
import argparse
import hashlib
from pathlib import Path


def rules(directory):
    identities = {"lc-query": ("query", "+get"), "lc-control-api": ("control", "+get +set"),
                  "lc-ingestion": ("ingestion", "+get +set"), "seed": ("query", "+set")}
    seen = set()
    lines = ["user default off resetpass -@all"]
    for account, (prefix, grants) in identities.items():
        raw = (directory / (account + ".password")).read_bytes().rstrip(b"\n")
        if len(raw) < 32 or raw in seen or any(c < 33 or c > 126 for c in raw):
            raise ValueError("invalid or shared cache credential")
        seen.add(raw)
        digest = hashlib.sha256(raw).hexdigest()
        lines.append(f"user {account} on #{digest} ~{prefix}:* -@all +ping {grants}")
    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("directory", type=Path)
    print(rules(parser.parse_args().directory), end="")
