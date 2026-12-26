PY ?= $(shell command -v python >/dev/null 2>&1 && echo python || echo python3)
export MLFLOW_DISABLE_TELEMETRY = true
CATALOG ?= workspace
SCHEMA ?= finagent
DBX = FINAGENT_DATA_BACKEND=databricks FINAGENT_CATALOG=$(CATALOG) FINAGENT_SCHEMA=$(SCHEMA)
.PHONY: dbx-check dbx-deploy dbx-suite dbx-parity dbx-monitor dbx-run data data-1m test suite docker graph-export neo4j-parity eval eval-monitor run live ui ui-dev docs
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
.PHONY: tool-eval
tool-eval:
	cd backend && FINAGENT_TRACING=0 $(PY) -m evals.tool_eval
.PHONY: claude-check claude-sample claude-evals
claude-check:
	cd backend && $(PY) -m evals.live
claude-sample:
	cd backend && $(PY) -m evals.tool_eval --claude --limit 3 --max-usd 2
	cd backend && $(PY) -m evals.planner_eval --claude --limit 8 --max-usd 1
	cd backend && $(PY) -m evals.judge_eval --claude --limit 3 --max-usd 3
claude-evals:
	cd backend && $(PY) -m evals.tool_eval --claude
	cd backend && $(PY) -m evals.planner_eval --claude
	cd backend && $(PY) -m evals.judge_eval --claude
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
dbx-check:
	cd backend && $(PY) scripts/dbx_check.py
dbx-deploy:
	cd backend && $(PY) scripts/deploy_databricks.py --catalog $(CATALOG) --schema $(SCHEMA)
dbx-suite:
	cd backend && $(DBX) FINAGENT_TRACING=0 $(PY) -m evals.suite
dbx-parity:
	cd backend && FINAGENT_CATALOG=$(CATALOG) FINAGENT_SCHEMA=$(SCHEMA) FINAGENT_TRACING=0 $(PY) scripts/parity_check.py
dbx-monitor:
	cd backend && $(DBX) FINAGENT_TRACING=0 $(PY) -m evals.monitor_eval --days 7
dbx-run:
	cd backend && $(DBX) $(PY) -m uvicorn app.main:app --port 8000
.PHONY: dbx-identities dbx-identities-verify dbx-trace dbx-genie dbx-genie-ask
dbx-identities:
	cd backend && $(PY) scripts/provision_identities.py --apply --catalog $(CATALOG) --schema $(SCHEMA)
dbx-identities-verify:
	cd backend && $(DBX) $(PY) scripts/verify_identities.py --sql
dbx-trace:
	cd backend && MLFLOW_TRACKING_URI=databricks $(PY) scripts/trace_check.py
dbx-genie:
	cd backend && $(PY) scripts/deploy_genie.py --apply --catalog $(CATALOG) --schema $(SCHEMA)
dbx-genie-ask:
	cd backend && $(PY) scripts/deploy_genie.py --ask --catalog $(CATALOG) --schema $(SCHEMA)
.PHONY: ontology-build ontology-compare
ontology-build:  ## NVIDIA Auto Ontology: AO_SRC=/path/to/auto-ontology make ontology-build
	backend/scripts/auto_ontology/build.sh
ontology-compare:
	cd backend && $(PY) scripts/auto_ontology/compare.py
.PHONY: trace
trace:  ## follow one question through every component: make trace Q="..." [THEN="follow-up"] [SQL=1]
	cd backend && $(PY) scripts/trace_request.py "$(Q)" $(if $(THEN),--then "$(THEN)") $(if $(SQL),--sql)

.PHONY: gate gate-release lock
gate:  ## every check a pull request must pass; report in backend/qa/out/report.md
	cd backend && $(PY) -m qa.gates pr
gate-release:  ## the same plus the container image and the Databricks workspace; needs Docker and DATABRICKS_*
	cd backend && $(PY) -m qa.gates release
lock:  ## pin every dependency with hashes after changing pyproject.toml
	cd backend && uv pip compile pyproject.toml --extra databricks --extra langgraph --extra postgres --universal --python-version 3.11 --generate-hashes -q --custom-compile-command "make lock" -o requirements.txt
	cd backend && uv pip compile pyproject.toml --extra databricks --extra langgraph --extra postgres --extra dev --extra graph --universal --python-version 3.11 --generate-hashes -q --custom-compile-command "make lock" -c requirements.txt -o requirements-dev.txt
