# Deployment guide

## 1. Configuration
Copy `.env.example` to `.env` (real environment variables always win). In production you **must** set
`PARKVISION_ENV=production` and `PARKVISION_SECRET` (32+ characters; the app refuses to start otherwise):

```
python -c "import secrets; print(secrets.token_urlsafe(48))"
```

The administrator account **cannot** be created through the sign-up page (so nobody can claim it first). Create it with the CLI and set
`PARKVISION_ADMIN_USERNAME` to that username:

```
flask --app wsgi create-user admin --email you@example.com
```

## 2. Run it
**Windows / any OS (waitress):** `pip install -r requirements/base.txt` then `python serve.py`
**Linux (gunicorn):** `gunicorn -c gunicorn.conf.py wsgi:app`
**Docker:** `docker compose up --build` (the image runs as a non-root user, keeps data in the `/data` volume and has a health check).
Set `INSTALL_MODEL: "0"` in `docker-compose.yml` for a build without PyTorch.

Put the app behind HTTPS (Caddy, nginx or your cloud load balancer) and set `PARKVISION_TRUSTED_PROXIES=1` so client IPs and
`https` are read from the proxy. In production the session cookie is `Secure` (to test over plain `http://` on another machine set `PARKVISION_SECURE_COOKIE=0`), HSTS is sent, and sign-in attempts are throttled.

## 3. The detection model
Install `requirements/model.txt`, put your trained PKLot weights at `models/best.pt` (or set `PARKVISION_WEIGHTS`).
Set `PARKVISION_REQUIRE_MODEL=1` so a missing model fails start-up and `/readyz` instead of failing on the first upload.

## 4. Google Maps
Create a *browser* key, enable **Maps JavaScript API**, **Routes API** and **Places API (New)**, restrict the key to your site's
HTTP referrers and those APIs, and set `GOOGLE_MAPS_BROWSER_KEY`. Without a key everything still works; directions fall back to
"Open in Google Maps" links.

**Verifying Google Maps:** open a lot page, press *Directions from my location*, and confirm a route line, distance/time and
steps appear. The automated tests use a stub of the Maps API, so only this manual check proves your key and billing work.

## 5. Demo data
`flask --app wsgi seed-demo` adds three clearly labelled **DEMO** lots with a week of synthetic history (one is full during the day, so the re-routing panel can be shown).
Delete them under *Manage lots* before going live.

## 6. Operations
* Data: one SQLite file (`data/parkvision.sqlite3`, WAL mode) plus images. Back up with `sqlite3 parkvision.sqlite3 ".backup out.db"`.
* Upgrading from Phase 2: old `users.json`, `analyses.json` and `overflow_facilities.json` are imported automatically once (renamed to `*.imported`).
* Logs go to stderr with a request id; the same id is returned in the `X-Request-ID` response header.
* Scaling: sign-in throttling is per process and each worker loads its own model, so prefer 1 worker with several threads.
* Verify a running server: `python scripts/smoke_test.py https://your-host`.

## 7. Tests
```
python -m pytest -q --ignore=tests/e2e      # backend
node --test tests/js/*.test.js              # directions logic
python -m pytest tests/e2e -q               # browser tests (needs Playwright + Chromium)
```
