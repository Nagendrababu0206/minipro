"""Run ParkVision with a production-grade server that also works on Windows.

    python serve.py                 # http://127.0.0.1:8000 (waitress)
    PARKVISION_HOST=0.0.0.0 PARKVISION_PORT=8080 python serve.py
"""
import os

from parkvision import create_app
from parkvision.config import load_dotenv


def main():
    load_dotenv()
    app = create_app()
    host = os.environ.get('PARKVISION_HOST', '127.0.0.1')
    port = int(os.environ.get('PARKVISION_PORT', '8000'))
    try:
        from waitress import serve
    except ImportError:
        raise SystemExit('waitress is not installed. Run: pip install waitress')
    app.logger.info('Serving on http://%s:%s', host, port)
    # Image analysis is CPU-heavy and the detector is serialized by a lock, so a few threads are plenty.
    serve(app, host=host, port=port, threads=int(os.environ.get('PARKVISION_THREADS', '4')),
          max_request_body_size=8 * 1024 * 1024 + 64 * 1024)


if __name__ == '__main__':
    main()
