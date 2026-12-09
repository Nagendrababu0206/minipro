"""End-to-end check of a RUNNING ParkVision server (standard library only).

    python scripts/smoke_test.py http://127.0.0.1:8000

Registers a throw-away account, signs in with CSRF, visits every page and checks the public API.
Exit code 0 means everything answered correctly. Run `flask --app wsgi seed-demo` first to
also exercise lots and re-routing.
"""
import http.cookiejar
import json
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
import uuid

base = (sys.argv[1] if len(sys.argv) > 1 else 'http://127.0.0.1:8000').rstrip('/')
jar = http.cookiejar.CookieJar()
opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
failures = []


def call(path, data=None, expect=200, method=None):
    request = urllib.request.Request(base + path, method=method,
                                     data=urllib.parse.urlencode(data).encode() if data is not None else None)
    try:
        response = opener.open(request, timeout=20)
    except urllib.error.HTTPError as error:
        response = error
    body = response.read().decode('utf-8', 'replace')
    ok = response.status == expect
    print(('PASS' if ok else 'FAIL'), response.status, (method or ('POST' if data is not None else 'GET')), path)
    if not ok:
        failures.append((path, response.status, expect))
    return body


def csrf(path):
    return re.search(r'name="_csrf" value="([^"]+)"', call(path)).group(1)


health = json.loads(call('/healthz'))
assert health['status'] == 'ok', health
call('/readyz', expect=200)  # 503 here means the database or a required model is unavailable
name = 'smoke' + uuid.uuid4().hex[:8]
password = 'smoke-' + uuid.uuid4().hex
call('/register', {'_csrf': csrf('/register'), 'username': name, 'email': f'{name}@example.com', 'password': password})
call('/login', {'_csrf': csrf('/login'), 'identity': name, 'password': password})  # follows redirect to the dashboard
for page in ('/dashboard', '/analyze', '/history', '/analytics', '/recommendations', '/settings', '/lots'):
    call(page)
lots = json.loads(call('/api/v1/lots'))['lots']
print(f'{len(lots)} lot(s) from the API')
for lot in lots[:3]:
    call(f"/lots/{lot['id']}")
    alts = json.loads(call(f"/api/v1/lots/{lot['id']}/alternatives?mode=driving"))
    assert 'alternatives' in alts
    call(f"/lots/{lot['id']}/export.csv")
call('/api/v1/lots/does-not-exist', expect=404)
call('/admin/lots', expect=403)
call('/nope', expect=404)
call('/logout', {'_csrf': csrf('/dashboard')})
call('/dashboard')  # signed out: redirects to /login, which renders 200
print('FAILED' if failures else 'ALL CHECKS PASSED', failures or '')
sys.exit(1 if failures else 0)
