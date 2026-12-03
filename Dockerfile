# Public read-only demo image. Bind and Host-header rules are applied at
# runtime when GMA_PUBLIC=1 (see governed_metrics_agent.web).
FROM python:3.12-slim

WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app/src \
    GMA_PUBLIC=1

COPY pyproject.toml README.md LICENSE ./
COPY src ./src
COPY metrics ./metrics
COPY config ./config
COPY data/olist ./data/olist
COPY data/ATTRIBUTION.md data/README.md ./data/

RUN pip install --no-cache-dir --upgrade pip \
 && pip install --no-cache-dir . \
 && python -c "from governed_metrics_agent.data import ensure_database; print('db', ensure_database())" \
 && mkdir -p /app/logs \
 && useradd --system --uid 10001 --home /app app \
 && chown -R app:app /app/logs /app/data

USER app
# Render sets PORT. The app reads it in public mode and binds 0.0.0.0.
CMD ["python", "-m", "governed_metrics_agent.web"]
