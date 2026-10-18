#!/usr/bin/env bash
# Run the whole platform natively (no Docker) against a local Postgres - for development and the e2e tests.
#   tools/run_local.sh start | stop | status | logs <service>
# Requires: .venv with the service requirements, Postgres with database uaq_idp (role idp/idp).
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
RUN="$ROOT/.run"
mkdir -p "$RUN/logs" "$RUN/objects"
PY="$ROOT/.venv/bin/python"

export DATABASE_URL="${DATABASE_URL:-postgresql+asyncpg://idp:idp@localhost:5432/uaq_idp}"
export LOG_JSON="${LOG_JSON:-false}"
export AUTH_ISSUER="http://localhost:8001"
export PUBLIC_ISSUER="http://localhost:8001"
export PUBLIC_BASE_URL="http://localhost:8001"
export AUTH_JWKS_URL="http://localhost:8001/.well-known/jwks.json"
export AUTH_TOKEN_URL="http://localhost:8001/oauth2/token"
export SDF_REGISTRY_URL="http://localhost:8002"
export DOCINTEL_URL="http://localhost:8003"
export ADJUDICATION_URL="http://localhost:8004"
export LLM_GATEWAY_URL="http://localhost:8005"
export INTEGRATION_URL="http://localhost:8006"
export STORAGE_BACKEND=fs
export STORAGE_FS_ROOT="$RUN/objects"
export INTERNAL_CLIENT_SECRET="${INTERNAL_CLIENT_SECRET:-internal-secret-change-me}"
export PORTAL_CLIENT_SECRET="${PORTAL_CLIENT_SECRET:-portal-secret-change-me}"
export ALLOW_PASSWORD_GRANT="${ALLOW_PASSWORD_GRANT:-true}"
export LLM_PROVIDER="${LLM_PROVIDER:-mock}"
export EMBED_PROVIDER="${EMBED_PROVIDER:-mock}"
export DASHBOARD_REDIRECT_URIS="http://localhost:5173/callback,http://localhost:8080/callback,http://localhost:4173/callback"
export CORS_ORIGINS="*"

# name:port:dir:client_id
SERVICES=(
  "auth-service:8001:auth-service:"
  "llm-gateway:8005:llm-gateway:"
  "sdf-registry:8002:sdf-registry:svc-sdf-registry"
  "integration-mock:8006:integration-mock:svc-integration"
  "document-intelligence:8003:document-intelligence:svc-docintel"
  "adjudication:8004:adjudication:svc-adjudication"
)

start_one() {
  IFS=: read -r name port dir client <<<"$1"
  if [[ -f "$RUN/$name.pid" ]] && kill -0 "$(cat "$RUN/$name.pid")" 2>/dev/null; then echo "$name already running"; return; fi
  (cd "$ROOT/services/$dir" && SERVICE_CLIENT_ID="$client" SERVICE_CLIENT_SECRET="$INTERNAL_CLIENT_SECRET" \
     nohup "$PY" -m uvicorn app.main:app --host 127.0.0.1 --port "$port" >"$RUN/logs/$name.log" 2>&1 & echo $! >"$RUN/$name.pid")
  for _ in $(seq 1 60); do
    if curl -sf "http://localhost:$port/ready" >/dev/null 2>&1; then echo "started $name on :$port"; return; fi
    sleep 0.5
  done
  echo "WARN: $name not ready - see $RUN/logs/$name.log"
}

case "${1:-start}" in
  start) for s in "${SERVICES[@]}"; do start_one "$s"; done ;;
  stop)
    for s in "${SERVICES[@]}"; do
      IFS=: read -r name port _ <<<"$s"
      [[ -f "$RUN/$name.pid" ]] && kill "$(cat "$RUN/$name.pid")" 2>/dev/null || true
      pkill -f "uvicorn app.main:app --host 127.0.0.1 --port $port" 2>/dev/null || true
      rm -f "$RUN/$name.pid"
    done
    sleep 1; echo stopped ;;
  restart) "$0" stop; "$0" start ;;
  status) for s in "${SERVICES[@]}"; do IFS=: read -r name port _ <<<"$s"; printf "%-24s %s\n" "$name" "$(curl -s "http://localhost:$port/ready" || echo down)"; done ;;
  logs) tail -n 100 -f "$RUN/logs/${2:?service}.log" ;;
  *) echo "usage: $0 start|stop|status|logs <service>"; exit 1 ;;
esac
