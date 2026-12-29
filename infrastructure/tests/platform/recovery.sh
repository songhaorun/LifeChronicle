#!/usr/bin/env bash
# Local SDK/History regression only. A separate PostgreSQL recovery run is required.
set -euo pipefail
umask 077
state=$(mktemp -d)
cleanup() {
  for pid in ${worker:-} ${server:-}; do
    kill "$pid" 2>/dev/null || true
    wait "$pid" || true
  done
  rm -rf -- "$state"
}
trap cleanup EXIT
start_server() {
  temporal server start-dev --headless --ip 127.0.0.1 --namespace lc-recovery \
    --db-filename "$state/db" >"$state/server.log" 2>&1 &
  server=$!
  for i in {1..60}; do
    kill -0 "$server"
    if temporal operator cluster health --address 127.0.0.1:7233 >/dev/null 2>&1; then return; fi
    sleep 1
  done
  exit 1
}
start_worker() {
  lc-probe worker fixture >"$state/worker.log" 2>&1 &
  worker=$!
}
start_server
start_worker
lc-probe start fixture
for i in {1..60}; do
  temporal workflow show --address 127.0.0.1:7233 --namespace lc-recovery -w recovery/fixture -o json >"$state/history" || { sleep 1; continue; }
  if grep -q WORKFLOW_TASK_COMPLETED "$state/history"; then break; fi
  sleep 1
done
grep -q WORKFLOW_TASK_COMPLETED "$state/history"
kill -TERM "$worker"
wait "$worker"
worker=
lc-probe resume fixture
lc-probe offline fixture
kill -TERM "$server"
wait "$server" || true
server=
start_server
start_worker
lc-probe verify fixture
if lc-probe start fixture >"$state/duplicate" 2>&1; then exit 1; fi
grep -qi 'already' "$state/duplicate"
lc-probe start cancel
lc-probe cancel cancel
