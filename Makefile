PY ?= $(shell command -v python >/dev/null 2>&1 && echo python || echo python3)
export MLFLOW_DISABLE_TELEMETRY = true
.PHONY: data data-1m test suite docker graph-export neo4j-parity eval eval-monitor run live ui ui-dev docs
data:
	cd backend && $(PY) -m finagent.data.medallion --rows 100000
data-1m:
	cd backend && $(PY) -m finagent.data.medallion --rows 1000000 --out data/scale_1m/finagent.duckdb
test:
	cd backend && FINAGENT_TRACING=0 $(PY) -m pytest -q
suite:
	cd backend && FINAGENT_TRACING=0 $(PY) -m evals.suite
graph-export:
	cd backend && $(PY) -m finagent.ontology.neo4j_export
neo4j-parity:
	cd backend && $(PY) scripts/neo4j_parity.py
docker:
	docker compose up --build
eval:
	cd backend && $(PY) -m evals.run_eval
eval-monitor:
	cd backend && FINAGENT_TRACING=0 $(PY) -m evals.monitor_eval
run:
	cd backend && $(PY) -m uvicorn app.main:app --port 8000
live:
	cd backend && FINAGENT_LIVE=1 $(PY) -m uvicorn app.main:app --port 8000
ui:
	cd frontend && npm install --no-audit --no-fund && NEXT_TELEMETRY_DISABLED=1 npx next build
ui-dev:
	cd frontend && npm run dev
docs:
	cd backend && $(PY) scripts/render_data_model.py && $(PY) scripts/render_grants.py
