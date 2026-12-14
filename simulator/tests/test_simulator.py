"""Standalone client tests: all HTTP behavior is mocked, no AWS calls."""

import csv
from pathlib import Path
from unittest.mock import Mock

import pytest
import requests
from PIL import Image

from simulator import simulator as sim


@pytest.fixture
def image(tmp_path):
    path = tmp_path / "board.png"
    Image.new("RGB", (32, 24), "green").save(path)
    return path


@pytest.fixture
def board():
    return {"board_id": "PCB-0001", "board_name": "Control", "width_mm": 60,
            "height_mm": 40, "golden": {"board_image_url": "/golden.png"}}


class Clock:
    def __init__(self):
        self.now = 0
        self.sleeps = []

    def monotonic(self):
        return self.now

    def sleep(self, value):
        self.sleeps.append(value)
        self.now += value


class FakeClient:
    request_timeout = 10

    def __init__(self, decisions=("PASS", "FAIL")):
        self.events = []
        self.decisions = list(decisions)
        self.submitted = 0
        self.polls = {}

    def post(self, path, **kwargs):
        self.events.append(("POST", path, kwargs))
        if path == "/photo-progress/batches":
            return {"batch_id": "batch-1"}
        if path == "/inspections/from-photo":
            self.submitted += 1
            mode = "SKIPPED" if "board_id" in kwargs["fields"] else "MATCH"
            return {"identification_id": f"IDN-{self.submitted}", "result": {"result": mode},
                    "inspection_id": f"INS-{self.submitted}", "board_id": "PCB-0001", "warnings": []}
        if path == "/boards/golden/analyze":
            return {"ready": True, "similar_designs": [], "warnings": []}
        if path == "/boards/golden":
            return {"board_id": "PCB-0002", "board_name": kwargs["fields"]["board_name"],
                    "width_mm": 60, "height_mm": 40, "golden": {"board_image_url": "/golden"}}
        raise AssertionError(path)

    def get(self, path, **kwargs):
        self.events.append(("GET", path, kwargs))
        inspection_id = path.rsplit("/", 1)[1]
        self.polls[inspection_id] = self.polls.get(inspection_id, 0) + 1
        if self.polls[inspection_id] == 1:
            return {"inspection_id": inspection_id, "status": "inspecting"}
        number = int(inspection_id.split("-")[1])
        return {"inspection_id": inspection_id, "status": "done", "decision": self.decisions[number - 1],
                "defects": [], "cv_candidates": [], "timings": {"total_inspection_ms": 400},
                "stitched_image": {"status": "uploaded"}}


def write_csv(path, headers, rows):
    with path.open("w", encoding="utf-8", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=headers)
        writer.writeheader()
        writer.writerows(rows)


def test_registration_uses_existing_golden_endpoints(image):
    client = FakeClient()
    row = sim.Registration(2, "New design", 60, 40, image, "example")
    boards = []
    assert sim.register_rows(client, [row], boards, continue_on_error=False, reuse_existing=False) == (1, 0, False)
    assert [event[1] for event in client.events] == ["/boards/golden/analyze", "/boards/golden"]
    assert client.events[-1][2]["fields"] == {"board_name": "New design", "width_mm": "60", "height_mm": "40", "description": "example"}
    assert boards[0]["board_id"] == "PCB-0002"


def test_duplicate_by_id_and_explicit_name_reuse(image, board):
    client = FakeClient()
    exact = sim.Registration(2, "PCB-0001", 60, 40, image)
    assert sim.register_rows(client, [exact], [board], continue_on_error=False, reuse_existing=False) == (0, 1, False)
    same_name = sim.Registration(3, "Control", 60, 40, image)
    assert sim.register_rows(client, [same_name], [board], continue_on_error=False, reuse_existing=False) == (0, 0, True)
    assert sim.register_rows(client, [same_name], [board], continue_on_error=False, reuse_existing=True) == (0, 1, False)
    assert client.events == []


def test_same_name_wrong_dimensions_never_reused(image, board):
    row = sim.Registration(2, "Control", 50, 40, image)
    client = FakeClient()
    assert sim.register_rows(client, [row], [board], continue_on_error=True, reuse_existing=True) == (0, 0, True)
    assert not client.events


def test_likely_duplicate_analysis_prevents_registration(image):
    client = FakeClient()
    original = client.post
    def post(path, **kwargs):
        if path == "/boards/golden/analyze":
            client.events.append(("POST", path, kwargs))
            return {"ready": True, "similar_designs": [{"board_id": "PCB-8", "likely_same_design": True}]}
        return original(path, **kwargs)
    client.post = post
    assert sim.register_rows(client, [sim.Registration(2, "New", 60, 40, image)], [],
                             continue_on_error=False, reuse_existing=False)[2]
    assert [event[1] for event in client.events] == ["/boards/golden/analyze"]


@pytest.mark.parametrize("width", ["0", "-2", "nan", "inf", "words"])
def test_invalid_registration_dimensions_rejected(tmp_path, image, width):
    path = tmp_path / "registrations.csv"
    write_csv(path, ["board_type", "width_mm", "height_mm", "image"],
              [{"board_type": "A", "width_mm": width, "height_mm": "40", "image": image.name}])
    result = sim.read_registrations(path, tmp_path)
    assert result.total == 1 and not result.valid and result.errors


def test_missing_corrupt_and_unsupported_images_rejected(tmp_path):
    (tmp_path / "broken.png").write_bytes(b"not an image")
    (tmp_path / "unsupported.bmp").write_bytes(b"image")
    for name in ["missing.png", "broken.png", "unsupported.bmp"]:
        with pytest.raises(sim.SimulatorError):
            sim.validate_image(name, tmp_path)


def test_csv_headers_and_duplicate_pcb_ids_checked(tmp_path, image):
    invalid = tmp_path / "invalid.csv"
    invalid.write_text("pcb_id,image\nP1,board.png\n", encoding="utf-8")
    with pytest.raises(sim.SimulatorError, match="missing columns"):
        sim.read_inspections(invalid, tmp_path, 3, None)
    path = tmp_path / "queue.csv"
    fields = ["pcb_id", "image", "board_type", "delay_seconds"]
    write_csv(path, fields, [{"pcb_id": "P1", "image": image.name, "board_type": "AUTO", "delay_seconds": "3"},
                             {"pcb_id": "p1", "image": image.name, "board_type": "AUTO", "delay_seconds": "3"}])
    result = sim.read_inspections(path, tmp_path, 3, None)
    assert len(result.valid) == 1 and "duplicate" in result.errors[0]


def test_auto_and_manual_are_strictly_sequential_and_fail_does_not_stop(image, board, capsys):
    rows = sim.InputRows(total=2, valid=[sim.Inspection(2, "P1", image, "AUTO", 3),
                                         sim.Inspection(3, "P2", image, "Control", 5)])
    client, clock = FakeClient(), Clock()
    summary = sim.inspect_rows(client, rows, [board], continue_on_error=False, inspection_timeout=30,
                               poll_interval=2, monotonic=clock.monotonic, sleep=clock.sleep)
    posts = [event for event in client.events if event[1] == "/inspections/from-photo"]
    assert len(posts) == 2
    assert "board_id" not in posts[0][2]["fields"]
    assert posts[1][2]["fields"]["board_id"] == "PCB-0001"
    assert posts[0][2]["fields"]["batch_item"] == "0" and posts[1][2]["fields"]["batch_item"] == "1"
    second_post = client.events.index(posts[1])
    assert len([event for event in client.events[:second_post] if event[1] == "/inspections/INS-1"]) == 2
    assert clock.sleeps == [2, 3, 2]
    assert (summary.total, summary.completed, summary.passed, summary.failed, summary.errors, summary.not_processed) == (2, 2, 1, 1, 0, 0)
    assert "Backend inspection time: 0.40 seconds" in capsys.readouterr().out


def test_delay_override_and_default(tmp_path, image):
    path = tmp_path / "queue.csv"
    fields = ["pcb_id", "image", "board_type", "delay_seconds"]
    write_csv(path, fields, [{"pcb_id": "P1", "image": image.name, "board_type": "AUTO", "delay_seconds": ""},
                             {"pcb_id": "P2", "image": image.name, "board_type": "AUTO", "delay_seconds": "9"}])
    assert [row.delay_seconds for row in sim.read_inspections(path, tmp_path, 3, None).valid] == [3, 9]
    assert [row.delay_seconds for row in sim.read_inspections(path, tmp_path, 3, 5).valid] == [5, 5]


def test_unidentified_pcb_is_reported_without_inspection(image, capsys):
    client = FakeClient()
    original = client.post
    def post(path, **kwargs):
        if path == "/inspections/from-photo":
            return {"identification_id": "IDN-1", "inspection_id": None,
                    "result": {"result": "UNKNOWN"}, "warnings": []}
        return original(path, **kwargs)
    client.post = post
    rows = sim.InputRows(total=1, valid=[sim.Inspection(2, "P1", image, "AUTO", 0)])
    result = sim.inspect_rows(client, rows, [], continue_on_error=False, inspection_timeout=10, poll_interval=1)
    assert result.unidentified == 1 and result.completed == 0 and result.errors == 0
    assert "No inspection started" in capsys.readouterr().out


def test_unregistered_and_ambiguous_types_fail_preflight(image, board):
    rows = sim.InputRows(total=2, valid=[sim.Inspection(2, "P1", image, "missing", 0),
                                         sim.Inspection(3, "P2", image, "Control", 0)])
    sim.preflight_inspections(rows, [board, {**board, "board_id": "PCB-0002"}])
    assert len(rows.errors) == 2 and not rows.valid
    assert "not registered" in rows.errors[0] and "ambiguous" in rows.errors[1]


def test_timeout_after_submission_stops_even_with_continue(image):
    client = FakeClient()
    original = client.post
    def post(path, **kwargs):
        if path == "/inspections/from-photo":
            client.events.append(("POST", path, kwargs))
            raise sim.UnknownState("request timed out")
        return original(path, **kwargs)
    client.post = post
    rows = sim.InputRows(total=2, valid=[sim.Inspection(2, "P1", image, "AUTO", 0),
                                         sim.Inspection(3, "P2", image, "AUTO", 0)])
    result = sim.inspect_rows(client, rows, [], continue_on_error=True, inspection_timeout=5, poll_interval=1)
    assert result.errors == 1 and result.not_processed == 1
    assert len([event for event in client.events if event[1] == "/inspections/from-photo"]) == 1


@pytest.mark.parametrize("exception", [requests.Timeout("timed out"), requests.ConnectionError("disconnected"), OSError("connection lost")])
def test_real_client_never_retries_ambiguous_post(image, exception):
    session = Mock()
    session.post.side_effect = exception
    client = sim.InspectraClient("https://example.test", 2, session)
    with pytest.raises(sim.UnknownState, match="may have accepted"):
        client.post("/inspections/from-photo", image=image, fields={})
    assert session.post.call_count == 1
    assert session.post.call_args.kwargs["allow_redirects"] is False


def test_missing_image_before_post_is_a_known_local_error(tmp_path):
    session = Mock()
    client = sim.InspectraClient("http://localhost:8000", 2, session)
    with pytest.raises(sim.SimulatorError) as exc:
        client.post("/inspections/from-photo", fields={}, image=tmp_path / "missing.png")
    assert not isinstance(exc.value, sim.UnknownState)
    session.post.assert_not_called()


def test_read_errors_are_retried_safely_until_deadline():
    client, clock = FakeClient(), Clock()
    client.get = Mock(side_effect=sim.SimulatorError("offline"))
    with pytest.raises(sim.UnknownState, match="state is unknown"):
        sim.poll_inspection(client, "INS-1", 3, interval=1, monotonic=clock.monotonic, sleep=clock.sleep)
    assert client.get.call_count == 3


def test_unknown_status_stops_polling():
    client = FakeClient()
    client.get = Mock(return_value={"inspection_id": "INS-1", "status": "mystery"})
    with pytest.raises(sim.UnknownState, match="unknown state"):
        sim.poll_inspection(client, "INS-1", 50, interval=1, monotonic=lambda: 0, sleep=lambda _: None)


def test_waits_for_image_upload_outcome_after_decision():
    client, clock = FakeClient(), Clock()
    client.get = Mock(side_effect=[
        {"inspection_id": "INS-1", "status": "done", "decision": "PASS", "stitched_image": None},
        {"inspection_id": "INS-1", "status": "done", "decision": "PASS", "stitched_image": {"status": "uploaded"}},
    ])
    result = sim.poll_inspection(client, "INS-1", 10, interval=1, monotonic=clock.monotonic, sleep=clock.sleep)
    assert client.get.call_count == 2 and clock.sleeps == [1]
    assert result["stitched_image"]["status"] == "uploaded"


def test_failed_upload_is_known_terminal_outcome():
    client = FakeClient()
    client.get = Mock(return_value={"inspection_id": "INS-1", "status": "done", "decision": "FAIL", "stitched_image": {"status": "failed"}})
    result = sim.poll_inspection(client, "INS-1", 10, interval=1, monotonic=lambda: 0, sleep=lambda _: None)
    assert result["decision"] == "FAIL" and result["stitched_image"]["status"] == "failed"


def test_timeout_after_decision_reports_unconfirmed_upload():
    client, clock = FakeClient(), Clock()
    client.get = Mock(return_value={"inspection_id": "INS-1", "status": "done", "decision": "PASS", "stitched_image": None})
    with pytest.raises(sim.UnknownState, match="decision was complete.*upload outcome is unconfirmed"):
        sim.poll_inspection(client, "INS-1", 2, interval=1, monotonic=clock.monotonic, sleep=clock.sleep)


def test_dry_run_validates_without_network(tmp_path, image, monkeypatch, capsys):
    path = tmp_path / "queue.csv"
    write_csv(path, ["pcb_id", "image", "board_type", "delay_seconds"],
              [{"pcb_id": "P1", "image": image.name, "board_type": "AUTO", "delay_seconds": "3"}])
    monkeypatch.setattr(requests.Session, "get", lambda *a, **k: pytest.fail("network GET in dry run"))
    monkeypatch.setattr(requests.Session, "post", lambda *a, **k: pytest.fail("network POST in dry run"))
    assert sim.main(["--inspect", "--dry-run", "--queue", str(path), "--inspection-dir", str(tmp_path)]) == 0
    assert "No network requests were sent" in capsys.readouterr().out


def test_all_dry_run_validates_registration_and_inspection_without_network(tmp_path, image, monkeypatch):
    registration = tmp_path / "registration.csv"
    write_csv(registration, ["board_type", "width_mm", "height_mm", "image"],
              [{"board_type": "Control", "width_mm": "60", "height_mm": "40", "image": image.name}])
    queue = tmp_path / "queue.csv"
    write_csv(queue, ["pcb_id", "image", "board_type", "delay_seconds"],
              [{"pcb_id": "P1", "image": image.name, "board_type": "Control", "delay_seconds": "0"}])
    monkeypatch.setattr(requests.Session, "get", lambda *a, **k: pytest.fail("network GET in dry run"))
    monkeypatch.setattr(requests.Session, "post", lambda *a, **k: pytest.fail("network POST in dry run"))
    assert sim.main(["--all", "--dry-run", "--registration", str(registration), "--queue", str(queue),
                     "--golden-dir", str(tmp_path), "--inspection-dir", str(tmp_path)]) == 0


def test_continue_after_terminal_inspection_error(image):
    client, clock = FakeClient(("PASS", "PASS")), Clock()
    original = client.get
    def get(path, **kwargs):
        if path == "/inspections/INS-1":
            return {"inspection_id": "INS-1", "status": "error", "error": "bad image"}
        return original(path, **kwargs)
    client.get = get
    rows = sim.InputRows(total=2, valid=[sim.Inspection(2, "P1", image, "AUTO", 0),
                                         sim.Inspection(3, "P2", image, "AUTO", 0)])
    result = sim.inspect_rows(client, rows, [], continue_on_error=True, inspection_timeout=10,
                              poll_interval=1, monotonic=clock.monotonic, sleep=clock.sleep)
    assert (result.errors, result.completed, result.not_processed) == (1, 1, 0)


def test_interrupt_stops_without_submitting_next_pcb(image, capsys):
    client = FakeClient()
    client.get = Mock(side_effect=KeyboardInterrupt)
    rows = sim.InputRows(total=2, valid=[sim.Inspection(2, "P1", image, "AUTO", 0),
                                         sim.Inspection(3, "P2", image, "AUTO", 0)])
    with pytest.raises(KeyboardInterrupt):
        sim.inspect_rows(client, rows, [], continue_on_error=True, inspection_timeout=10, poll_interval=1)
    assert len([event for event in client.events if event[1] == "/inspections/from-photo"]) == 1
    output = capsys.readouterr().out
    assert "may still be running" in output and "Not processed:" in output


def test_registration_timeout_is_not_retried(image):
    session = Mock()
    session.post.side_effect = requests.ReadTimeout("timeout")
    client = sim.InspectraClient("http://localhost:8000", 2, session)
    with pytest.raises(sim.UnknownState):
        client.post("/boards/golden", fields={"board_name": "New"}, image=image)
    assert session.post.call_count == 1


def test_server_error_after_inspection_post_is_ambiguous(image):
    session = Mock()
    session.post.return_value.status_code = 503
    session.post.return_value.json.return_value = {"detail": "service unavailable"}
    client = sim.InspectraClient("http://localhost:8000", 2, session)
    with pytest.raises(sim.UnknownState, match="503"):
        client.post("/inspections/from-photo", fields={}, image=image)
    assert session.post.call_count == 1


@pytest.mark.parametrize("status", [408, 425, 429])
def test_intermediary_timeout_or_rate_limit_after_post_is_ambiguous(image, status):
    session = Mock()
    session.post.return_value.status_code = status
    session.post.return_value.json.return_value = {"detail": "try later"}
    client = sim.InspectraClient("http://localhost:8000", 2, session)
    with pytest.raises(sim.UnknownState):
        client.post("/inspections/from-photo", fields={}, image=image)
    assert session.post.call_count == 1


@pytest.mark.parametrize("url", ["http://[broken", "http://localhost:invalid", "http://localhost:0"])
def test_invalid_backend_urls_are_reported_cleanly(url):
    with pytest.raises(sim.SimulatorError):
        sim.InspectraClient(url, 2)


@pytest.mark.parametrize("continue_on_error,expected_submissions", [(False, 1), (True, 2)])
def test_failed_image_upload_is_reported_and_controls_continuation(image, continue_on_error, expected_submissions):
    client, clock = FakeClient(), Clock()
    original = client.get
    def get(path, **kwargs):
        response = original(path, **kwargs)
        if path == "/inspections/INS-1" and response["status"] == "done":
            response["stitched_image"] = {"status": "failed"}
        return response
    client.get = get
    rows = sim.InputRows(total=2, valid=[sim.Inspection(2, "P1", image, "AUTO", 0),
                                         sim.Inspection(3, "P2", image, "AUTO", 0)])
    result = sim.inspect_rows(client, rows, [], continue_on_error=continue_on_error,
                              inspection_timeout=20, poll_interval=1,
                              monotonic=clock.monotonic, sleep=clock.sleep)
    assert result.upload_failures == 1
    assert result.not_processed == 2 - expected_submissions
    assert len([event for event in client.events if event[1] == "/inspections/from-photo"]) == expected_submissions


def test_malformed_successful_submission_is_ambiguous(image):
    session = Mock()
    session.post.return_value.status_code = 200
    session.post.return_value.json.side_effect = ValueError("not JSON")
    client = sim.InspectraClient("http://localhost:8000", 2, session)
    with pytest.raises(sim.UnknownState, match="outcome cannot be confirmed"):
        client.post("/inspections/from-photo", fields={}, image=image)
    assert session.post.call_count == 1


def test_all_mode_never_inspects_when_registration_fails(tmp_path, image, monkeypatch, capsys):
    registration = tmp_path / "registration.csv"
    write_csv(registration, ["board_type", "width_mm", "height_mm", "image"],
              [{"board_type": "Control", "width_mm": "60", "height_mm": "40", "image": image.name}])
    queue = tmp_path / "queue.csv"
    write_csv(queue, ["pcb_id", "image", "board_type", "delay_seconds"],
              [{"pcb_id": "P1", "image": image.name, "board_type": "AUTO", "delay_seconds": "0"}])
    client = FakeClient()
    client.base_url = "http://localhost:8000"
    client.close = Mock()
    client.get = Mock(side_effect=lambda path: {"status": "healthy"} if path == "/health" else {"boards": []})
    client.post = Mock(return_value={"ready": False, "plan_error": "invalid reference", "warnings": []})
    monkeypatch.setattr(sim, "InspectraClient", lambda *_args: client)
    assert sim.main(["--all", "--continue-on-error", "--registration", str(registration),
                     "--queue", str(queue), "--golden-dir", str(tmp_path), "--inspection-dir", str(tmp_path)]) == 1
    assert client.post.call_count == 1
    assert client.post.call_args.args[0] == "/boards/golden/analyze"
    assert "inspection phase will not start" in capsys.readouterr().out


def test_cli_returns_failure_for_image_upload_failure(tmp_path, image, monkeypatch):
    queue = tmp_path / "queue.csv"
    write_csv(queue, ["pcb_id", "image", "board_type", "delay_seconds"],
              [{"pcb_id": "P1", "image": image.name, "board_type": "AUTO", "delay_seconds": "0"}])
    client = FakeClient()
    client.base_url = "http://localhost:8000"
    client.close = Mock()
    client.get = Mock(side_effect=lambda path: {"status": "healthy"} if path == "/health" else {"boards": []})
    monkeypatch.setattr(sim, "InspectraClient", lambda *_args: client)
    monkeypatch.setattr(sim, "inspect_rows", lambda *_args, **_kwargs: sim.Summary(total=1, completed=1, passed=1, upload_failures=1))
    assert sim.main(["--inspect", "--queue", str(queue), "--inspection-dir", str(tmp_path)]) == 1
