"""
CORS: the local dashboard is always allowed; a deployed dashboard is
allowed through INSPECTRA_CORS_ORIGINS (and optionally
INSPECTRA_CORS_ORIGIN_REGEX), read when the app starts.
"""

import json
import os
import subprocess
import sys
from pathlib import Path

from fastapi.testclient import TestClient

import main

ROOT = Path(__file__).resolve().parents[2]

DEPLOYED = "https://inspectra-dashboard.vercel.app"


def preflight(client, origin, path="/boards"):
    return client.options(path, headers={
        "Origin": origin,
        "Access-Control-Request-Method": "POST",
        "Access-Control-Request-Headers": "content-type",
    })


def test_local_dashboard_is_allowed_and_others_are_not():
    client = TestClient(main.app)

    allowed = preflight(client, "http://localhost:3000")
    assert allowed.status_code == 200
    assert allowed.headers["access-control-allow-origin"] == "http://localhost:3000"

    refused = preflight(client, "https://somewhere-else.example")
    assert refused.status_code == 400
    response = client.get("/health", headers={"Origin": "https://somewhere-else.example"})
    assert "access-control-allow-origin" not in response.headers


CHECK = r"""
import json, sys
sys.path[:0] = [sys.argv[1], sys.argv[1] + "/backend"]
from fastapi.testclient import TestClient
import main
client = TestClient(main.app)
out = {}
for origin in sys.argv[2:]:
    pre = client.options("/boards", headers={"Origin": origin, "Access-Control-Request-Method": "GET"})
    get = client.get("/health", headers={"Origin": origin})
    out[origin] = [pre.status_code, get.status_code, get.headers.get("access-control-allow-origin")]
print(json.dumps(out))
"""


def run_app(env_extra, *origins):
    """Starts the app in a fresh process with env_extra; CORS result per origin."""
    env = {**os.environ, **env_extra}
    result = subprocess.run(
        [sys.executable, "-c", CHECK, str(ROOT), *origins],
        env=env, capture_output=True, text=True, timeout=300,
    )
    assert result.returncode == 0, result.stderr[-2000:]
    return result, json.loads(result.stdout.strip().splitlines()[-1])


def test_deployed_origins_come_from_the_environment():
    preview = "https://inspectra-git-main-team.vercel.app"
    _, seen = run_app(
        {
            "INSPECTRA_CORS_ORIGINS": f" {DEPLOYED}/ , https://other.example",
            "INSPECTRA_CORS_ORIGIN_REGEX": r"^https://inspectra-[a-z0-9-]+-team\.vercel\.app$",
        },
        DEPLOYED, preview, "http://localhost:3000", "https://evil.vercel.app",
    )
    # Trailing slash and spaces are tolerated in the setting.
    assert seen[DEPLOYED] == [200, 200, DEPLOYED]
    assert seen[preview] == [200, 200, preview]
    assert seen["http://localhost:3000"] == [200, 200, "http://localhost:3000"]
    assert seen["https://evil.vercel.app"] == [400, 200, None]


def test_wildcard_origin_is_refused():
    env = {**os.environ, "INSPECTRA_CORS_ORIGINS": "*"}
    result = subprocess.run(
        [sys.executable, "-c", CHECK, str(ROOT), DEPLOYED],
        env=env, capture_output=True, text=True, timeout=300,
    )
    assert result.returncode != 0 and "not '*'" in result.stderr
