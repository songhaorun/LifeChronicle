"""Emit only bounded, single-line Application conditions from the CI sandbox."""
import json
import os
import re
import sys


def redact(message):
    text = re.sub(r"-----BEGIN [^-]+-----.*?(?:-----END [^-]+-----|$)", "[redacted]",
                  message, flags=re.S)
    text = " ".join(text.split())
    text = re.sub(r"(?i)\b[a-z][\w+.-]*://\S+", "[url]", text)
    text = re.sub(r"(?i)\b(?:basic|bearer)\s+\S+", "[redacted]", text)
    text = re.sub(
        r"""(?ix)\b[\w.-]*(?:token|password|passwd|secret|secretkey|api[-_]?key|authorization|cookie|signature|credential)[\w.-]*["']?\s*[:=]\s*(?:"[^"]*"|'[^']*'|\S+)""",
        "[redacted]", text)
    text = re.sub(r"(?i)\b(?:gh[pousr]_|github_pat_|AKIA|eyJ|xox[baprs]-)\S+|[\w+/=-]{32,}", "[redacted]", text)
    text = "".join(c for c in text if c.isprintable())
    return text.replace("::", ": :")[:400]


if __name__ == "__main__":
    expected = f"lc-r1-{os.environ['GITHUB_RUN_ID']}-{os.environ['GITHUB_RUN_ATTEMPT']}"
    if os.environ.get("GITHUB_ACTIONS") != "true" or os.environ.get("CLUSTER") != expected:
        raise SystemExit("CI only")
    app = json.load(sys.stdin)
    if app["metadata"]["name"] != "lc-root" or app["metadata"]["namespace"] != "lc-gitops":
        raise SystemExit("unexpected application")
    for condition in app.get("status", {}).get("conditions", [])[:5]:
        print("Application condition:", redact(condition.get("message", "")))
