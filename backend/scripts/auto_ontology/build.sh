#!/usr/bin/env bash
# Generate the NVIDIA Auto Ontology model for the synthetic payments tables and import it (about 10 minutes, mostly waiting on
# the workspace's embedding rate limit). Needs Docker, uv, psql, DATABRICKS_HOST and DATABRICKS_TOKEN.
#   AO_SRC=/path/to/auto-ontology backend/scripts/auto_ontology/build.sh
# Clone https://github.com/NVIDIA/auto-ontology first; its .env is written by this script. Its processes get a random key for a
# local model proxy, never the Databricks token.
set -euo pipefail
: "${AO_SRC:?set AO_SRC to a clone of NVIDIA/auto-ontology}" "${DATABRICKS_HOST:?}" "${DATABRICKS_TOKEN:?}"
cd "$(dirname "$0")/../.."
umask 077
PW=$(openssl rand -hex 16) KEY=$(openssl rand -hex 16) PG=127.0.0.1:55432 OUT=$(mktemp -d)
cleanup() { [ -n "${PROXY:-}" ] && kill "$PROXY" 2>/dev/null; docker rm -f finagent-ao-pg >/dev/null 2>&1; rm -rf "$OUT"; }
trap cleanup EXIT
docker run -d --name finagent-ao-pg -e POSTGRES_PASSWORD="$PW" -e POSTGRES_DB=auto_ontology -p "$PG:5432" pgvector/pgvector:pg17 >/dev/null
export PGPASSWORD="$PW"
q() { psql -q -h 127.0.0.1 -p 55432 -U postgres "$@"; }
until q -d auto_ontology -c 'select 1' >/dev/null 2>&1; do sleep 1; done; sleep 2
q -c 'CREATE DATABASE payments'
SOURCE_PG_DSN="postgresql://postgres:$PW@$PG/payments" python scripts/auto_ontology/load_source.py
FINAGENT_MODEL_PROXY_KEY="$KEY" python scripts/auto_ontology/model_proxy.py --usage data/auto_ontology_usage.jsonl & PROXY=$!
cat > "$AO_SRC/.env" <<ENV
POSTGRES_HOST=127.0.0.1
POSTGRES_PORT=55432
POSTGRES_USER=postgres
POSTGRES_PASSWORD=$PW
POSTGRES_DATABASE=auto_ontology
CONNECTION_STRINGS=postgresql://postgres:$PW@$PG/payments
DEFAULT_MODELS_API_KEY=$KEY
DEFAULT_MODELS_ENDPOINT=http://127.0.0.1:8811/v1
DEFAULT_MODELS_MODEL=openai/gpt-oss-120b
EMBED_API_KEY=$KEY
EMBED_ENDPOINT=http://127.0.0.1:8811/v1
EMBED_MODEL=openai/gte-large-en
EMBED_DIMENSIONS=1024
LLM_INVOKE_TIMEOUT_S=300
AUTH_SECRET=$(openssl rand -hex 24)
APP_URL=http://localhost:3000
ENV
# Their web app owns the settings tables; only the ones the compiler reads are created here, so the web app is not needed.
q -d auto_ontology -c "CREATE SCHEMA frontend;
CREATE TABLE frontend.configurations(key text PRIMARY KEY, value text NOT NULL, updated_at timestamptz NOT NULL DEFAULT now());
CREATE TABLE frontend.acronyms(id uuid PRIMARY KEY DEFAULT gen_random_uuid(), name text UNIQUE, description text NOT NULL DEFAULT '',
  created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now());
CREATE TABLE frontend.prompts(id uuid PRIMARY KEY DEFAULT gen_random_uuid(), content text NOT NULL DEFAULT '');"
(
  cd "$AO_SRC"
  unset DATABRICKS_TOKEN DATABRICKS_HOST DATABRICKS_WAREHOUSE_ID ANTHROPIC_API_KEY FINAGENT_ANTHROPIC_API_KEY
  uv sync -q --python 3.12
  .venv/bin/alembic upgrade head
  .venv/bin/python -c "
from auto_ontology.env import load_env; load_env()
import os
from dev_tools.local_ingest import run_ingest
run_ingest(os.environ['CONNECTION_STRINGS'])"
  .venv/bin/python -m auto_ontology.semantic --database-name payments
  OUT="$OUT" .venv/bin/python -c "
from auto_ontology.env import load_env; load_env()
import os
from auto_ontology.server.model_interchange.service import export_model
from auto_ontology.server.model_interchange.schemas import ExportRequest
open(os.environ['OUT'] + '/export.yaml', 'w').write(export_model(ExportRequest()))"
)
python scripts/auto_ontology/import_model.py "$OUT/export.yaml" --commit "$(git -C "$AO_SRC" rev-parse --short HEAD)" --model databricks-gpt-oss-120b
