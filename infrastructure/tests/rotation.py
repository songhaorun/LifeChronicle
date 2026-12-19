"""Never serialize private material to logs, files, argv or test failures."""
import base64
import json
import os
from pathlib import Path
import secrets
import subprocess
import tempfile
import time
import privacy


def eventually(predicate, label):
    deadline = time.monotonic() + 160
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(3)
    raise TimeoutError(label)


def certificates(k):
    def read():
        tls = k("-n", "lc-control", "get", "secret", "lc-control-tls", "-o", "json")
        return json.loads(tls)["data"]

    def verify(data):
        root = k("-n", "lc-control", "get", "secret", "lc-root-ca", "-o", "jsonpath={.data.tls\\.crt}")
        with tempfile.TemporaryDirectory() as folder:
            ca = Path(folder) / "ca.pem"
            ca.write_bytes(base64.b64decode(root))
            leaf = base64.b64decode(data["tls.crt"])
            command = ["openssl", "verify", "-CAfile", ca, "-verify_hostname", "lc-control-api.lc-control.svc"]
            subprocess.run(command, input=leaf, check=True, capture_output=True)
            expired = subprocess.run(command + ["-attime", str(int(time.time()) + 10800)],
                                     input=leaf, capture_output=True)
            if not expired.returncode or b"certificate has expired" not in expired.stderr:
                raise RuntimeError("expected expired leaf rejection")
    old = read()
    verify(old)
    args = ("-n", "lc-control", "patch", "certificate", "lc-control-api", "--type=merge", "-p")
    # Force cert-manager to reconcile a changed SAN without waiting for wall time.
    k(*args, '{"spec":{"dnsNames":["lc-control-api.lc-control.svc","rotation.lc-control.svc"]}}')
    eventually(lambda: all(read()[key] != old[key] for key in ("tls.key", "tls.crt")), "reissue")
    new = read()
    verify(new)
    k(*args, '{"spec":{"dnsNames":["lc-control-api.lc-control.svc"]}}')
    eventually(lambda: read()["tls.crt"] != new["tls.crt"], "restore certificate")
    verify(read())
    if not k("-n", "lc-control", "get", "certificate", "lc-control-api", "-o", "jsonpath={.status.renewalTime}"):
        raise RuntimeError("missing scheduled renewal")
    print("Trust chain, key rotation, scheduled renewal and expiry OK", flush=True)


AUTH = """
import hmac, pathlib, sys
def accept(candidate):
    return any(candidate and hmac.compare_digest(candidate, pathlib.Path('/auth', key).read_text())
               for key in ('active', 'previous'))
print(''.join('1' if accept(line.strip()) else '0' for line in sys.stdin))
"""


def credentials(k):
    ns = ("-n", "lc-edge")
    source = "lc-gateway-source"
    old = base64.b64decode(k(*ns, "get", "secret", source, "-o", "jsonpath={.data.active}")).decode()
    new, decoy = secrets.token_hex(32), secrets.token_hex(32)

    def state():
        return k(*ns, "exec", "-i", "lc-gateway", "--", "python", "-c", AUTH,
                 data="\n".join([old, new, decoy]) + "\n")

    def rotate(previous):
        k(*ns, "patch", "secret", source, "--type=merge", "--patch-file=/dev/stdin",
          data=json.dumps({"stringData": {"active": new, "previous": previous}}))
        k(*ns, "annotate", "externalsecret", "lc-gateway", "force-sync=" + str(time.time_ns()), "--overwrite")

    if state() != "100":
        raise RuntimeError("initial injection")
    rotate(old)
    eventually(lambda: state() == "110", "credential overlap")
    rotate("")
    eventually(lambda: state() == "010", "credential revocation")
    print("INF-C015 local mounted credential overlap and revocation OK", flush=True)
    scan(k, [old, new, decoy])


def scan(k, canaries):
    needles = canaries + [base64.b64encode(v.encode()).decode() for v in canaries]
    def inspect(content):
        if any(n in content for n in needles) or privacy.sensitive(content.encode()):
            raise RuntimeError("sensitive material detected")
    inspect((Path(os.environ["KUBECONFIG"]).parent / "smoke.json").read_text())
    for ns in ("lc-control", "lc-edge", "lc-gitops"):
        pods = json.loads(k("-n", ns, "get", "pods", "-o", "json"))["items"]
        for pod in pods:
            inspect(k("-n", ns, "logs", pod["metadata"]["name"], "--all-containers=true"))
    print("INF-C009 local logs and smoke report canary scan clean")
