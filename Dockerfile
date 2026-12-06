FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    YNAB_FX_DATA=/data

WORKDIR /app

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY ratefold_for_ynab ./ratefold_for_ynab
COPY wsgi.py ./

# non-root, own group; /data is the only writable path
RUN useradd --system --uid 10001 --gid 0 --home-dir /app app \
 && mkdir -p /data && chown 10001:0 /data && chmod 770 /data
USER 10001

EXPOSE 8080
VOLUME ["/data"]

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD python -c "import urllib.request,sys; \
sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8080/healthz', timeout=4).status == 200 else 1)"

# one worker: the optional auto-sync thread must exist exactly once
CMD ["gunicorn", "--bind", "0.0.0.0:8080", "--workers", "1", "--threads", "8", \
     "--access-logfile", "-", "wsgi:app"]
