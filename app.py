"""Development runner: ``python app.py`` (auto-reload, debugger off). Use serve.py / wsgi.py in production."""
import os

from parkvision import create_app
from parkvision.config import load_dotenv

load_dotenv()
app = create_app()

if __name__ == '__main__':
    app.run(host=os.environ.get('PARKVISION_HOST', '127.0.0.1'), port=int(os.environ.get('PARKVISION_PORT', '5000')),
            debug=False, use_reloader=False)
