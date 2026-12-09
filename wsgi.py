"""Production entry point: ``gunicorn wsgi:app`` (Linux/Docker) or ``python serve.py`` (any OS)."""
from parkvision import create_app
from parkvision.config import load_dotenv

load_dotenv()
app = create_app()
