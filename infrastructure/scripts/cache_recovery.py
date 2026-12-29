"""Cross-store test only. No Service, admin account or production access."""
import hashlib
import json
from pathlib import Path
from secrets import token_hex
import subprocess
import tempfile

from streaming import LOCK, k, owned, wait

NS = "lc-storage"
NAME = "authority-cache"
MATERIAL = "lc-valkey-platform"


def verify(read_authority):
    owned()
    password = token_hex(32)
    digest = hashlib.sha256(password.encode()).hexdigest()
    with tempfile.TemporaryDirectory() as tmp:
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                        "-subj", "/CN=localhost", "-addext", "subjectAltName=DNS:localhost",
                        "-keyout", "tls.key", "-out", "tls.crt"], cwd=tmp, check=True, capture_output=True)
        files = {f: Path(tmp, f).read_text() for f in ("tls.key", "tls.crt")}
    files["users.acl"] = ("user default off resetpass -@all\n"
                          f"user fixture on #{digest} ~probe:* -@all +get +set +dbsize\n")
    # Use create, never replace an existing Secret.
    k("-n", NS, "create", "-f", "-", data=json.dumps(dict(
        apiVersion="v1", kind="Secret", metadata=dict(name=MATERIAL), stringData=files)))
    container = dict(name="cache", image=LOCK["platformProbes"]["valkey"]["image"],
                     command=["valkey-server", "--bind", "127.0.0.1", "--port", "0", "--tls-port", "6379",
                              "--tls-cert-file", "/tls/tls.crt", "--tls-key-file", "/tls/tls.key",
                              "--tls-ca-cert-file", "/tls/tls.crt", "--tls-auth-clients", "no",
                              "--aclfile", "/tls/users.acl", "--save", "", "--appendonly", "no",
                              "--maxmemory", "32mb", "--maxmemory-policy", "allkeys-lru"],
                     resources=dict(requests=dict(cpu="10m", memory="32Mi"),
                                    limits=dict(cpu="250m", memory="96Mi")),
                     securityContext=dict(allowPrivilegeEscalation=False, readOnlyRootFilesystem=True,
                                          capabilities={"drop": ["ALL"]}),
                     volumeMounts=[dict(name="tls", mountPath="/tls", readOnly=True)])
    spec = dict(serviceAccountName="lc-valkey", automountServiceAccountToken=False,
                securityContext=dict(runAsNonRoot=True, runAsUser=10001, seccompProfile=dict(type="RuntimeDefault")),
                volumes=[dict(name="tls", secret=dict(secretName=MATERIAL))], containers=[container])

    def launch():
        k("-n", NS, "create", "-f", "-", data=json.dumps(dict(
            apiVersion="v1", kind="Pod", metadata=dict(name=NAME, labels={"lifechronicle.io/sa":"lc-valkey"}),
            spec=spec)))
        wait(NS, "pod/"+NAME, timeout=120)

    def cache(*args):
        return k("-n", NS, "exec", "-i", NAME, "--", "sh", "-c",
                 'export VALKEYCLI_AUTH=$(cat); exec valkey-cli -e --raw --tls --sni localhost '
                 '--cacert /tls/tls.crt --user fixture "$@"', "probe", *args, data=password)

    def snapshot():
        value = read_authority()
        if not value:
            raise RuntimeError("authority unavailable")
        return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()

    def populate(value):
        if cache("SET", "probe:snapshot", value, "EX", "300") != "OK" or cache("GET", "probe:snapshot") != value:
            raise RuntimeError("synthetic cache mismatch")

    try:
        launch()
        original = snapshot()
        populate(original)
        k("-n", NS, "delete", "pod", NAME, "--wait=true")
        launch()
        if cache("DBSIZE") != "0":
            raise RuntimeError("cache did not clear")
        restored = snapshot()
        if restored != original:
            raise RuntimeError("authoritative state changed")
        populate(restored)
        print("R1-05 cold cache rebuilt from unchanged authority")
    finally:
        k("-n", NS, "delete", "pod", NAME, "--ignore-not-found")
        k("-n", NS, "delete", "secret", MATERIAL)
