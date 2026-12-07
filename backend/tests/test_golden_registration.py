"""
Registering a design from one whole-board golden image of any pixel
size: the PCB ID is assigned by the backend; the size is measured from
the image when it can be (typed side, or scanner dpi) and otherwise by
the machine on the first board of the design (never guessed from
pixels); the per-region references are cut along the scan plan; and the
extracted features identify a new board of the same design.
"""

import os
import struct
import sys
import tempfile
import zlib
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
from inspection.scan_plan import camera_targets, plan_scan
from inspection.tests.overview_world import FixtureWorld
from sim.design_generator import generate_design, similar_design

PPM = 32.0  # generate_design's resolution


@pytest.fixture(scope="module")
def design():
    return generate_design(21, 40, 20)


@pytest.fixture(autouse=True)
def reset_state(monkeypatch):
    main.boards.clear()
    main.inspections.clear()
    main.identifications.clear()
    monkeypatch.setattr(main, "MOCK_DECISION", "PASS")
    yield


@pytest.fixture
def client():
    return TestClient(main.app)


def png(image, dpi=None) -> bytes:
    ok, data = cv2.imencode(".png", image)
    assert ok
    data = data.tobytes()
    if dpi is None:
        return data
    # Insert a pHYs chunk (pixels per metre) after IHDR.
    ppm = round(dpi / 0.0254)
    body = b"pHYs" + struct.pack(">IIB", ppm, ppm, 1)
    chunk = struct.pack(">I", 9) + body + struct.pack(">I", zlib.crc32(body))
    return data[:33] + chunk + data[33:]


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


def test_cropped_image_with_one_side_typed(client, design):
    report = analyze(client, png(design), width_mm=40).json()

    analysis = report["analysis"]
    assert analysis["located_by"] == "cropped"
    assert analysis["scale_source"] == "user_width"
    assert analysis["height_mm"] == pytest.approx(20, abs=0.05)
    assert report["ready"] and report["scan_plan"]["total_regions"] >= 4
    assert report["features"]["layout_keypoints"] >= 100
    assert report["board_preview"].startswith("data:image/jpeg;base64,")
    assert not main.boards  # analysis registers nothing


def test_board_on_background_measured_from_scanner_dpi(client, design):
    image = on_background(design, angle=3.0)
    report = analyze(client, png(image, dpi=PPM * 25.4)).json()

    analysis = report["analysis"]
    assert analysis["located_by"] == "detected"
    assert analysis["scale_source"] == "file_dpi"
    assert analysis["angle_deg"] == pytest.approx(-3.0, abs=0.3) or \
        analysis["angle_deg"] == pytest.approx(3.0, abs=0.3)
    assert analysis["width_mm"] == pytest.approx(40, abs=0.3)
    assert analysis["height_mm"] == pytest.approx(20, abs=0.3)


def test_without_a_size_the_machine_measures_it(client, design):
    # 72 dpi is a screen default, not a measurement: the size is not
    # guessed from pixels, but the image is still usable.
    report = analyze(client, png(on_background(design), dpi=72)).json()
    assert report["analysis"]["measured"] is False
    assert report["size_status"] == "awaiting_machine"
    assert report["ready"] and report["scan_plan"] is None
    assert report["features"]["distinctive"]
    assert report["features"]["aspect"] == pytest.approx(2.0, abs=0.02)
    # 1280 px of board at 20 px/mm: up to 64 mm wide can be inspected.
    assert report["max_inspectable_mm"][0] == pytest.approx(64, abs=0.5)

    # Less detail than boards are compared at (40 px/mm): said, not refused.
    softer = analyze(client, png(design), width_mm=40).json()
    assert any("less detail" in w for w in softer["warnings"]) and softer["ready"]

    created = register(client, png(design))
    assert created.status_code == 201, created.text
    board = created.json()
    assert board["size_status"] == "awaiting_machine"
    assert board["width_mm"] is None and board["scan_plan"] is None
    assert board["identifiable"] and not board["references_complete"]

    # Nothing to inspect against until the machine has measured it.
    board_id = board["board_id"]
    assert client.get(f"/boards/{board_id}/scan-plan").status_code == 409
    refused = client.post("/inspections", json={"board_id": board_id})
    assert refused.status_code == 409 and "measured by the machine" in refused.json()["detail"]
    assert client.get("/boards").status_code == 200


def test_bad_images_are_refused(client, design):
    mismatch = analyze(client, png(design), width_mm=40, height_mm=30)
    assert mismatch.status_code == 422 and "does not match" in mismatch.json()["detail"]

    small = cv2.resize(design, None, fx=0.25, fy=0.25, interpolation=cv2.INTER_AREA)
    low = analyze(client, png(small), width_mm=40)
    assert low.status_code == 422 and "px/mm" in low.json()["detail"]

    # The board runs off the image: never measured from a partial board.
    cut = on_background(design)[:, 30:-200]
    assert analyze(client, png(cut), width_mm=40).status_code == 422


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


def test_any_pixel_size_golden_is_sized_by_the_machine_then_inspected(client, design):
    # A photo at an arbitrary resolution (here 41.6 px/mm, unknown to
    # anyone), board on a background, slightly rotated, no size typed.
    photo = cv2.resize(design, None, fx=1.3, fy=1.3, interpolation=cv2.INTER_CUBIC)
    created = register(client, png(on_background(photo, angle=1.5)))
    assert created.status_code == 201, created.text
    board_id = created.json()["board_id"]
    assert board_id == "PCB-0001"
    assert created.json()["size_status"] == "awaiting_machine"

    # The first board of this design arrives unidentified: identified by
    # appearance, layout and proportions, and measured by the machine.
    fixture, result = identify(client, design)
    assert result["result"]["result"] == "MATCH", result["result"]["reasons"]
    assert result["board_id"] == board_id
    assert result["result"]["candidates"][0]["size_checked_by"] == "proportions"

    board = client.get(f"/boards/{board_id}").json()
    assert board["size_status"] == "known" and board["size_source"] == "machine"
    assert board["width_mm"] == pytest.approx(40, abs=0.3)
    assert board["height_mm"] == pytest.approx(20, abs=0.3)
    assert board["references_complete"]
    assert board["golden"]["sized_by_identification"] == result["identification_id"]
    assert not board["golden"]["analysis"]["warnings"]  # full detail
    assert result["matched_board"]["references_complete"]

    # ...and inspected against the references cut from the photo.
    detail = inspect(client, fixture, board, result["identification_id"])
    assert detail["status"] == "done"
    assert detail["decision"] == "PASS", detail["review_reasons"]

    # The next board of the design is checked by size in mm.
    _, again = identify(client, design, seed=9)
    assert again["result"]["result"] == "MATCH", again["result"]["reasons"]
    assert again["result"]["candidates"][0]["size_checked_by"] == "mm"


def test_operator_choice_sizes_a_design_after_uncertain(client, design, monkeypatch):
    # Nothing scores a MATCH: the operator decides.
    monkeypatch.setattr(main, "ID_SETTINGS", replace(main.ID_SETTINGS, match_score=0.999))
    wanted = register(client, png(design)).json()["board_id"]
    other = register(client, png(generate_design(5, 40, 30)), name="Square").json()["board_id"]

    _, result = identify(client, design)
    assert result["result"]["result"] != "MATCH"
    identification_id = result["identification_id"]

    # Proportions 4:3 against a 2:1 board: refused, nothing sized.
    wrong = client.post(f"/identifications/{identification_id}/resolve", json={"board_id": other})
    assert wrong.status_code == 409 and "proportions" in wrong.json()["detail"]
    assert client.get(f"/boards/{other}").json()["size_status"] == "awaiting_machine"

    right = client.post(f"/identifications/{identification_id}/resolve", json={"board_id": wanted})
    assert right.status_code == 200, right.text
    board = client.get(f"/boards/{wanted}").json()
    assert board["size_status"] == "known" and board["references_complete"]
    assert board["width_mm"] == pytest.approx(40, abs=0.3)
    assert client.post("/inspections",
                       json={"identification_id": identification_id}).status_code == 201


def test_golden_with_a_typed_size_identifies_and_inspects(client, design):
    created = register(client, png(on_background(design, angle=1.5)), width_mm=40)
    assert created.status_code == 201, created.text
    board = created.json()

    assert board["registered_from"] == "golden_image"
    assert board["size_source"] == "user_width"
    assert board["references_complete"]
    assert board["golden"]["features"]["distinctive"]
    stored = main.boards[board["board_id"]]["references"]
    assert sorted(stored) == list(range(1, board["total_regions"] + 1))

    fixture, result = identify(client, design)
    assert result["result"]["result"] == "MATCH", result["result"]["reasons"]
    detail = inspect(client, fixture, board, result["identification_id"])
    assert detail["decision"] == "PASS", detail["review_reasons"]


def test_too_little_detail_is_found_once_the_size_is_known(client, design):
    # 12.8 px/mm: enough to recognise the design, not to show defects.
    coarse = cv2.resize(design, None, fx=0.4, fy=0.4, interpolation=cv2.INTER_AREA)
    report = analyze(client, png(coarse)).json()
    assert report["ready"]
    assert report["max_inspectable_mm"][0] == pytest.approx(25.6, abs=0.1)

    assert report["full_detail_mm"][0] == pytest.approx(12.8, abs=0.1)

    board_id = register(client, png(coarse)).json()["board_id"]
    _, result = identify(client, design)
    assert result["result"]["result"] == "MATCH", result["result"]["reasons"]
    assert any("cannot be inspected" in reason for reason in result["result"]["reasons"])

    board = client.get(f"/boards/{board_id}").json()
    assert board["size_status"] == "awaiting_machine"
    assert "px/mm" in board["golden"]["sizing_error"]
    refused = client.post("/inspections", json={"identification_id": result["identification_id"]})
    assert refused.status_code == 409 and "sharper golden image" in refused.json()["detail"]


def test_same_design_twice_is_flagged(client, design):
    assert register(client, png(design), width_mm=40).status_code == 201

    report = analyze(client, png(on_background(design, angle=2.0)), width_mm=40).json()
    assert report["similar_designs"][0]["board_id"] == "PCB-0001"
    assert report["similar_designs"][0]["likely_same_design"]
    assert any("same design as PCB-0001" in w for w in report["warnings"])

    # A different design of the same size is not flagged as the same.
    other = analyze(client, png(generate_design(99, 40, 20)), width_mm=40).json()
    assert not any(s["likely_same_design"] for s in other["similar_designs"])
    # A close revision may resemble it, but is still allowed to register.
    revision = register(client, png(similar_design(design, 2)), name="Rev B", width_mm=40)
    assert revision.status_code == 201

    # Without a size the comparison is by proportions: still flagged.
    unsized = analyze(client, png(design)).json()
    assert unsized["similar_designs"][0]["board_id"] == "PCB-0001"
    assert unsized["similar_designs"][0]["likely_same_design"]
