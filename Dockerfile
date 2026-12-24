FROM python:3.15.3-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    HORREUM_DATA_DIR=/data

WORKDIR /app

RUN addgroup --system --gid 1000 horreum \
    && adduser --system --uid 1000 --ingroup horreum --home /home/horreum horreum \
    && mkdir -p /data /app/staticfiles \
    && chown -R horreum:horreum /data /app

COPY pyproject.toml README.md ./
COPY manage.py ./
COPY horreum ./horreum
COPY core ./core
COPY locations ./locations
COPY inventory ./inventory
COPY shopping ./shopping
COPY api ./api
COPY templates ./templates
COPY static ./static
COPY locale ./locale
COPY docker/entrypoint.sh ./docker/entrypoint.sh

RUN pip install --no-cache-dir . \
    && chmod +x /app/docker/entrypoint.sh \
    && SECRET_KEY=build-only-placeholder HORREUM_DATA_DIR=/tmp/horreum-build python manage.py compile_translations \
    && SECRET_KEY=build-only-placeholder HORREUM_DATA_DIR=/tmp/horreum-build python manage.py collectstatic --noinput \
    && rm -rf /tmp/horreum-build \
    && chown -R horreum:horreum /app /data

USER horreum

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health/', timeout=3)"

ENTRYPOINT ["/app/docker/entrypoint.sh"]
