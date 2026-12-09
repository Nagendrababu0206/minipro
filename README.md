# ParkVision — AI smart-parking monitor with live directions

ParkVision analyses parking-lot camera images with a YOLOv8 model, reports **honest** live availability for every monitored
lot, and — when a lot is full — re-routes the driver to the nearest place that can take cars, with turn-by-turn directions on
Google Maps.

**Honesty rule:** a lot is only ever shown as *available* or *full* from a fresh, reliable camera reading. Old, missing or weak
data is shown as *out of date* / *no live data*, and distances/ETAs that are estimates are labelled as estimates.

## Features
| Phase | What it adds |
|---|---|
| 1 | Upload a parking image → detect each bay → vacant / occupied / uncertain, occupancy %, recommended bays |
| 2 | Accounts, history, analytics with a moving-average forecast, overflow-parking finder (Google Maps/Places), approved facilities |
| **3** | **Multi-lot live monitoring · Google Maps directions (walk / drive / cycle / transit) · automatic re-routing when a lot is full · "nearest lot with space" · typical-busy-hours pattern per lot · camera API with per-lot API keys · CSV export · production deployment (waitress / gunicorn / Docker), health probes, SQLite with migrations, security hardening** |

## Quick start (Windows PowerShell)
```powershell
python -m venv .venv ; .\.venv\Scripts\Activate.ps1
pip install -r requirements/base.txt            # add requirements/model.txt for the YOLO model (large download)
copy .env.example .env                           # then edit .env
$env:FLASK_APP = "wsgi.py"
python -m flask create-user admin --email you@example.com     # prompts for a password; put "admin" in PARKVISION_ADMIN_USERNAME
python -m flask seed-demo                        # optional: three labelled DEMO lots with a week of history
python serve.py                                  # http://127.0.0.1:8000
```
Linux/macOS: same steps with `source .venv/bin/activate`, `export FLASK_APP=wsgi.py`, and `gunicorn -c gunicorn.conf.py wsgi:app`.
For development with the page served by Flask's own runner: `python app.py` (port 5000).

Sign in, open **Live lots & directions**, pick a lot and press *Directions from my location*. Add a Google Maps browser key
(`GOOGLE_MAPS_BROWSER_KEY`) to draw routes in the page; without one the app still gives "Open in Google Maps" links.

## Using it
* **Administrator** (`PARKVISION_ADMIN_USERNAME`): *Manage lots* → add a lot (name, coordinates, capacity, timezone) → *Create API key* → copy it (shown once).
* **Camera / Raspberry Pi** posts a frame every few seconds: see [docs/API.md](docs/API.md).
* **Anyone signed in**: live status, directions, alternatives when full, busiest/quietest hours, CSV download.

## Project layout
```
parkvision/            application package (factory in __init__.py)
  blueprints/          auth · web (dashboard, analysis) · lots · admin · api (JSON v1) · health
  storage.py           SQLite store (migrations via PRAGMA user_version, WAL)      config.py   validated env config
  services.py          analysis pipeline (validate → detect → store)               detector.py YOLOv8 adapter
  alternatives.py      honest availability rules   nearby.py  ranking   geo.py  distances/links   patterns.py  busy hours
  static/              directions_core.js (pure, node-tested) · lot_map.js · lots_index.js · maps_loader.js
tests/                 163 backend tests · tests/js (node) · tests/e2e (Playwright, stubbed Google Maps)
scripts/smoke_test.py  checks a running server end to end
wsgi.py · serve.py · gunicorn.conf.py · Dockerfile · docker-compose.yml
docs/                  API.md · DEPLOYMENT.md
```

## Testing
```
python -m pytest -q --ignore=tests/e2e ; node --test tests/js/*.test.js ; python -m pytest tests/e2e -q
python scripts/smoke_test.py http://127.0.0.1:8000       # against a running server
```

## Security notes
CSRF tokens on every form · scrypt password hashes · sign-in throttling with a dummy hash (no user-existence timing leak) ·
the administrator account cannot be claimed by registration · API keys stored only as SHA-256 hashes · uploads validated by
magic bytes and header size before decoding · camera frames are admin-only and originals are deleted · security headers, HSTS and
secure cookies in production · the app refuses to start in production without a strong `PARKVISION_SECRET`.
See [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md) for production setup, including running behind HTTPS.

## Known limitations
ETAs shown without a Google key are straight-line estimates. Sign-in throttling is per process. Chart.js is loaded from a CDN. No Content-Security-Policy header yet.
