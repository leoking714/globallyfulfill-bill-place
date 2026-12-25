# Billing Center (FastAPI + PostgreSQL) as a container.
#
# LibreOffice is installed so the first worksheet of an uploaded XLSX bill can be
# converted to a PDF for the preview; without it the app falls back to a sheet view.
#
# Run:   docker run -p 8000:8000 --env-file .env -v billing-bills:/data/bills billing-center
# The app listens on $PORT (8000 by default) and stores bill files in /data/bills.

FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PORT=8000 \
    BILL_STORAGE_ROOT=/data/bills

RUN apt-get update \
    && apt-get install -y --no-install-recommends libreoffice-calc fonts-noto-cjk \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY billing-center/requirements.txt ./requirements.txt
RUN pip install -r requirements.txt

COPY billing-center/ ./

# Run as an unprivileged user; bill files live outside the app directory on a volume.
RUN useradd --create-home --uid 10001 billing \
    && mkdir -p /data/bills \
    && chown -R billing:billing /data /app
USER billing

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD python -c "import os, urllib.request; urllib.request.urlopen('http://127.0.0.1:%s/healthz' % os.environ.get('PORT', '8000'), timeout=4)" || exit 1

CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000}"]
