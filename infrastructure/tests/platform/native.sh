#!/usr/bin/env bash
set -euo pipefail
umask 077
root=$PWD/infrastructure
export LC_CERTS
LC_CERTS=$(mktemp -d)
cd "$LC_CERTS"
cleanup() {
  for pid in ${opa_pid:-} ${cache_pid:-}; do
    kill "$pid" 2>/dev/null || true
    wait "$pid" || true
  done
  rm -rf -- "$LC_CERTS"
}
trap cleanup EXIT
openssl req -x509 -newkey rsa:2048 -nodes -days 1 -subj /CN=test-ca -keyout ca.key -out ca.crt 2>/dev/null
for id in server cache lc-ingestion lc-control-api lc-projection lc-query lc-public-api; do
  openssl req -newkey rsa:2048 -nodes -subj "/CN=$id" -out req -keyout "$id.key" 2>/dev/null
  : > ext
  if [ "$id" = server ]; then echo subjectAltName=DNS:localhost,DNS:lc-opa-control.lc-control.svc > ext; fi
  if [ "$id" = cache ]; then echo subjectAltName=DNS:localhost,DNS:lc-valkey.lc-storage.svc > ext; fi
  openssl x509 -req -in req -CA ca.crt -CAkey ca.key -CAcreateserial -days 1 -extfile ext -out "$id.crt"
done
python "$root/tests/platform/test_client.py"
opa test "$root/opa" --coverage --threshold 95 > coverage.json
openssl genrsa -out signing.key 2048 2>/dev/null
openssl rsa -in signing.key -pubout -out verify.pem
opa build -b -r "$(git -C "$root" rev-parse HEAD)" --signing-key signing.key "$root/opa/policy"
openssl genrsa -out wrong.key 2048 2>/dev/null
openssl rsa -in wrong.key -pubout -out wrong.pem
mkdir modified
tar xf bundle.tar.gz -C modified
sed -i s/synthetic-probe/untrusted/ modified/decision.rego
tar czf tampered.tar.gz -C modified .manifest .signatures.json authz.rego decision.rego
opa run --verification-key verify.pem -b bundle.tar.gz </dev/null >/dev/null
if opa run --verification-key wrong.pem -b bundle.tar.gz </dev/null >wrong.log 2>&1; then exit 1; fi
if opa run --verification-key verify.pem -b tampered.tar.gz </dev/null >bad.log 2>&1; then exit 1; fi
grep -q "failed to verify JWT signature" wrong.log
grep -q "decision.rego: digest mismatch" bad.log
if [ "${LC_KIND:-}" != yes ]; then
opa run -s -a 127.0.0.1:8181 --authentication=tls --authorization=basic \
  --tls-cert-file server.crt --tls-private-key-file server.key --tls-ca-cert-file ca.crt \
  --verification-key verify.pem -b bundle.tar.gz --log-level error &
opa_pid=$!
fi
for id in lc-query lc-control-api lc-ingestion seed; do
  openssl rand -hex 32 > "$id.password"
done
python "$root/valkey/acl.py" . > users.acl
if [ "${LC_KIND:-}" = yes ]; then
  sed -e 's/bind 127.0.0.1/bind 0.0.0.0/' -e 's/server\./cache./' "$root/valkey/cache.conf" > cache.conf
  python "$root/tests/platform/cluster.py" setup
  kubectl -n lc-storage exec -i lc-valkey -- sh -c 'export VALKEYCLI_AUTH=$(cat); valkey-cli -e --tls --cacert ca.crt --sni localhost --user seed SET query:probe fixture EX 600' <seed.password
  python "$root/tests/acl.py" --stage R1-05 --adapter "$root/tests/platform/cluster.py"
  python "$root/tests/platform/cluster.py" restart
  kubectl -n lc-storage exec -i lc-valkey -- sh -c 'export VALKEYCLI_AUTH=$(cat); valkey-cli -e --tls --cacert ca.crt --sni localhost --user seed SET query:probe fixture EX 600' <seed.password
  python "$root/tests/acl.py" --stage R1-05 --endpoint lc-valkey --adapter "$root/tests/platform/cluster.py"
  python "$root/tests/platform/egress.py"
  PYTHONPATH="$root/scripts" python -u "$root/tests/platform/failover.py"
  exit 0
fi
valkey-server "$root/valkey/cache.conf" > server.log &
cache_pid=$!
sleep 1
export PYTHONPATH="$root/tests/platform"
python "$root/tests/platform/bundles.py" "$root/opa/policy"
python - <<'PY'
from adapter import cache, policy
assert cache("seed", "SET", "query:probe", "fixture", "EX", "120") == "OK"
assert policy("lc-query", "decide", {})["allow"] is False
for args in [("DEL","query:probe"), ("MGET","query:probe","control:probe"),
             ("EVAL","return 1","0"), ("CONFIG","GET","port"),
             *(("GET", x+":probe") for x in ("session","nonce","rate","ingestion"))]:
    try:
        cache("lc-query", *args)
    except PermissionError:
        continue
    raise RuntimeError("query ACL violation")
PY
python "$root/tests/acl.py" --stage R1-05 --adapter "$root/tests/platform/adapter.py"
# Stop both services and exercise the caller while no policy endpoint exists.
kill "$opa_pid" "$cache_pid"
wait "$opa_pid" || true
wait "$cache_pid" || true
opa_pid=
cache_pid=
python - <<'PY'
from adapter import authorized
assert not authorized("lc-projection", dict(schema="v1", action="synthetic-probe", zone="projection"))
PY
# Only the new credential may connect after this cold restart.
mv lc-query.password old.password
openssl rand -hex 32 > lc-query.password
python "$root/valkey/acl.py" . > users.acl
valkey-server "$root/valkey/cache.conf" > restarted.log &
cache_pid=$!
sleep 1
if VALKEYCLI_AUTH=$(cat old.password) valkey-cli -e --tls --cacert ca.crt --sni localhost \
  --user lc-query GET query:probe >auth.log 2>&1; then exit 1; fi
grep -q WRONGPASS auth.log
python - <<'PY'
from adapter import cache
assert cache("lc-query", "GET", "query:probe") == ""
assert cache("seed", "SET", "query:probe", "rebuilt", "EX", "60") == "OK"
assert cache("lc-query", "GET", "query:probe") == "rebuilt"
PY
