FROM mcr.microsoft.com/playwright/python:v1.49.0-noble

WORKDIR /app

COPY bridge.py .

# Le token est injecté en ENV par docker-compose (depuis .env) pour le healthcheck.
ENV PORT=8080 \
    PYTHONUNBUFFERED=1

HEALTHCHECK --interval=30s --timeout=10s --start-period=60s --retries=3 \
    CMD python -c "import os,urllib.request,sys; urllib.request.urlopen(f\"http://127.0.0.1:{os.environ.get('PORT','8080')}/{os.environ['TOKEN']}/status\", timeout=8); sys.exit(0)" || exit 1

CMD ["python", "bridge.py"]
