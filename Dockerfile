# MicroRCA container image.
# Zero runtime dependencies: the app runs on the Python standard library.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    MICRORCA_HOST=0.0.0.0 \
    MICRORCA_PORT=8000

WORKDIR /app

# Install the package first (layer-cached unless code changes).
COPY pyproject.toml README.md ./
COPY microrca ./microrca
RUN pip install --no-cache-dir --no-deps . \
    && useradd --create-home --uid 10001 appuser \
    && chown -R appuser:appuser /app

USER appuser
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import urllib.request,sys; \
sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=4).status == 200 else 1)"

CMD ["microrca", "serve"]
