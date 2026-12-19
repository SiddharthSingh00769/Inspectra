"""Stand-in for the Inspectra backend (8000), dashboard (3000) and Nginx.

Used only by deploy/tests/run-tests.sh. Each answer can be changed by
files in the state folder given as the first argument, for example
"backend-down" (backend answers 503) or "inspections.json".
"""

import http.server
import json
import os
import socketserver
import sys
import threading
import urllib.parse

STATE = sys.argv[1]
PORTS = [int(port) for port in sys.argv[2:]]


def flag(name):
    return os.path.exists(os.path.join(STATE, name))


def read(name, default=None):
    path = os.path.join(STATE, name)
    if not os.path.exists(path):
        return default
    with open(path) as file:
        return file.read().strip()


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        port = self.server.server_address[1]
        path, _, query = self.path.partition("?")
        code, body = 200, {}
        if port == PORTS[0]:
            code, body = self.backend(path, dict(urllib.parse.parse_qsl(query)))
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps(body).encode())

    def backend(self, path, query):
        if flag("backend-down"):
            return 503, {"detail": "down"}
        live_dir = read("live-backend", "")
        bad = read("bad-release", "")
        if path == "/health":
            return 200, {
                "status": "unhealthy" if bad and live_dir == bad else "healthy",
                "storage": {
                    "records_loaded": not flag("not-loaded"),
                    "error": read("storage-error"),
                    "memory_only": {},
                    "unsaved_changes": int(read("unsaved", "0")),
                },
            }
        if path == "/iot/status":
            return 200, {"enabled": True, "connected": True}
        if path == "/photo-progress/live/current":
            return 200, {"phase": read("phase", "idle")}
        if path == "/photo-progress/batches/current":
            return 200, json.loads(read("batch.json", '{"batch_id": null, "total": 0, "completed": 0}'))
        if path == "/inspections":
            if flag("inspections-empty"):
                return 200, {}
            if flag("inspections-malformed"):
                return 200, {"inspections": [{"id": "x"}], "total": 1}
            items = json.loads(read("inspections.json", '{"inspections": []}'))["inspections"]
            offset = int(query.get("offset", 0))
            limit = int(query.get("limit", len(items) or 1))
            return 200, {"inspections": items[offset:offset + limit], "total": len(items)}
        return 200, {}


class Server(socketserver.ThreadingMixIn, http.server.HTTPServer):
    allow_reuse_address = True
    daemon_threads = True


for port in PORTS:
    threading.Thread(target=Server(("127.0.0.1", port), Handler).serve_forever, daemon=True).start()
threading.Event().wait()
