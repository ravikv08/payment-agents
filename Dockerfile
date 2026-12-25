# FinAgent Intelligence: one image. Local mode by default (DuckDB + deterministic stand-in agents, synthetic data only);
# set FINAGENT_DATA_BACKEND=databricks and the DATABRICKS_* variables in .env to query Unity Catalog instead.
# Stage 1 builds the Next.js static UI; stage 2 runs FastAPI, which serves the UI at "/".
FROM node:22-slim AS ui
WORKDIR /src/frontend
COPY frontend/package.json frontend/package-lock.json ./
# Optional corporate-proxy CA: docker build --secret id=extra_ca,src=/path/ca.crt .  (ignored when absent)
RUN --mount=type=secret,id=extra_ca,required=false \
    if [ -f /run/secrets/extra_ca ]; then export NODE_EXTRA_CA_CERTS=/run/secrets/extra_ca; fi; \
    npm ci --no-audit --no-fund
COPY frontend/ ./
RUN NEXT_TELEMETRY_DISABLED=1 npx next build

FROM python:3.13-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 MLFLOW_DISABLE_TELEMETRY=true FINAGENT_TRACING=0
WORKDIR /app/backend
COPY backend/pyproject.toml ./
RUN --mount=type=secret,id=extra_ca,required=false \
    if [ -f /run/secrets/extra_ca ]; then export PIP_CERT=/run/secrets/extra_ca; fi; \
    python -c "import tomllib;p=tomllib.load(open('pyproject.toml','rb'))['project'];print(chr(10).join(p['dependencies']+p['optional-dependencies']['databricks']+p['optional-dependencies']['langgraph']))" > /tmp/req.txt \
 && pip install --no-cache-dir -r /tmp/req.txt
COPY backend/ ./
COPY --from=ui /src/frontend/out /app/frontend/out
# Synthetic data is generated at build time (fixed seed), so the image starts with no network or credentials.
RUN python -m finagent.data.medallion --rows 100000 \
 && useradd --create-home --uid 10001 finagent && chown -R finagent /app/backend/data
USER finagent
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s CMD python -c "import urllib.request;urllib.request.urlopen('http://127.0.0.1:8000/api/health',timeout=4)"
CMD ["python", "-m", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
