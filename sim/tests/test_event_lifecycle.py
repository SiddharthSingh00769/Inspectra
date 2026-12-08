"""
Every board's event lifecycle, end to end through the real simulator
(IntegratedSimulator, scanner, virtual camera, servo, event logger),
with the backend replaced by a scripted fake: PASS, FAIL and REVIEW
decisions, an unidentified board held for the operator, and failures
that must be logged as failures, never as successes. Each run is
checked with the event auditor (sim/event_audit.py).

    python -m pytest sim/tests -q
"""

import csv
import json
import sys
import time
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from inspection.scan_plan import load_camera_config, plan_scan  # noqa: E402
from sim.api_client import APIError  # noqa: E402
from sim.design_generator import generate_design, save_design  # noqa: E402
from sim.event_audit import validate_run  # noqa: E402
from sim.inspection_runner import InspectionRunner  # noqa: E402
from sim.integrated import IntegratedSimulator  # noqa: E402

WIDTH, HEIGHT = 25.0, 15.0


class FakeAPI:
    """
    The backend endpoints the simulator uses. Decisions are handed out
    in inspection order (one board at a time on the belt).
    """

    base_url = "fake://backend"

    def __init__(self, decisions=(), identifications=(), fail_inspection=None,
                 wrong_tray=None):
        self.decisions = list(decisions)
        self.identifications = list(identifications)
        self.fail_inspection = fail_inspection
        self.wrong_tray = wrong_tray
        self.boards = {}
        self.inspections = {}
        self.identification_count = 0
        # What the simulator sent with its overview sweeps.
        self.sweeps = []
        self.position_sources = set()
        self.refused = {}

    def plan(self, board_id):
        board = self.boards[board_id]
        return plan_scan(board["width_mm"], board["height_mm"], load_camera_config()).to_dict()

    def health(self):
        return {"status": "healthy"}

    def get_boards(self):
        return {"boards": list(self.boards.values())}

    def register_board(self, board_id, board_name, width_mm, height_mm):
        self.boards[board_id] = {"board_id": board_id, "width_mm": width_mm,
                                 "height_mm": height_mm}

    def get_scan_plan(self, board_id):
        return self.plan(board_id)

    def upload_reference(self, **kwargs):
        return {}

    def create_inspection(self, board_id=None, identification_id=None):
        if identification_id is not None:
            board_id = self.identified[identification_id]
        number = len(self.inspections) + 1
        inspection_id = f"INS-{number:04d}"
        self.inspections[inspection_id] = {
            "inspection_id": inspection_id, "board_id": board_id,
            "decision": self.decisions[number - 1], "number": number,
            "identification_id": identification_id,
        }
        return {"inspection_id": inspection_id, "board_id": board_id,
                "board_offset_mm": 0.0, "identification_id": identification_id}

    def upload_region(self, inspection_id, image_path, region_no, scan_x_mm):
        assert Path(image_path).exists()
        total = self.plan(self.inspections[inspection_id]["board_id"])["total_regions"]
        return {"regions_received": region_no, "total_regions": total}

    def run_inspection(self, inspection_id):
        return {}

    def wait_for_result(self, inspection_id, poll_interval=0.5, timeout=120):
        record = self.inspections[inspection_id]
        if record["number"] == self.fail_inspection:
            raise APIError(f"Inspection {inspection_id} failed: injected")
        return {"inspection_id": inspection_id, "status": "done",
                "decision": record["decision"], "board_id": record["board_id"],
                "model_version": "fake", "defects": [], "cv_candidates": [],
                "review_reasons": [], "completed_at": "2026-01-01T00:00:00Z"}

    def record_sorted(self, inspection_id, tray):
        record = self.inspections[inspection_id]
        if record["number"] == self.wrong_tray:
            tray = "PASS" if tray == "FAIL" else "FAIL"
        return {"inspection_id": inspection_id, "decision": record["decision"],
                "sorted_tray": tray, "status": "sorting_recorded",
                "sorted_at": "2026-01-01T00:00:01Z"}

    @property
    def identified(self):
        return getattr(self, "_identified", {})

    def create_identification(self):
        self.identification_count += 1
        return {"identification_id": f"IDN-{self.identification_count:04d}"}

    def upload_overview_frame(self, identification_id, image_path, frame_no, camera_x_mm,
                              position_source=None):
        self.position_sources.add(position_source)
        return {}

    def run_identification(self, identification_id, sweep=None):
        self.sweeps.append(sweep)
        if sweep is not None and sweep["status"] != "complete":
            # As the backend: a failed sweep is refused (422), recorded.
            self.refused[identification_id] = {
                "identification_id": identification_id, "status": "sweep_failed",
                "board_id": None, "result": None, "overview": None,
                "sweep": {**sweep, "found_by": "machine", "verified_by_backend": False},
                "error": f"Overview sweep {sweep['status']}: {sweep['reason']}",
            }
            raise APIError("POST /run failed (422): sweep not complete", status_code=422)
        board_id = self.identifications[self.identification_count - 1]
        result = {
            "identification_id": identification_id, "status": "done",
            "board_id": board_id,
            "result": {"result": "MATCH" if board_id else "UNKNOWN",
                       "board_id": board_id, "confidence": 0.99 if board_id else 0.01,
                       "reasons": [] if board_id else ["No registered design matches"]},
            "overview": {"boundary": {"width_mm": WIDTH, "height_mm": HEIGHT,
                                      "x_start_mm": 0.0, "confidence": 0.9}},
            "matched_board": None,
        }
        if board_id:
            self._identified = {**self.identified, identification_id: board_id}
            result["matched_board"] = {**self.boards[board_id],
                                       "scan_plan": self.plan(board_id)}
        return result

    def get_identification(self, identification_id):
        return self.refused[identification_id]

    def close(self):
        pass


@pytest.fixture(scope="module")
def designs(tmp_path_factory):
    folder = tmp_path_factory.mktemp("designs")
    return {
        name: save_design(generate_design(seed, WIDTH, HEIGHT), folder / f"{name}.png")
        for seed, name in enumerate(("D-A", "D-B", "D-UNKNOWN"), start=1)
    }


def boards(designs, names, registered=lambda name: name != "D-UNKNOWN"):
    return [{
        "sample_id": f"PCB-{number:03d}", "board_id": name, "dataset": "test",
        "image_path": str(designs[name]), "golden_path": str(designs[name]),
        "width_mm": WIDTH, "height_mm": HEIGHT, "expected_decision": "PASS",
        "is_defective": False, "defect_count": 0, "registered": registered(name),
    } for number, name in enumerate(names, start=1)]


def run(tmp_path, metas, api, identify=False, max_seconds=400):
    runner = InspectionRunner(base_url="fake://", output_dir=tmp_path / "run-1", seed=1)
    runner.api = api
    sim = IntegratedSimulator(metas, runner, seed=3, surfaces=False, identify=identify)
    sim.paused = False
    steps = 0
    while sim.state not in ("COMPLETE", "ERROR"):
        sim.update(0.05)
        # Let the background jobs (inspection, confirmation) run, as the
        # real loop does between frames.
        time.sleep(0.001)
        steps += 1
        assert steps < max_seconds / 0.05, f"stuck in {sim.state}"
    sim.close()
    return sim


def events(sim, filename):
    with (sim.run_dir / filename).open(newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def actions_of(sim, sample_id):
    rows = [r for name in ("pcb_input.csv", "conveyor_node.csv", "camera_node.csv",
                           "tray_node.csv") for r in events(sim, name)
            if r["sample_id"] == sample_id]
    rows.sort(key=lambda r: (float(r["sim_time_s"]), r["timestamp"]))
    return rows


def test_pass_fail_review_lifecycles(tmp_path, designs):
    api = FakeAPI(decisions=["PASS", "FAIL", "REVIEW"])
    sim = run(tmp_path, boards(designs, ["D-A", "D-A", "D-B"]), api)

    assert sim.state == "COMPLETE", sim.error
    assert validate_run(sim.run_dir) == []

    run_record = json.loads((sim.run_dir / "run.json").read_text())
    assert run_record["status"] == "COMPLETE"
    assert run_record["results"]["completed"] == 3
    assert run_record["run_id"] == sim.run_id == sim.run_dir.name

    expected = {"PCB-001": ("PASS", "PASS"), "PCB-002": ("FAIL", "FAIL"),
                "PCB-003": ("REVIEW", "FAIL")}
    for sample, (decision, tray) in expected.items():
        rows = actions_of(sim, sample)
        by = {r["action"]: r for r in rows}
        assert json.loads(by["inspection_completed"]["output_data"])["decision"] == decision
        assert json.loads(by["pcb_sorting_completed"]["output_data"])["final_tray"] == tray
        servo = [r["action"] for r in rows if r["action"].startswith("servo_")]
        assert servo == ([] if decision == "PASS" else ["servo_extended", "servo_returned"])
        # sorting_started precedes the confirmation for every outcome.
        sequence = [r["action"] for r in rows]
        assert sequence.index("sorting_started") < sequence.index("sorting_confirmation_started")
        assert "sorting_confirmation_completed" in sequence
        assert {r["inspection_id"] for r in rows if r["action"] in (
            "inspection_completed", "sorting_started", "pcb_sorting_completed")} == {
            next(i for i, rec in api.inspections.items()
                 if rec["decision"] == decision)}


def test_identification_and_held_board(tmp_path, designs):
    api = FakeAPI(decisions=["PASS"], identifications=["D-A", None])
    sim = run(tmp_path, boards(designs, ["D-A", "D-UNKNOWN"]), api, identify=True)

    assert sim.state == "COMPLETE", sim.error
    assert validate_run(sim.run_dir) == []

    identified = actions_of(sim, "PCB-001")
    # board_id is unknown until the identification, then the match.
    first = [r["action"] for r in identified].index("pcb_identification_completed")
    assert all(not r["board_id"] for r in identified[1:first])
    assert all(r["board_id"] == "D-A" for r in identified[first:])
    assert all(r["identification_id"] == "IDN-0001" for r in identified[first:])

    held = actions_of(sim, "PCB-002")
    by = {r["action"]: r for r in held}
    assert "inspection_completed" not in by and "sorting_confirmation_started" not in by
    assert by["pcb_identification_completed"]["status"] == "HELD"
    sorting = json.loads(by["sorting_started"]["input_data"])
    assert sorting["inspection_decision"] is None and sorting["sort_reason"] == "UNIDENTIFIED"
    final = by["pcb_sorting_completed"]
    output = json.loads(final["output_data"])
    assert final["status"] == "HELD"
    assert output["final_tray"] == "FAIL" and output["sorting_verified"] is False
    assert output["report_decision"] == "UNIDENTIFIED"
    assert all(not r["board_id"] and not r["inspection_id"] for r in held[1:])
    assert {r["identification_id"] for r in held[1:] if r["identification_id"]} == {"IDN-0002"}
    # Only the input record carries the source design (ground truth).
    assert by["pcb_received"]["board_id"] == "D-UNKNOWN"
    assert json.loads(by["pcb_received"]["output_data"])["registered"] is False
    assert len(api.inspections) == 1


def test_failed_inspection_is_logged_not_hidden(tmp_path, designs):
    api = FakeAPI(decisions=["PASS", "PASS"], fail_inspection=2)
    sim = run(tmp_path, boards(designs, ["D-A", "D-A"]), api)

    assert sim.state == "ERROR"
    failed = [r for r in events(sim, "camera_node.csv") if r["status"] == "FAILED"]
    assert [(r["sample_id"], r["action"]) for r in failed] == [("PCB-002", "inspection_failed")]
    assert failed[0]["inspection_id"] == "INS-0002"
    assert "injected" in json.loads(failed[0]["output_data"])["error"]
    assert "PCB-002" not in {r["sample_id"] for r in events(sim, "tray_node.csv")}

    run_record = json.loads((sim.run_dir / "run.json").read_text())
    assert run_record["status"] == "ERROR" and "injected" in run_record["error"]
    kinds = {kind for kind, _ in validate_run(sim.run_dir)}
    assert {"failed-step", "run-record"} <= kinds


def test_tray_mismatch_is_logged_as_failed(tmp_path, designs):
    api = FakeAPI(decisions=["FAIL"], wrong_tray=1)
    sim = run(tmp_path, boards(designs, ["D-A"]), api)

    assert sim.state == "ERROR" and "mismatch" in sim.error
    tray = {r["action"]: r for r in events(sim, "tray_node.csv")}
    confirmation = tray["sorting_confirmation_completed"]
    assert confirmation["status"] == "FAILED"
    output = json.loads(confirmation["output_data"])
    assert output["confirmed_tray"] == "PASS" and output["matches_assigned_tray"] is False
    assert "pcb_sorting_completed" not in tray


def test_cli_returns_the_simulator_exit_code(monkeypatch):
    import sim.__main__ as cli
    import sim.integrated

    monkeypatch.setattr(sim.integrated, "main", lambda: 1)
    monkeypatch.setattr(sys, "argv", ["sim", "visual"])
    assert cli.main() == 1


# ------------------------------------------------------------
# Overview sweep: one automatic retry, then the operator
# ------------------------------------------------------------

def outputs(rows, action):
    return [json.loads(r["output_data"]) for r in rows if r["action"] == action]


def test_two_failed_sweeps_hold_the_board(tmp_path, designs):
    # Nothing on the fixture contrasts with the belt: both sweeps fail.
    blank = save_design(np.full((int(HEIGHT * 32), int(WIDTH * 32), 3), 40, np.uint8),
                        tmp_path / "blank.png")
    metas = boards({**designs, "D-UNKNOWN": blank}, ["D-UNKNOWN"])
    api = FakeAPI(identifications=[None])
    sim = run(tmp_path, metas, api, identify=True)

    assert sim.state == "COMPLETE", sim.error
    assert validate_run(sim.run_dir) == []
    rows = actions_of(sim, "PCB-001")
    sweeps = [r for r in rows if r["action"] == "overview_completed"]
    assert [r["status"] for r in sweeps] == ["FAILED", "FAILED"]
    assert [o["attempt"] for o in outputs(rows, "overview_completed")] == [1, 2]
    assert len(outputs(rows, "overview_retry")) == 1  # one retry, never more

    # Sent once, with its status: refused, never identified.
    assert len(api.sweeps) == 1 and api.sweeps[0]["status"] == "no_board"
    assert api.sweeps[0]["attempts"] == 2
    by = {r["action"]: r for r in rows}
    assert by["pcb_identification_completed"]["status"] == "HELD"
    identified = json.loads(by["pcb_identification_completed"]["output_data"])
    assert identified["sweep_status"] == "no_board" and identified["sweep_attempts"] == 2
    released = json.loads(by["board_released_from_station"]["output_data"])
    assert "after 2 attempt(s)" in released["reason"] and released["overview_attempts"] == 2
    final = json.loads(by["pcb_sorting_completed"]["output_data"])
    assert final["final_tray"] == "FAIL" and final["report_decision"] == "UNIDENTIFIED"
    assert not api.inspections


def test_failed_sweep_retried_once_then_identified(tmp_path, designs, monkeypatch):
    from sim.scanner import ScanController

    # The first sweep sees only belt (lighting off, say); the retry works.
    real_camera = InspectionRunner.physical_camera
    real_retry = ScanController.retry_overview

    def flaky_camera(self, board):
        camera = real_camera(self, board)
        capture = camera.capture_at
        camera.retried = False

        def capture_at(x):
            frame, position = capture(x)
            return (frame if camera.retried else np.full_like(frame, 40)), position

        camera.capture_at = capture_at
        return camera

    def retry(self):
        self.camera.retried = True
        real_retry(self)

    monkeypatch.setattr(InspectionRunner, "physical_camera", flaky_camera)
    monkeypatch.setattr(ScanController, "retry_overview", retry)

    api = FakeAPI(decisions=["PASS"], identifications=["D-A"])
    sim = run(tmp_path, boards(designs, ["D-A"]), api, identify=True)

    assert sim.state == "COMPLETE", sim.error
    assert validate_run(sim.run_dir) == []
    rows = actions_of(sim, "PCB-001")
    assert [r["status"] for r in rows if r["action"] == "overview_completed"] == ["FAILED", "SUCCESS"]
    assert len(outputs(rows, "overview_retry")) == 1
    assert api.sweeps == [{"status": "complete", "reason": api.sweeps[0]["reason"], "attempts": 2}]
    assert api.position_sources == {"simulated"}
    assert len(api.inspections) == 1
