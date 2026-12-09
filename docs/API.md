# ParkVision API (v1)

Base path `/api/v1`. All responses are JSON. Errors look like
`{"error": {"status": 404, "message": "Lot not found."}}`.

Reading lot status needs no sign-in. Uploading a camera frame needs a per-lot API key.

## Status values

| status | meaning |
|---|---|
| `available` | A fresh, reliable camera reading found at least one vacant space. |
| `full` | A fresh, reliable reading found no vacant spaces. |
| `stale` | The newest reading is older than `PARKVISION_OCCUPANCY_MAX_AGE_SECONDS` (default 900 s). |
| `unavailable` | No reading yet, or too few classifiable spaces (fewer than 8, or more than 20 % uncertain). |

ParkVision never reports `available` or `full` without a fresh, reliable reading.

## `GET /lots`
All monitored lots: `id, name, address, latitude, longitude, capacity, timezone, status, reliable, reason,
vacant_spaces, occupied_spaces, uncertain_spaces, occupancy_percentage, age_seconds, observed_at`.

## `GET /lots/<id>`
One lot (same fields). `404` if unknown.

## `GET /lots/<id>/alternatives?lat=&lng=&mode=&limit=`
Where to go instead (used when a lot is full). `lat`/`lng` are optional and default to the lot's position;
`mode` is `driving` (default), `walking`, `bicycling` or `transit`; `limit` is 1–10 (default 5).
Full, closed and unapproved places are dropped. Places with a *verified* available reading come first
(nearest first), then places of unknown status. Each item adds `distance_m`, `bearing`, `eta_minutes`
(`eta_is_estimate` is always `true`: straight-line distance × 1.3 at a typical speed), `verified_available`,
`directions_url` (Google Maps) and `osm_url` (OpenStreetMap). `400` for bad coordinates, mode or limit.

## `POST /lots/<id>/observations`
Send a camera frame. Header `X-API-Key: pv_…` (created by an administrator under *Manage lots*), multipart field
`image` (JPG/PNG, max 8 MB, max 25 megapixels).

```bash
curl -X POST -H "X-API-Key: $KEY" -F image=@frame.jpg https://parking.example.com/api/v1/lots/$LOT/observations
```

| status | when |
|---|---|
| 201 | Recorded. Body: `observation_id`, `timestamp`, `lot` (new status). |
| 400 | Not a readable JPG/PNG, or an oversized image. |
| 401 | Missing, wrong, revoked key, or a key for a different lot. |
| 413 | File larger than 8 MB. |
| 429 | Key used again within `PARKVISION_API_MIN_INTERVAL_SECONDS`; honour `Retry-After`. |
| 503 | The detection model is not loaded. |

The original photo is deleted after analysis; only the annotated result is kept, and only administrators can view it.

## Health
`GET /healthz` — process is up. `GET /readyz` — database reachable (and the model loaded when
`PARKVISION_REQUIRE_MODEL=1`); `503` otherwise.
