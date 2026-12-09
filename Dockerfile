# syntax=docker/dockerfile:1
FROM python:3.12-slim AS base
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PARKVISION_ENV=production \
    PARKVISION_DATA_DIR=/data/db PARKVISION_UPLOAD_DIR=/data/uploads PARKVISION_RESULT_DIR=/data/results \
    PARKVISION_WEIGHTS=/models/best.pt
WORKDIR /app

# Set INSTALL_MODEL=1 to include YOLOv8 (adds PyTorch, ~2 GB).
ARG INSTALL_MODEL=0
COPY requirements/ requirements/
RUN if [ "$INSTALL_MODEL" = "1" ]; then pip install -r requirements/model.txt; else pip install -r requirements/base.txt; fi

COPY parkvision/ parkvision/
COPY wsgi.py gunicorn.conf.py ./

RUN useradd --system --uid 10001 parkvision && mkdir -p /data/db /data/uploads /data/results /models \
    && chown -R parkvision /data
USER parkvision
VOLUME ["/data"]
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD python -c "import os,urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:%s/healthz' % os.environ.get('PARKVISION_BIND', '0.0.0.0:8000').rsplit(':', 1)[1], timeout=4).status == 200 else 1)"
CMD ["gunicorn", "-c", "gunicorn.conf.py", "wsgi:app"]
