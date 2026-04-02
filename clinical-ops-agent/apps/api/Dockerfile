# ── Clinical Operations Agent API ────────────────────────────────────────────
# Multi-stage build for a lean production image.
# Uses DefaultAzureCredential; az login or Workload Identity provided at runtime.

FROM python:3.11-slim AS base

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends \
    curl \
    && rm -rf /var/lib/apt/lists/*

FROM base AS deps
COPY requirements.txt .
RUN pip install --no-cache-dir --upgrade pip \
 && pip install --no-cache-dir -r requirements.txt

FROM deps AS runtime
COPY . .

ARG WEB_DIR=/web
ENV WEB_DIR=${WEB_DIR}

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=10s --start-period=20s --retries=3 \
  CMD curl -f http://localhost:8000/health || exit 1

CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000", \
     "--workers", "1", "--log-level", "info"]
