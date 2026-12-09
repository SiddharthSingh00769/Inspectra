"""
Registering a design from one whole-board golden image and the
operator's width and height in mm (POST /boards/golden/analyze, then
POST /boards/golden): the PCB ID is assigned by the backend; the board
is found in the image (outline, else solder-mask colour, else the whole
image with a warning); its proportions must match the typed size within
3 % and it must show at least 20 px/mm; the per-region references are
cut along the scan plan; and the extracted features identify a new board
of the same design. A design is never registered without a size.
"""

import os
import sys
import tempfile
from dataclasses import replace
from pathlib import Path

os.environ.setdefault("INSPECTRA_STORAGE_DIR", tempfile.mkdtemp(prefix="inspectra-test-"))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import cv2
import numpy as np
import pytest
from fastapi.testclient import TestClient

import main
from synthetic import stub_ai
from inspection.scan_plan import camera_targets, plan_scan
from inspection.tests.overview_world import FixtureWorld
from sim.design_generator import generate_design, similar_design

PPM = 32.0  # generate_design's resolution
SIZE = {"width_mm": 40, "height_mm": 20}  # the design below


@pytest.fixture(scope="module")
def design():
    return generate_design(21, 40, 20)


@pytest.fixture(autouse=True)
def reset_state(monkeypatch):
    main.boards.clear()
    main.inspections.clear()
    main.identifications.clear()
    stub_ai(monkeypatch, main, "PASS")
    yield


@pytest.fixture
def client():
    return TestClient(main.app)


def png(image) -> bytes:
    ok, data = cv2.imencode(".png", image)
    assert ok
    return data.tobytes()


def on_background(image, margin=60, angle=0.0, colour=(235, 235, 235)):
    """The board lying on a plain background, optionally rotated."""
    h, w = image.shape[:2]
    canvas = np.full((h + 2 * margin, w + 2 * margin, 3), colour, np.uint8)
    canvas[margin:margin + h, margin:margin + w] = image
    if angle:
        matrix = cv2.getRotationMatrix2D((canvas.shape[1] / 2, canvas.shape[0] / 2), angle, 1.0)
        canvas = cv2.warpAffine(canvas, matrix, (canvas.shape[1], canvas.shape[0]),
                                flags=cv2.INTER_LINEAR, borderValue=colour)
    return canvas


def mask_colour(image):
    """The board's solder-mask colour: its commonest pixel."""
    values, counts = np.unique(image.reshape(-1, 3), axis=0, return_counts=True)
    return tuple(int(v) for v in values[counts.argmax()])


def analyze(client, image_bytes, **fields):
    return client.post("/boards/golden/analyze",
                       data={k: str(v) for k, v in fields.items()},
                       files={"file": ("golden.png", image_bytes, "image/png")})


def register(client, image_bytes, name="Controller", **fields):
    return client.post("/boards/golden",
                       data={"board_name": name, **{k: str(v) for k, v in fields.items()}},
                       files={"file": ("golden.png", image_bytes, "image/png")})


def test_board_ids_are_assigned(client):
    first = client.post("/boards", json={"board_name": "A", "width_mm": 30, "height_mm": 15})
    second = client.post("/boards", json={"board_name": "B", "width_mm": 30, "height_mm": 15})
    assert first.status_code == second.status_code == 201
    assert (first.json()["board_id"], second.json()["board_id"]) == ("PCB-0001", "PCB-0002")
    # A machine may still name a design; it is never overwritten.
    named = client.post("/boards", json={"board_id": "PCB-0003", "board_name": "C",
                                         "width_mm": 30, "height_mm": 15})
    assert named.status_code == 201
    assert client.post("/boards", json={"board_name": "D", "width_mm": 30,
                                        "height_mm": 15}).json()["board_id"] == "PCB-0004"


def test_analysis_shows_the_detected_boundary(client, design):
    response = analyze(client, png(on_background(design, angle=3.0)), **SIZE)
    assert response.status_code == 200, response.text
    report = response.json()

    analysis = report["analysis"]
    assert analysis["located_by"] == "detected"
    assert abs(analysis["angle_deg"]) == pytest.approx(3.0, abs=0.3)
    # Where the board lies in the uploaded image, for the preview overlay.
    assert len(analysis["corners_px"]) == 4
    assert analysis["board_px"][0] == pytest.approx(1280, abs=6)
    assert analysis["board_px"][1] == pytest.approx(640, abs=6)
    assert analysis["px_per_mm_x"] == pytest.approx(PPM, abs=0.3)
    assert analysis["px_per_mm_y"] == pytest.approx(PPM, abs=0.3)
    assert analysis["aspect_error_percent"] < 1
    assert analysis["aspect_tolerance_percent"] == 3
    assert analysis["scale_source"] == "user_dimensions"
    assert "size_status" not in report

    # Regions follow from the width, not a fixed count.
    assert report["scan_plan"]["total_regions"] == plan_scan(40, 20, main.CAMERA).total_regions
    assert report["ready"] and report["features"]["layout_keypoints"] >= 100
    assert report["board_preview"].startswith("data:image/jpeg;base64,")
    # 32 px/mm is less than the (test) camera's 46.5: said, not refused.
    assert any("less detail" in w for w in report["warnings"])
    assert not main.boards  # analysis registers nothing


@pytest.mark.parametrize("fields", [{}, {"width_mm": 40}, {"height_mm": 20}])
def test_both_dimensions_are_required(client, design, fields):
    assert analyze(client, png(design), **fields).status_code == 422
    refused = register(client, png(design), **fields)
    assert refused.status_code == 422
    assert not main.boards


@pytest.mark.parametrize("width, height", [
    (0, 20), (40, -20), ("abc", 20), (40, "2O"), ("", 20), ("nan", 20), ("inf", 20),
])
def test_invalid_dimensions_are_refused(client, design, width, height):
    assert analyze(client, png(design), width_mm=width, height_mm=height).status_code == 422
    assert register(client, png(design), width_mm=width, height_mm=height).status_code == 422
    assert not main.boards


def test_proportions_must_match_within_3_percent(client, design):
    # 40 x 19.6 mm: 2.0 % off the image's 2.0 proportions.
    assert analyze(client, png(design), width_mm=40, height_mm=19.6).status_code == 200

    # 40 x 19.3 mm: 3.5 % off; 40 x 30 mm: far off. Never stretched to fit.
    for height in (19.3, 30):
        refused = register(client, png(design), width_mm=40, height_mm=height)
        assert refused.status_code == 422
        assert "does not match" in refused.json()["detail"]
    # Width and height swapped is a wrong size too.
    assert register(client, png(design), width_mm=20, height_mm=40).status_code == 422
    assert not main.boards


def test_too_little_detail_is_refused(client, design):
    # 19.2 px/mm at 40 x 20 mm: below the 20 px/mm minimum.
    coarse = cv2.resize(design, None, fx=0.6, fy=0.6, interpolation=cv2.INTER_AREA)
    refused = register(client, png(coarse), **SIZE)
    assert refused.status_code == 422 and "px/mm" in refused.json()["detail"]
    assert not main.boards

    # 20.8 px/mm: accepted, with the lower-detail warning.
    enough = cv2.resize(design, None, fx=0.65, fy=0.65, interpolation=cv2.INTER_AREA)
    report = analyze(client, png(enough), **SIZE).json()
    assert report["ready"] and any("less detail" in w for w in report["warnings"])

    # Enlarging an image adds no detail, but its pixels count as such:
    # the operator is warned in the preview, the check cannot tell.
    assert analyze(client, png(cv2.resize(coarse, None, fx=2, fy=2)), **SIZE).status_code == 200


def test_boundary_detection(client, design):
    # Connectors overhanging the board's edge on a dark background: the
    # board's own outline is found, not the connectors'.
    image = on_background(design, margin=120, colour=(30, 30, 30))
    cv2.rectangle(image, (60, 250), (220, 420), (200, 200, 205), -1)
    cv2.rectangle(image, (70, 520), (200, 620), (20, 20, 20), -1)
    found = analyze(client, png(image), **SIZE)
    assert found.status_code == 200, found.text
    assert found.json()["analysis"]["board_px"][0] == pytest.approx(1280, rel=0.02)

    # Cut off by the image's edge: never measured from part of a board.
    cut = analyze(client, png(on_background(design)[:, 30:-200]), **SIZE)
    assert cut.status_code == 422 and "edge" in cut.json()["detail"]

    # Background close to the solder mask: no clear board.
    near = tuple(min(255, v + 15) for v in mask_colour(design))
    unclear = analyze(client, png(on_background(design, colour=near)), **SIZE)
    assert unclear.status_code == 422 and "board" in unclear.json()["detail"]

    # Background the same colour as the solder mask: taken for an image
    # cropped to the board, which the typed size then refuses.
    same = analyze(client, png(on_background(design, colour=mask_colour(design))), **SIZE)
    assert same.status_code == 422 and "does not match" in same.json()["detail"]

    # A dark part along the edge blending into a dark background: the
    # outline found is short of the board, and the size check says so.
    blended = on_background(design, margin=80, colour=(25, 25, 25))
    cv2.rectangle(blended, (80, 80), (500, 140), (25, 25, 25), -1)
    short = analyze(client, png(blended), **SIZE)
    assert short.status_code == 422 and "does not match" in short.json()["detail"]


def identify(client, design, seed=4):
    sys.path.insert(0, str(Path(__file__).parent))
    from test_identification import identify_board

    fixture = FixtureWorld(design, PPM, main.CAMERA, offset_mm=1.2, skew_deg=0.3,
                           position_error_mm=0.05, seed=seed)
    return fixture, identify_board(client, fixture)


def inspect(client, fixture, board, identification_id):
    inspection = client.post("/inspections",
                             json={"identification_id": identification_id}).json()
    offset = inspection["board_offset_mm"]
    plan = plan_scan(board["width_mm"], board["height_mm"], main.CAMERA)
    for region, target in zip(plan.regions, camera_targets(plan, offset, 0.1)):
        frame, machine_x = fixture.capture(target)
        width_px = round(region.width_mm * main.CAMERA.native_px_per_mm)
        ok, data = cv2.imencode(".png", frame[:, :width_px])
        response = client.post(
            f"/inspections/{inspection['inspection_id']}/regions",
            data={"region_no": region.region_no, "scan_x_mm": round(machine_x - offset, 3)},
            files={"file": ("r.png", data.tobytes(), "image/png")},
        )
        assert response.status_code == 200, response.text

    assert client.post(f"/inspections/{inspection['inspection_id']}/run").status_code == 202
    return client.get(f"/inspections/{inspection['inspection_id']}").json()


def test_registered_design_is_ready_to_identify_and_inspect(client, design, no_aws):
    created = register(client, png(on_background(design, angle=1.5)), **SIZE,
                       description="  Main controller, rev A  ")
    assert created.status_code == 201, created.text
    board = created.json()
    board_id = board["board_id"]

    assert board["registered_from"] == "golden_image"
    assert (board["width_mm"], board["height_mm"]) == (40, 20)
    assert board["description"] == "Main controller, rev A"
    assert board["created_at"] and "size_status" not in board
    plan = plan_scan(40, 20, main.CAMERA)
    assert board["total_regions"] == plan.total_regions
    assert board["scan_plan"]["regions"][1]["x_mm"] == plan.regions[1].x_mm
    assert board["references_complete"] and board["identifiable"]
    assert board["golden"]["detected_px"][0] == pytest.approx(1280, abs=6)
    assert board["golden"]["px_per_mm"]["width"] == pytest.approx(PPM, abs=0.3)

    # One reference per region, stored and uploaded to S3 under its key.
    stored = main.boards[board_id]["references"]
    assert sorted(stored) == list(range(1, plan.total_regions + 1))
    golden_keys = [f"boards/{board_id}/golden/golden.png", f"boards/{board_id}/golden/golden_board.png"]
    assert no_aws == golden_keys + [
        f"boards/{board_id}/references/region_{n}.png" for n in sorted(stored)
    ]
    # The straightened golden board, normalised to 40 px/mm.
    golden = cv2.imread(str(main.STORAGE_ROOT / "boards" / board_id / "golden" / "golden_board.png"))
    assert golden.shape[:2] == (800, 1600)

    fixture, result = identify(client, design)
    assert result["result"]["result"] == "MATCH", result["result"]["reasons"]
    assert result["result"]["candidates"][0]["size_checked_by"] == "mm"
    assert client.get(f"/boards/{board_id}").json()["width_mm"] == 40  # never changed
    detail = inspect(client, fixture, board, result["identification_id"])
    assert detail["decision"] == "PASS", detail["review_reasons"]


def test_operator_choice_must_fit_the_measured_board(client, design, monkeypatch):
    # Nothing scores a MATCH: the operator decides.
    monkeypatch.setattr(main, "ID_SETTINGS", replace(main.ID_SETTINGS, match_score=0.999))
    wanted = register(client, png(design), **SIZE).json()["board_id"]
    other = register(client, png(generate_design(5, 40, 25)), name="Squarer",
                     width_mm=40, height_mm=25).json()["board_id"]

    _, result = identify(client, design)
    assert result["result"]["result"] != "MATCH"
    identification_id = result["identification_id"]

    # The machine measured a 40 x 20 mm board, not 40 x 25 mm.
    wrong = client.post(f"/identifications/{identification_id}/resolve", json={"board_id": other})
    assert wrong.status_code == 409 and "size" in wrong.json()["detail"]

    right = client.post(f"/identifications/{identification_id}/resolve", json={"board_id": wanted})
    assert right.status_code == 200, right.text
    assert client.post("/inspections",
                       json={"identification_id": identification_id}).status_code == 201


def test_same_design_twice_is_flagged(client, design):
    assert register(client, png(design), **SIZE).status_code == 201

    report = analyze(client, png(on_background(design, angle=2.0)), **SIZE).json()
    assert report["similar_designs"][0]["board_id"] == "PCB-0001"
    assert report["similar_designs"][0]["likely_same_design"]
    assert any("same design as PCB-0001" in w for w in report["warnings"])

    # A different design of the same size is not flagged as the same.
    other = analyze(client, png(generate_design(99, 40, 20)), **SIZE).json()
    assert not any(s["likely_same_design"] for s in other["similar_designs"])
    # A close revision may resemble it, but is still allowed to register.
    revision = register(client, png(similar_design(design, 2)), name="Rev B", **SIZE)
    assert revision.status_code == 201
