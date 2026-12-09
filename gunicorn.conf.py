"""Gunicorn settings. Override any value with an environment variable (see docs/DEPLOYMENT.md)."""
import os

bind = os.environ.get('PARKVISION_BIND', '0.0.0.0:8000')
# One worker keeps a single in-memory model and login throttle. Scale with threads, or add workers
# only if you accept one model copy per worker and per-process sign-in throttling.
workers = int(os.environ.get('WEB_CONCURRENCY', '1'))
threads = int(os.environ.get('PARKVISION_THREADS', '4'))
timeout = int(os.environ.get('PARKVISION_TIMEOUT', '120'))
graceful_timeout = 30
keepalive = 5
accesslog = None  # the application writes its own request-id-tagged access log
errorlog = '-'
worker_tmp_dir = '/dev/shm' if os.path.isdir('/dev/shm') else None
