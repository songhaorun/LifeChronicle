#!/usr/bin/env python3
import json
import re
import sys
import subprocess
from cluster import owned, invoke, MATRIX

owned()
req = json.load(sys.stdin)
sa, endpoint, op = [req[k] for k in ("account", "endpoint", "operation")]
assert req["stage"] == "R1-04" and endpoint in MATRIX[sa]["grants"]
try:
    result = invoke(sa, "python", "/suite/native.py", sa, endpoint, op)
except subprocess.CalledProcessError as error:
    category = {134: "Abort", 137: "Killed", 139: "SegmentationFault"}.get(error.returncode, "PodExec")
    print("error:" + category + "Exception", file=sys.stderr)
    raise SystemExit(1) from None
if result.startswith("allow:"):
    version = result.partition(":")[2]
    assert op in ("series-put", "lake-put") and re.fullmatch("[0-9a-f-]{36}", version)
    assert invoke("lc-objects", "python", "-c",
                  "import objects as o; o.URL='https://localhost:9000'; "
                  "print(o.verify(o.client('platform'), o." +
                  ("LAKE" if op == "lake-put" else "SERIES") + "))") == version
    result = "allow"
if result in ("deny:AccessDenied", "deny:42501", "deny:ACCESS_DENIED_497"):
    print(result, file=sys.stderr)
    print("deny")
elif result == "allow":
    print(result)
else:
    print("error:UnexpectedResponseException", file=sys.stderr)
    raise SystemExit(1)
