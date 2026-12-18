#!/usr/bin/env bash
# BASE=https://example.org ST_READ_KEY=... ST_USER_TOKEN=... bash scripts/smoke.sh
set -euo pipefail
python - <<'PY'
import json, os, urllib.request
from urllib.parse import urlparse

base = os.getenv("BASE", "http://127.0.0.1:8020").rstrip("/")
uri = urlparse(base)
if uri.scheme != "https" and uri.hostname not in ("localhost", "127.0.0.1"):
    raise SystemExit("Use HTTPS for a remote service")
headers = {}
for key, name in (("ST_READ_KEY", "X-API-Key"), ("ST_USER_TOKEN", "X-User-Token")):
    if os.getenv(key):
        headers[name] = os.environ[key]

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None

def probe(path, data=None):
    req = urllib.request.Request(base + path, headers=headers)
    if data:
        req.add_header("Content-Type", "application/json")
        req.data = json.dumps(data).encode()
    with urllib.request.build_opener(NoRedirect).open(req, timeout=120) as response:
        return json.load(response)

assert probe("/health")["status"] == "ok"
assert probe("/ready")["status"] == "ready"
status = probe("/status")
print("engine", status["engine"])
if status["data"]["demo_db"]:
    assert probe("/collaboration?a=36171&b=36177")["total"] == 22
# An explicit QUERY enables the model-billed probe. Classic always runs it.
if status["engine"] == "classic" or os.getenv("QUERY"):
    r = probe("/chat", {"q": os.getenv("QUERY", "钟南山是谁")})
    assert not r.get("refused") and r["citations"] and r["engine"] == status["engine"]
print("SMOKE OK")
PY
