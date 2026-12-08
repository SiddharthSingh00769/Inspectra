"""
Inspecting a board from one photo (POST /inspections/from-photo): the
board is identified among the registered designs, the photo is cut into
the design's camera regions and inspected against its golden references.
"""

import os
import sys
import tempfile
from pathlib import Path

os.environ.setdefault("INSPECTRA_STORAGE_DIR", tempfile.mkdtemp(prefix="inspectra-test-"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import cv2
import pytest
from fastapi.testclient import TestClient

import main
from sim.design_generator import generate_design
from test_golden_registration import on_background, png, register


@pytest.fixture(scope="module")
def design():
    return generate_design(21, 40, 20)


@pytest.fixture(autouse=True)
def reset_state(monkeypatch):
    main.boards.clear()
    main.inspections.clear()
    main.identifications.clear()
    main.photo_analyses.clear()
    main.photo_cuts.clear()
    monkeypatch.setattr(main, "MOCK_DECISION", "PASS")
    yield


@pytest.fixture
def client():
    return TestClient(main.app)


def photo_of(image, scale=1.3, angle=2.0):
    """A photo of the board at another resolution, slightly turned."""
    resized = cv2.resize(image, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)
    return png(on_background(resized, margin=80, angle=angle))


def inspect(client, photo, **fields):
    return client.post(
        "/inspections/from-photo",
        data={key: str(value) for key, value in fields.items()},
        files={"file": ("board.png", photo, "image/png")},
    )


def test_photo_is_identified_and_inspected(client, design):
    board_id = register(client, png(design), width_mm=40, height_mm=20).json()["board_id"]

    response = inspect(client, photo_of(design))
    assert response.status_code == 200, response.text
    body = response.json()

    assert body["source"] == "photo"
    assert body["result"]["result"] == "MATCH", body["result"]["reasons"]
    assert body["board_id"] == board_id and body["inspection_id"]
    assert body["photo_url"] and body["board_preview"].startswith("data:image/jpeg")

    detail = client.get(f"/inspections/{body['inspection_id']}").json()
    assert detail["status"] == "done"
    assert detail["identification_id"] == body["identification_id"]
    assert detail["decision"] == "PASS", detail["review_reasons"]

    # The camera node logs the regions as cut from a photo, not captured.
    from backend.aws.dynamodb_client import get_node_events

    captured = [
        event for event in get_node_events(body["inspection_id"], "camera")
        if event["operation"] == "image_captured"
    ]
    assert len(captured) == detail["total_regions"]
    assert {event["details"]["image_source"] for event in captured} == {"photo"}


def test_defect_in_the_photo_is_found(client, design):
    register(client, png(design), width_mm=40, height_mm=20)

    damaged = design.copy()
    # A blob of copper where there was none (a short / spurious copper).
    cv2.circle(damaged, (640, 330), 14, (60, 170, 210), -1)
    body = inspect(client, photo_of(damaged)).json()
    assert body["result"]["result"] == "MATCH", body["result"]["reasons"]

    detail = client.get(f"/inspections/{body['inspection_id']}").json()
    assert detail["decision"] != "PASS"
    assert detail["cv_candidates"]


def test_unknown_design_starts_no_inspection(client, design):
    register(client, png(design), width_mm=40, height_mm=20)

    body = inspect(client, photo_of(generate_design(99, 40, 20))).json()
    assert body["result"]["result"] in ("UNKNOWN", "UNCERTAIN")
    assert body["inspection_id"] is None
    assert not main.inspections


def test_a_typed_size_is_checked_against_the_registration(client, design):
    board_id = register(client, png(design), width_mm=40, height_mm=20).json()["board_id"]

    sized = inspect(client, photo_of(design), width_mm=40, height_mm=20)
    assert sized.status_code == 200, sized.text
    assert sized.json()["result"]["candidates"][0]["size_checked_by"] == "mm"
    assert sized.json()["board_id"] == board_id

    # Same look, wrong size: not that design, nothing inspected; the
    # registered size is never changed by a photo.
    wrong = inspect(client, photo_of(design), width_mm=50, height_mm=25).json()
    assert wrong["result"]["result"] == "UNCERTAIN" and wrong["inspection_id"] is None
    board = client.get(f"/boards/{board_id}").json()
    assert (board["width_mm"], board["height_mm"]) == (40, 20)


def test_operator_choice_must_fit_the_photo(client, design):
    squarer = register(client, png(generate_design(5, 30, 25)), name="Squarer",
                      width_mm=30, height_mm=25).json()["board_id"]

    refused = inspect(client, photo_of(design), board_id=squarer)
    assert refused.status_code == 409 and "proportions" in refused.json()["detail"]
    assert not main.inspections


def test_photo_follows_the_machine_flow(client, design):
    """inspect=false: identified only; the inspection is then created from
    the identification, its regions are taken one by one as the camera
    reaches them, and it is run, as the machine does."""
    board_id = register(client, png(design), width_mm=40, height_mm=20).json()["board_id"]

    body = inspect(client, photo_of(design), inspect="false").json()
    assert body["result"]["result"] == "MATCH", body["result"]["reasons"]
    assert body["board_id"] == board_id and body["inspection_id"] is None
    assert not main.inspections, "identifying starts no inspection"

    created = client.post("/inspections", json={"identification_id": body["identification_id"]})
    assert created.status_code == 201, created.text
    inspection_id = created.json()["inspection_id"]
    plan = client.get(f"/inspections/{inspection_id}").json()["scan_plan"]

    # Not all regions yet: the run is refused.
    first = client.post(f"/inspections/{inspection_id}/photo-regions/1")
    assert first.status_code == 200, first.text
    assert first.json()["regions_received"] == 1
    assert first.json()["image_url"].startswith("/files/inspections/")
    if plan["total_regions"] > 1:
        assert client.post(f"/inspections/{inspection_id}/run").status_code == 400

    for region in plan["regions"][1:]:
        taken = client.post(f"/inspections/{inspection_id}/photo-regions/{region['region_no']}")
        assert taken.status_code == 200, taken.text

    missing = client.post(f"/inspections/{inspection_id}/photo-regions/{plan['total_regions'] + 1}")
    assert missing.status_code == 404

    assert client.post(f"/inspections/{inspection_id}/run").status_code == 202
    detail = client.get(f"/inspections/{inspection_id}").json()
    assert detail["status"] == "done" and detail["decision"] == "PASS", detail["review_reasons"]
    assert detail["identification_id"] == body["identification_id"]

    # The photo is released once the inspection runs.
    assert not main.photo_analyses and not main.photo_cuts
    late = client.post(f"/inspections/{inspection_id}/photo-regions/1")
    assert late.status_code == 409


def test_photo_regions_need_a_photo_identification(client, design):
    board_id = register(client, png(design), width_mm=40, height_mm=20).json()["board_id"]
    created = client.post("/inspections", json={"board_id": board_id}).json()

    refused = client.post(f"/inspections/{created['inspection_id']}/photo-regions/1")
    assert refused.status_code == 409
    assert client.post("/inspections/INS-NOPE/photo-regions/1").status_code == 404
