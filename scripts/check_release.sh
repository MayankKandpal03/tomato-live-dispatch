#!/usr/bin/env bash
# ADDED: Check each path directly. A redirect can hide a broken release.
set -euo pipefail
python3 - "$@" <<'PY'
import json
import sys
from http.client import HTTPConnection, HTTPSConnection, HTTPException
from urllib.parse import urlsplit

flags = sys.argv[2:]
if len(sys.argv) < 2 or (flags != ["--probes-only"] and set(flags) - {"--check-bonuses", "--require-live-ai"}):
    raise SystemExit("Usage: bash scripts/check_release.sh URL [--probes-only | --check-bonuses --require-live-ai]")
try:
    url = urlsplit(sys.argv[1])
    port = url.port
except ValueError:
    raise SystemExit("Invalid release URL") from None
if not url.hostname or url.username is not None or url.path not in ("", "/") or url.query or url.fragment:
    raise SystemExit("Supply an origin without credentials, paths or query strings")
if url.scheme == "https":
    connection = HTTPSConnection
elif url.scheme == "http" and url.hostname in {"localhost", "127.0.0.1", "::1"}:
    connection = HTTPConnection
else:
    raise SystemExit("Use HTTPS outside loopback")

for path in ("/health", "/ready", "/openapi.json", "/docs"):
    client = connection(url.hostname, port, timeout=10)
    try:
        client.request("GET", path)
        response = client.getresponse()
        if response.status != 200:
            raise SystemExit(f"{path} returned HTTP {response.status}")
        body = response.read()
        if path == "/docs":
            valid = b"SwaggerUIBundle" in body and b"/openapi.json" in body
        elif path == "/openapi.json":
            schema = json.loads(body)
            valid = (
                schema["openapi"].startswith("3.")
                and schema["info"]["title"] == "Tomato Live"
                and all(
                    isinstance(schema["paths"][route]["get"], dict)
                    for route in ("/health", "/ready", "/metrics")
                )
            )
        else:
            valid = json.loads(body) == {"status": "ok"}
        if not valid:
            raise SystemExit(f"{path} returned unexpected content")
        print(f"200 {path}")
    except (OSError, HTTPException, ValueError, KeyError, TypeError, AttributeError) as exc:
        raise SystemExit(f"{path} failed ({type(exc).__name__})") from None
    finally:
        client.close()
PY

if [[ ${2:-} != --probes-only ]]; then
    origin=$1
    shift
    export WEBHOOK_SECRET=${EVAL_WEBHOOK_SECRET:?Supply the webhook key from the evaluation brief}
    uv run --locked python scripts/simulate.py --base-url "$origin" --check-release "$@"
fi
