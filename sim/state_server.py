"""
Live simulator state over HTTP, for the dashboard's 3D view
(dashboard/src/app/simulator).

    GET  /state                 snapshot of the machine (JSON)
    GET  /boards/<sample_id>.png   board image, for the 3D board texture
    GET  /preview.png           latest camera frame
    POST /control               {"action": "start" | "pause"}

Local use only: it binds to 127.0.0.1 and serves files the simulator
itself generated.
"""

import json
import re
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import cv2

DEFAULT_PORT = 8765

_SAMPLE_ID = re.compile(r"^/boards/([A-Za-z0-9_-]{1,64})\.png$")


class StateHub:
    """Shared between the simulation loop (writer) and HTTP threads."""

    def __init__(self):

        self._lock = threading.Lock()
        self._snapshot = {"connected": True, "ready": False}
        self._preview = None
        self._board_paths = {}
        self._board_png = {}
        self._actions = []

    def publish(self, snapshot):

        with self._lock:
            self._snapshot = snapshot

    def snapshot(self):

        with self._lock:
            return self._snapshot

    def set_preview(self, image):

        ok, data = cv2.imencode(".png", cv2.resize(
            image,
            (image.shape[1] // 3, image.shape[0] // 3),
            interpolation=cv2.INTER_AREA
        ))

        if ok:
            with self._lock:
                self._preview = data.tobytes()

    def preview(self):

        with self._lock:
            return self._preview

    def add_board(self, sample_id, image_path):

        with self._lock:
            self._board_paths[sample_id] = str(image_path)

    def board_png(self, sample_id):

        with self._lock:
            cached = self._board_png.get(sample_id)
            path = self._board_paths.get(sample_id)

        if cached is not None or path is None:
            return cached

        image = cv2.imread(path)

        if image is None:
            return None

        # Texture size: plenty for a board on screen, and a power-of-two
        # friendly width.
        scale = 1024 / image.shape[1]
        image = cv2.resize(
            image,
            (1024, max(1, round(image.shape[0] * scale))),
            interpolation=cv2.INTER_AREA
        )

        ok, data = cv2.imencode(".png", image)

        if not ok:
            return None

        with self._lock:
            self._board_png[sample_id] = data.tobytes()

        return data.tobytes()

    def push_action(self, action):

        with self._lock:
            self._actions.append(action)

    def take_actions(self):

        with self._lock:
            actions, self._actions = self._actions, []

        return actions


class _Handler(BaseHTTPRequestHandler):

    hub: StateHub = None

    def log_message(self, format, *args):
        pass

    def _cors(self):

        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")

    def _send(self, status, body, content_type, cache=False):

        self.send_response(status)
        self._cors()
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header(
            "Cache-Control",
            "public, max-age=3600" if cache else "no-store"
        )
        self.end_headers()
        self.wfile.write(body)

    def _json(self, status, payload):

        self._send(status, json.dumps(payload).encode("utf-8"), "application/json")

    def do_OPTIONS(self):

        self.send_response(204)
        self._cors()
        self.end_headers()

    def do_GET(self):

        path = self.path.split("?", 1)[0]

        if path == "/state":
            return self._json(200, self.hub.snapshot())

        if path == "/preview.png":
            data = self.hub.preview()
            if data is None:
                return self._json(404, {"detail": "No frame yet"})
            return self._send(200, data, "image/png")

        match = _SAMPLE_ID.match(path)

        if match:
            data = self.hub.board_png(match.group(1))
            if data is None:
                return self._json(404, {"detail": "Unknown board"})
            return self._send(200, data, "image/png", cache=True)

        self._json(404, {"detail": "Not found"})

    def do_POST(self):

        if self.path.split("?", 1)[0] != "/control":
            return self._json(404, {"detail": "Not found"})

        try:
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length) or b"{}")
        except (ValueError, json.JSONDecodeError):
            return self._json(400, {"detail": "Invalid JSON"})

        action = body.get("action")

        if action not in ("start", "pause"):
            return self._json(400, {"detail": "action must be start or pause"})

        self.hub.push_action(action)

        self._json(200, {"accepted": action})


class _ExclusiveServer(ThreadingHTTPServer):
    """
    Refuses a port another process is using. The default (address
    reuse) lets a second simulator bind the same port on Windows without
    an error, and the dashboard then keeps reading the first one.
    """

    allow_reuse_address = False

    def server_bind(self):

        exclusive = getattr(socket, "SO_EXCLUSIVEADDRUSE", None)

        if exclusive is not None:
            self.socket.setsockopt(socket.SOL_SOCKET, exclusive, 1)

        super().server_bind()


def start_server(hub, port=DEFAULT_PORT):
    """Serves hub on 127.0.0.1:port in a daemon thread."""

    handler = type("Handler", (_Handler,), {"hub": hub})

    try:
        server = _ExclusiveServer(("127.0.0.1", port), handler)
    except OSError as exc:
        raise SystemExit(
            f"Port {port} is in use: is another simulator still running? "
            f"Stop it (Ctrl+C) or pick another port with --port. ({exc})"
        ) from exc

    server.daemon_threads = True

    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    return server
