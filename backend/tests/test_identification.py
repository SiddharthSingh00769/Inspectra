"""
Identification of unknown boards through the API: overview frames in,
MATCH / UNCERTAIN / UNKNOWN out, and only a settled identification may
open an inspection (never an arbitrary golden reference).
"""

import os
import sys
import tempfile
from pathlib import Path

os.environ.setdefault("INSPECTRA_STORAGE_DIR", tempfile.mkdtemp(prefix="inspectra-test-"))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import cv2
import pytest
from fastapi.testclient import TestClient

import main
from inspection.overview_scanner import OverviewScanner
from inspection.scan_plan import camera_targets, plan_scan
from inspection.tests.overview_world import FixtureWorld
from sim.design_generator import generate_design, similar_design

PPM = 32.0
SIZES = {"D1": (40, 20), "D2": (40, 20), "D3": (25, 15), "D4": (12, 9)}


@pytest.fixture(scope="module")
def designs():
    return {name: generate_design(seed, *SIZES[name])
            for seed, name in enumerate(SIZES, start=1)}


@pytest.fixture(autouse=True)
def reset_state(monkeypatch):
    main.boards.clear()
    main.inspections.clear()
    main.identifications.clear()
    # The AI stub stays out of the way: OpenCV decides.
    monkeypatch.setattr(main, "MOCK_DECISION", "PASS")
    yield


@pytest.fixture
def client():
    return TestClient(main.app)


def encode(image) -> bytes:
    ok, data = cv2.imencode(".png", image)
    assert ok
    return data.tobytes()


def register(client, board_id, design, width_mm, height_mm, references=True):
    assert client.post("/boards", json={
        "board_id": board_id, "board_name": board_id,
        "width_mm": width_mm, "height_mm": height_mm,
    }).status_code == 201

    if not references:
        return

    for region in client.get(f"/boards/{board_id}/scan-plan").json()["regions"]:
        x1 = round(region["x_mm"] * PPM)
        crop = design[:, x1:x1 + round(region["width_mm"] * PPM)]
        response = client.post(
            f"/boards/{board_id}/references",
            data={"region_no": region["region_no"], "scan_x_mm": region["x_mm"]},
            files={"file": ("ref.png", encode(crop), "image/png")},
        )
        assert response.status_code == 201, response.text


def identify_board(client, fixture):
    """Sweeps the fixture as the machine would and returns the result."""

    started = client.post("/identifications")
    assert started.status_code == 201
    identification_id = started.json()["identification_id"]

    scan = OverviewScanner(main.CAMERA, main.OVERVIEW_SETTINGS).run(fixture.capture)
    for frame in scan.frames:
        response = client.post(
            f"/identifications/{identification_id}/frames",
            data={"frame_no": frame.frame_no, "camera_x_mm": frame.camera_x_mm},
            files={"file": ("f.png", encode(frame.image), "image/png")},
        )
        assert response.status_code == 200, response.text

    result = client.post(f"/identifications/{identification_id}/run")
    assert result.status_code == 200, result.text
    return result.json()


def register_all(client, designs):
    for name in ("D1", "D2", "D3"):
        register(client, name, designs[name], *SIZES[name])
    # Registered but its golden references never arrived: not a candidate.
    register(client, "D4", designs["D4"], *SIZES["D4"], references=False)


def test_unknown_board_identified_then_inspected_end_to_end(client, designs):
    register_all(client, designs)

    # A D3 board arrives 1.6 mm past the stopper, slightly skewed. The
    # API is told nothing about it but camera frames.
    board = designs["D3"].copy()
    fixture = FixtureWorld(board, PPM, main.CAMERA, offset_mm=1.6, skew_deg=0.4,
                           position_error_mm=0.05, seed=11)
    result = identify_board(client, fixture)

    assert result["status"] == "done"
    assert result["result"]["result"] == "MATCH"
    assert result["board_id"] == "D3"
    assert result["skipped_boards"] == ["D4"]
    boundary = result["overview"]["boundary"]
    assert boundary["width_mm"] == pytest.approx(25, abs=0.2)
    assert boundary["height_mm"] == pytest.approx(15, abs=0.2)
    assert boundary["x_start_mm"] == pytest.approx(1.6, abs=0.2)
    # The registered profile is what drives the detailed scan.
    matched = result["matched_board"]
    assert matched["width_mm"] == 25 and matched["references_complete"]
    assert matched["scan_plan"]["total_regions"] == plan_scan(25, 15, main.CAMERA).total_regions
    assert result["overview_image_url"] and result["board_image_url"]

    # Detailed inspection of the identified board (existing pipeline).
    created = client.post("/inspections", json={"identification_id": result["identification_id"]})
    assert created.status_code == 201, created.text
    inspection = created.json()
    assert inspection["board_id"] == "D3"
    offset = inspection["board_offset_mm"]
    assert offset == pytest.approx(1.6, abs=0.2)

    plan = plan_scan(25, 15, main.CAMERA)
    for region, target in zip(plan.regions, camera_targets(plan, offset, 0.1)):
        frame, machine_x = fixture.capture(target)
        # Positions are reported relative to the board, as before.
        response = client.post(
            f"/inspections/{inspection['inspection_id']}/regions",
            data={"region_no": region.region_no, "scan_x_mm": round(machine_x - offset, 3)},
            files={"file": ("r.png", encode(frame[:, :round(region.width_mm * main.CAMERA.native_px_per_mm)]), "image/png")},
        )
        assert response.status_code == 200, response.text

    assert client.post(f"/inspections/{inspection['inspection_id']}/run").status_code == 202
    detail = client.get(f"/inspections/{inspection['inspection_id']}").json()
    assert detail["status"] == "done"
    assert detail["identification_id"] == result["identification_id"]
    assert detail["decision"] == "PASS", detail["review_reasons"]

    sorted_ = client.post(f"/inspections/{inspection['inspection_id']}/sorted", json={"tray": "PASS"})
    assert sorted_.status_code == 200

    # One identification is one board: it cannot open a second inspection.
    again = client.post("/inspections", json={"identification_id": result["identification_id"]})
    assert again.status_code == 409


def test_unknown_design_never_gets_a_golden_reference(client, designs):
    register_all(client, designs)

    fixture = FixtureWorld(generate_design(77, 40, 20), PPM, main.CAMERA, seed=3)
    result = identify_board(client, fixture)

    assert result["result"]["result"] == "UNKNOWN"
    assert result["board_id"] is None and result["matched_board"] is None

    blocked = client.post("/inspections", json={"identification_id": result["identification_id"]})
    assert blocked.status_code == 409
    assert "operator" in blocked.json()["detail"]
    assert not main.inspections

    # A board_id that disagrees cannot bypass it either.
    blocked = client.post("/inspections", json={
        "identification_id": result["identification_id"], "board_id": "D1"})
    assert blocked.status_code == 409

    # The operator decides (here: it is a D1 after all).
    resolved = client.post(f"/identifications/{result['identification_id']}/resolve",
                           json={"board_id": "D1"})
    assert resolved.status_code == 200
    assert resolved.json()["board_id"] == "D1"
    created = client.post("/inspections", json={"identification_id": result["identification_id"]})
    assert created.status_code == 201 and created.json()["board_id"] == "D1"


def test_look_alike_designs_go_to_the_operator(client, designs):
    register(client, "D1", designs["D1"], 40, 20)
    register(client, "D1-REV-B", similar_design(designs["D1"], 2), 40, 20)

    result = identify_board(client, FixtureWorld(designs["D1"], PPM, main.CAMERA, seed=5))

    assert result["result"]["result"] == "UNCERTAIN"
    assert result["board_id"] is None
    assert client.post("/inspections", json={
        "identification_id": result["identification_id"]}).status_code == 409


def test_resolve_needs_complete_references(client, designs):
    register_all(client, designs)
    result = identify_board(client, FixtureWorld(generate_design(78, 30, 15), PPM, main.CAMERA, seed=2))
    response = client.post(f"/identifications/{result['identification_id']}/resolve",
                           json={"board_id": "D4"})
    assert response.status_code == 409


def test_frame_validation(client, designs):
    identification_id = client.post("/identifications").json()["identification_id"]
    fixture = FixtureWorld(designs["D3"], PPM, main.CAMERA, seed=1)

    def send(frame_no, x, image=None):
        frame = fixture.capture(min(x, 100))[0] if image is None else image
        return client.post(
            f"/identifications/{identification_id}/frames",
            data={"frame_no": frame_no, "camera_x_mm": x},
            files={"file": ("f.png", encode(frame), "image/png")},
        )

    assert send(1, -5).status_code == 200
    # Too far from frame 1: not enough overlap to stitch.
    too_far = send(2, -5 + main.CAMERA.fov_width_mm * 0.9)
    assert too_far.status_code == 422 and "overlaps" in too_far.json()["detail"]
    # Not a whole camera frame.
    assert send(2, 5, image=fixture.capture(5)[0][:600]).status_code == 422
    # Outside the sweep's range.
    assert send(2, 500).status_code == 400
    # A gap in the numbering: refused at run time.
    assert send(3, 15).status_code == 200
    assert client.post(f"/identifications/{identification_id}/run").status_code == 422


def test_inspection_still_opens_by_board_id(client, designs):
    register(client, "D3", designs["D3"], 25, 15)
    created = client.post("/inspections", json={"board_id": "D3"})
    assert created.status_code == 201
    assert created.json()["identification_id"] is None
    assert client.post("/inspections", json={}).status_code == 422
