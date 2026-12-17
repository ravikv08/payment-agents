#!/usr/bin/env bash
# FinAgent Intelligence, one-command local run on macOS/Linux (no Docker needed).
#   ./scripts/run_mac.sh local        DuckDB on this machine (no credentials)
#   ./scripts/run_mac.sh databricks   same app, every query goes to your Unity Catalog schema
#   ./scripts/run_mac.sh test         unit tests + 136-case suite in local mode
# Databricks mode reads DATABRICKS_HOST and DATABRICKS_WAREHOUSE_ID from the environment and asks for the
# token without echoing it (it is never written to disk).
set -euo pipefail
MODE="${1:-local}"
cd "$(dirname "$0")/.."
PY="${PYTHON:-python3}"

if [ ! -d .venv ]; then
  "$PY" -m venv .venv
fi
source .venv/bin/activate
python -m pip install -q --upgrade pip
python -m pip install -q -e "backend[databricks,dev]"

if [ ! -f backend/data/finagent.duckdb ]; then
  echo "Building the synthetic dataset (about a minute)..."
  make data PY=python
fi

if [ ! -d frontend/out ]; then
  if command -v npm >/dev/null 2>&1; then
    echo "Building the Command Center UI..."
    make ui
  else
    echo "npm not found: install Node.js 20+ for the Command Center UI. Serving the classic visualiser instead."
  fi
fi

export FINAGENT_TOKEN_SECRET="${FINAGENT_TOKEN_SECRET:-$(python -c 'import secrets; print(secrets.token_hex(32))')}"

case "$MODE" in
  test)
    make test PY=python
    make suite PY=python
    ;;
  local)
    echo "Open http://localhost:8000  (data=local DuckDB, llm=stand-in)"
    make run PY=python
    ;;
  databricks)
    : "${DATABRICKS_HOST:?export DATABRICKS_HOST=https://<workspace-host> first}"
    : "${DATABRICKS_WAREHOUSE_ID:?export DATABRICKS_WAREHOUSE_ID=<warehouse id> first}"
    if [ -z "${DATABRICKS_TOKEN:-}" ]; then
      read -r -s -p "Databricks token (hidden): " DATABRICKS_TOKEN
      echo
      export DATABRICKS_TOKEN
    fi
    export FINAGENT_CATALOG="${FINAGENT_CATALOG:-workspace}" FINAGENT_SCHEMA="${FINAGENT_SCHEMA:-finagent}"
    make dbx-check PY=python
    echo "Open http://localhost:8000  (data=Unity Catalog ${FINAGENT_CATALOG}.${FINAGENT_SCHEMA}, llm=stand-in)"
    make dbx-run PY=python
    ;;
  *)
    echo "usage: $0 [local|databricks|test]"
    exit 2
    ;;
esac
