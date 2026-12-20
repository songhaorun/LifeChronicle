"""Fail without echoing matched lines or canary data."""
from pathlib import Path
import re
import subprocess

PATTERNS = [
    rb"-----BEGIN (?:[A-Z0-9 ]+ )?PRIVATE KEY-----\s+[A-Za-z0-9+/]{32}",
    rb"\b(?:gh[pousr]_[A-Za-z0-9]{36}|github_pat_[A-Za-z0-9_]{50,}|AKIA[A-Z0-9]{16})\b",
    rb"(?i)\b(?:password|passwd|api[-_]?key|access[-_]?token|client[-_]?secret)\s*[:=]\s*['\"]?[A-Za-z0-9/+_.=-]{16,}",
    rb"(?i)\b(?:postgres(?:ql)?|https?|redis)://[^/\s:@]+:[^/\s@]+@",
    rb"(?m)^\s*kind:\s*Secret\s*$",
]


def sensitive(data):
    return any(re.search(pattern, data) for pattern in PATTERNS)


def tracked():
    names = subprocess.check_output(["git", "ls-files", "-z"]).decode().split("\0")
    for name in filter(None, names):
        path = Path(name)
        if path.is_file() and not path.is_symlink() and sensitive(path.read_bytes()):
            raise RuntimeError("review potential sensitive material in " + name)
    print("Tracked-file credential scan clean")
