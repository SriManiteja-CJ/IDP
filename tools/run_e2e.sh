#!/usr/bin/env bash
# Full verification on the local stack: unit tests, reset adjudication state, end-to-end suite.
#   tools/run_e2e.sh            (stack started with tools/run_local.sh start)
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
PY="$ROOT/.venv/bin/python"
DB="${PSQL_URL:-postgresql://idp:idp@localhost:5432/uaq_idp}"

echo "== unit tests"
"$PY" -m pytest "$ROOT/tests/unit" -q

echo "== reset adjudication / document-intelligence state (G20 document-reuse checks span applications)"
psql "$DB" -q -c "TRUNCATE adjudication.applications CASCADE; TRUNCATE adjudication.jobs; TRUNCATE docintel.analyses CASCADE;" >/dev/null
curl -s -X POST "http://localhost:8006/v1/reload" \
  -H "authorization: Bearer $(curl -s -d grant_type=password -d client_id=idp-cli -d username=admin -d password="${ADMIN_PASSWORD:-Admin@12345}" http://localhost:8001/oauth2/token | "$PY" -c 'import sys,json;print(json.load(sys.stdin)["access_token"])')" >/dev/null

echo "== end-to-end tests"
"$PY" -m pytest "$ROOT/tests/e2e" -q "$@"
