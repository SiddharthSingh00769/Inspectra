"""
Regression on real images (tests/data/real): two registered golden PCB
images and photos of them, through the real API (register, then
POST /inspections/from-photo).

- pcb2: a golden and a photo of the same board with one small defect (a
  dark mark on a trace at about 17.7 x 4.6 mm). The inspection reported
  34 candidates: 33 thin differences along pad and hole edges from a
  scale mismatch between the two images (a similarity alignment cannot
  model it), and the defect. It must report the defect alone.
- pcb1: a golden rendered in other colours than the photo (a trace is
  darker than the solder mask in one, brighter in the other). The photo
  was UNCERTAIN (0.47); it must be identified, and the inspection must
  say the reference does not match the board's appearance.
"""

import os
import sys
import tempfile
from pathlib import Path

os.environ.setdefault("INSPECTRA_STORAGE_DIR", tempfile.mkdtemp(prefix="inspectra-test-"))

import pytest
from fastapi.testclient import TestClient

import main
from synthetic import stub_ai
from inspection.scan_plan import CameraConfig, load_config

DATA = Path(__file__).resolve().parent / "data" / "real"
# These boards (up to 40 mm tall) need the real camera (57.6 mm field of
# view), not the one the other backend tests pin (27.5 mm).
REAL_CONFIG = Path(__file__).resolve().parents[2] / "config" / "machine.yaml"
DESIGNS = {"pcb1": (60.0, 40.0), "pcb2": (32.2, 29.8)}


@pytest.fixture(autouse=True)
def reset_state(monkeypatch):
    main.boards.clear()
    main.inspections.clear()
    main.identifications.clear()
    # The AI stub stays out of the way: OpenCV decides.
    stub_ai(monkeypatch, main, "PASS")
    monkeypatch.setattr(main, "CAMERA", CameraConfig.from_config(load_config(REAL_CONFIG)))
    yield


def register(client, name):
    width, height = DESIGNS[name]
    response = client.post(
        "/boards/golden",
        data={"board_name": name, "width_mm": width, "height_mm": height},
        files={"file": ("golden.png", (DATA / f"{name}_golden.png").read_bytes(), "image/png")},
    )
    assert response.status_code == 201, response.text
    return response.json()


def inspect(client, name, **fields):
    response = client.post(
        "/inspections/from-photo", data=fields,
        files={"file": ("photo.png", (DATA / f"{name}_photo.png").read_bytes(), "image/png")},
    )
    assert response.status_code == 200, response.text
    return response.json()


def test_registration_of_the_real_goldens():
    client = TestClient(main.app)
    for name, (width, height) in DESIGNS.items():
        board = register(client, name)
        analysis = board["golden"]["analysis"]
        assert (board["width_mm"], board["height_mm"]) == (width, height)
        assert analysis["located_by"] == "detected"
        assert analysis["aspect_error_percent"] <= 3
        # Detail per axis, from the detected board and the typed size.
        assert analysis["px_per_mm_x"] == pytest.approx(analysis["board_px"][0] / width, rel=1e-3)
        assert analysis["px_per_mm_y"] == pytest.approx(analysis["board_px"][1] / height, rel=1e-3)
        assert min(analysis["px_per_mm_x"], analysis["px_per_mm_y"]) >= 20
        assert board["references_complete"]


def test_one_defect_is_one_candidate():
    client = TestClient(main.app)
    board_id = register(client, "pcb2")["board_id"]
    body = inspect(client, "pcb2")
    assert body["result"]["result"] == "MATCH" and body["board_id"] == board_id

    detail = client.get(f"/inspections/{body['inspection_id']}").json()
    candidates = detail["cv_candidates"]
    assert len(candidates) == 1, [c["bbox_mm"] for c in candidates]  # was 34
    x1, y1, x2, y2 = candidates[0]["bbox_mm"]
    assert 17.0 <= x1 <= x2 <= 18.5 and 4.0 <= y1 <= y2 <= 5.3
    assert detail["decision"] == "REVIEW"
    # The reference matches the board: no reference reason.
    assert not any("golden reference does not look like" in r for r in detail["review_reasons"])


def test_photo_of_a_differently_rendered_golden_is_identified():
    client = TestClient(main.app)
    board_id = register(client, "pcb1")["board_id"]
    body = inspect(client, "pcb1")

    result = body["result"]
    assert result["result"] == "MATCH", result["reasons"]  # was UNCERTAIN, 0.47
    assert body["board_id"] == board_id
    assert result["candidates"][0]["layout_features"] >= 100  # was 64

    # The inspection does not pass it off as clean or as defects alone:
    # it says the reference does not look like the board.
    detail = client.get(f"/inspections/{body['inspection_id']}").json()
    assert detail["decision"] == "REVIEW"
    assert any("golden reference does not look like this board" in r
               for r in detail["review_reasons"])


def test_a_different_real_design_is_not_matched():
    client = TestClient(main.app)
    register(client, "pcb2")
    body = inspect(client, "pcb1")
    assert body["result"]["result"] != "MATCH"
    assert body["inspection_id"] is None
