# SCT web image — Fly.io / generic container deployment.
FROM python:3.14-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app.py auth.py config.py db.py emailer.py hnry.py public_site.py site_admin.py site_data.py ./
COPY migrations ./migrations
COPY templates ./templates
COPY static ./static

RUN useradd --create-home --shell /usr/sbin/nologin sct \
    && mkdir -p /app/data /app/uploads \
    && chown -R sct:sct /app
USER sct

EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD python -c "import urllib.request;urllib.request.urlopen('http://127.0.0.1:8080/health',timeout=3)"

CMD ["python", "app.py"]
