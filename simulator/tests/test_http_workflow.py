"""End-to-end CLI test against a local fake HTTP server, never real AWS."""

from email.parser import BytesParser
from email.policy import default
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import threading

from PIL import Image

from simulator import simulator as sim


def test_all_mode_reuses_real_http_contract_and_waits_for_each_board(tmp_path, capsys):
    image_dir = tmp_path / "images"
    image_dir.mkdir()
    Image.new("RGB", (32, 24), "green").save(image_dir / "board.png")
    registrations = tmp_path / "registration.csv"
    registrations.write_text("board_type,width_mm,height_mm,image\nControl,60,40,board.png\n", encoding="utf-8")
    queue = tmp_path / "queue.csv"
    queue.write_text("pcb_id,image,board_type,delay_seconds\nP1,board.png,AUTO,0\nP2,board.png,Control,0\n", encoding="utf-8")
    state = {"events": [], "boards": [], "polls": {}, "submissions": []}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def respond(self, value, status=200):
            data = json.dumps(value).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def form_fields(self):
            data = self.rfile.read(int(self.headers["Content-Length"]))
            header = f"Content-Type: {self.headers['Content-Type']}\r\nMIME-Version: 1.0\r\n\r\n".encode()
            message = BytesParser(policy=default).parsebytes(header + data)
            return {part.get_param("name", header="content-disposition"): part.get_payload(decode=True)
                    for part in message.iter_parts()}

        def do_GET(self):
            state["events"].append(("GET", self.path))
            if self.path == "/health":
                self.respond({"status": "healthy"})
            elif self.path == "/boards?source=cloud":
                self.respond({"boards": state["boards"], "total": len(state["boards"])})
            elif self.path.startswith("/inspections/"):
                inspection_id = self.path.rsplit("/", 1)[1]
                count = state["polls"].get(inspection_id, 0) + 1
                state["polls"][inspection_id] = count
                if count == 1:
                    self.respond({"inspection_id": inspection_id, "status": "inspecting"})
                else:
                    self.respond({"inspection_id": inspection_id, "status": "done",
                                  "decision": "PASS" if inspection_id == "INS-1" else "FAIL",
                                  "defects": [], "cv_candidates": [], "timings": {"total_inspection_ms": 123},
                                  "stitched_image": {"status": "uploaded"}})
            else:
                self.respond({"detail": "not found"}, 404)

        def do_POST(self):
            state["events"].append(("POST", self.path))
            if self.path == "/photo-progress/batches":
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                assert body == {"total": 2}
                self.respond({"batch_id": "batch-1", "total": 2, "completed": 0})
                return
            fields = self.form_fields()
            assert fields["file"].startswith(b"\x89PNG")
            if self.path == "/boards/golden/analyze":
                assert fields["width_mm"] == b"60.0" and fields["height_mm"] == b"40.0"
                self.respond({"ready": True, "similar_designs": [], "warnings": []})
            elif self.path == "/boards/golden":
                assert fields["board_name"] == b"Control"
                board = {"board_id": "PCB-0001", "board_name": "Control", "width_mm": 60,
                         "height_mm": 40, "golden": {"board_image_url": "/golden"}}
                state["boards"].append(board)
                self.respond(board, 201)
            elif self.path == "/inspections/from-photo":
                state["submissions"].append(fields)
                number = len(state["submissions"])
                self.respond({"identification_id": f"IDN-{number}", "inspection_id": f"INS-{number}",
                              "board_id": "PCB-0001", "result": {"result": "SKIPPED" if "board_id" in fields else "MATCH"},
                              "warnings": []})
            else:
                self.respond({"detail": "not found"}, 404)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        code = sim.main(["--all", "--base-url", f"http://127.0.0.1:{server.server_port}",
                         "--registration", str(registrations), "--queue", str(queue),
                         "--golden-dir", str(image_dir), "--inspection-dir", str(image_dir),
                         "--poll-interval", "0.01"])
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)
    assert code == 0
    assert len(state["submissions"]) == 2
    assert "board_id" not in state["submissions"][0]
    assert state["submissions"][1]["board_id"] == b"PCB-0001"
    assert state["submissions"][0]["batch_item"] == b"0"
    second_post = [i for i, event in enumerate(state["events"]) if event == ("POST", "/inspections/from-photo")][1]
    assert state["events"][:second_post].count(("GET", "/inspections/INS-1")) == 2
    output = capsys.readouterr().out
    assert "Result: PASS" in output and "Result: FAIL" in output
    assert "Completed inspections:    2" in output
