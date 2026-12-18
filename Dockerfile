FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    ST_DB=/app/data/snapshot/demo.db \
    ST_MEM_DB=/app/state/user_mem.db \
    ST_CHAT_ENGINE=classic \
    ST_RERANK_DIR=/app/no-reranker \
    HF_HUB_OFFLINE=1 \
    TRANSFORMERS_OFFLINE=1

WORKDIR /app

# Keep the installation entry point identical to scripts/setup.sh.
# CPU vector runtime is included. Mount encoder weights separately.
ARG PIP_INDEX_URL=https://pypi.org/simple
COPY requirements-prod.txt ./requirements-prod.txt
RUN python -m pip install --no-cache-dir -i ${PIP_INDEX_URL} -r requirements-prod.txt \
    && groupadd --gid 10001 app \
    && useradd --uid 10001 --gid app --create-home app \
    && mkdir -p /app/data/snapshot /app/state \
    && chown -R app:app /app

COPY --chown=app:app app/ ./app/
COPY --chown=app:app web/ ./web/
COPY --chown=app:app eval/ ./eval/
# Only the tracked demo database is included; no models or private working data.
COPY --chown=app:app data/snapshot/demo.db ./data/snapshot/demo.db

USER 10001:10001
EXPOSE 8020

HEALTHCHECK --interval=15s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8020/ready', timeout=3).close()"

CMD ["python", "-m", "uvicorn", "app.api:app", "--host", "0.0.0.0", "--port", "8020", "--no-proxy-headers", "--no-access-log"]
