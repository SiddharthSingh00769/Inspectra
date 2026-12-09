"""
Identification is a separate stage from inspection: a board with local
defects (a missing component, a damaged track, a scratch, a displaced
component, a burn) is still identified as its registered design and goes
on to inspection, which finds the defects; a different design is never
matched; and too little geometric evidence stays UNCERTAIN.

One design is registered from its golden image; each case is a photo
(POST /inspections/from-photo), and one goes through the machine's
overview sweep instead.
"""

import os
import sys
import tempfile
from pathlib import Path

os.environ.setdefault("INSPECTRA_STORAGE_DIR", tempfile.mkdtemp(prefix="inspectra-test-"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import cv2
import numpy as np
import pytest
from fastapi.testclient import TestClient

import main
from synthetic import stub_ai
import inspection.board_identifier as board_identifier
from inspection.tests.overview_world import FixtureWorld
from sim.design_generator import BODY, MASK, SILVER, TRACE, generate_design
from test_golden_registration import on_background, png

PPM = 32  # generate_design's resolution


@pytest.fixture(scope="module")
def design():
    return generate_design(21, 40, 20)


@pytest.fixture(autouse=True)
def reset_state(monkeypatch):
    main.boards.clear()
    main.inspections.clear()
    main.identifications.clear()
    # The AI stub stays out of the way: OpenCV decides PASS / REVIEW.
    stub_ai(monkeypatch, main, "PASS")
    yield


@pytest.fixture
def client(design):
    client = TestClient(main.app)
    registered = client.post(
        "/boards/golden", data={"board_name": "Controller", "width_mm": 40, "height_mm": 20},
        files={"file": ("golden.png", png(design), "image/png")},
    )
    assert registered.status_code == 201, registered.text
    return client


# ------------------------------------------------------------ defects

def blobs(image, colour, tolerance=12):
    """Bounding boxes (x, y, w, h) of regions of one colour, largest first."""
    mask = (np.abs(image.astype(int) - colour).max(axis=2) <= tolerance).astype(np.uint8)
    count, _, stats, _ = cv2.connectedComponentsWithStats(mask)
    boxes = sorted((stats[i] for i in range(1, count)), key=lambda s: -s[cv2.CC_STAT_AREA])
    return [tuple(int(v) for v in box[:4]) for box in boxes]


def missing_components(image, count=1):
    out = image.copy()
    pad = int(1.2 * PPM)  # the body and its pads
    for x, y, w, h in blobs(image, BODY)[:count]:
        out[max(0, y - pad):y + h + pad, max(0, x - pad):x + w + pad] = MASK
    return out


def damaged_track(image):
    out = image.copy()
    x, y, w, h = blobs(image, TRACE)[0]
    cx, cy, gap = x + w // 2, y + h // 2, int(1.5 * PPM)
    window = out[max(0, cy - gap):cy + gap, max(0, cx - gap):cx + gap]
    window[np.abs(window.astype(int) - TRACE).max(axis=2) <= 12] = MASK
    return out


def scratch(image):
    out = image.copy()
    h, w = image.shape[:2]
    cv2.line(out, (int(w * 0.2), int(h * 0.3)), (int(w * 0.6), int(h * 0.6)), SILVER, 5)
    return out


def displaced_component(image):
    out = image.copy()
    x, y, w, h = blobs(image, BODY)[1]
    pad, shift = int(0.8 * PPM), int(1.5 * PPM)
    patch = image[y - pad:y + h + pad, x - pad:x + w + pad].copy()
    out[y - pad:y + h + pad, x - pad:x + w + pad] = MASK
    out[y - pad:y + h + pad, x - pad + shift:x + w + pad + shift] = patch
    return out


def burn(image, size_mm):
    out = image.copy()
    h, w = image.shape[:2]
    s = int(size_mm * PPM)
    cv2.ellipse(out, (w // 2, h // 2), (s // 2, s // 3), 20, 0, 360, (20, 25, 30), -1)
    return out


def photo(image, scale=1.25, angle=2.0, margin=80):
    """A photo of the board: another resolution, turned, on a background."""
    resized = cv2.resize(image, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)
    return png(on_background(resized, margin=margin, angle=angle))


def inspect_photo(client, image_bytes):
    response = client.post("/inspections/from-photo",
                           files={"file": ("board.png", image_bytes, "image/png")})
    assert response.status_code == 200, response.text
    return response.json()


def decision_of(client, body):
    return client.get(f"/inspections/{body['inspection_id']}").json()["decision"]


# ------------------------------------------------------------ cases

CASES = {
    "clean": lambda d: photo(d),
    "missing component": lambda d: photo(missing_components(d)),
    "damaged track": lambda d: photo(damaged_track(d)),
    "scratch": lambda d: photo(scratch(d)),
    "displaced component": lambda d: photo(displaced_component(d)),
    "rotated and shifted": lambda d: photo(d, scale=1.1, angle=6.0, margin=140),
    # Larger damage than one defect: still the same design.
    "four components missing": lambda d: photo(missing_components(d, 4)),
    "burn 18 mm": lambda d: photo(burn(d, 18)),
}


@pytest.mark.parametrize("case", CASES)
def test_same_design_is_identified_whatever_its_defects(client, design, case):
    body = inspect_photo(client, CASES[case](design))

    result = body["result"]
    assert result["result"] == "MATCH", result["reasons"]
    assert body["board_id"] == "PCB-0001" and body["inspection_id"]
    best = result["candidates"][0]
    assert best["layout_features"] >= board_identifier.MIN_MATCH_FEATURES
    assert result["confidence"] >= main.ID_SETTINGS.match_score

    # Identification only chose the design: inspection decides.
    expected = "PASS" if case in ("clean", "rotated and shifted") else "REVIEW"
    assert decision_of(client, body) == expected


def test_defects_cost_identification_little(client, design):
    # A local defect lowers the appearance score only where it is: the
    # score stays near a clean board's, far above the match threshold.
    clean = inspect_photo(client, photo(design))["result"]["candidates"][0]["score"]
    burnt = inspect_photo(client, photo(burn(design, 18)))["result"]["candidates"][0]["score"]
    assert clean - burnt < 0.15
    assert burnt >= main.ID_SETTINGS.match_score + 0.1


@pytest.mark.parametrize("seed", [99, 22, 55])
def test_a_different_design_is_never_matched(client, seed):
    body = inspect_photo(client, photo(generate_design(seed, 40, 20)))
    assert body["result"]["result"] == "UNKNOWN", body["result"]["reasons"]
    assert body["inspection_id"] is None and not main.inspections


def test_defective_board_identified_by_the_machine_sweep(client, design):
    sys.path.insert(0, str(Path(__file__).parent))
    from test_identification import identify_board

    fixture = FixtureWorld(missing_components(scratch(design), 3), PPM, main.CAMERA,
                           offset_mm=1.0, seed=2)
    result = identify_board(client, fixture)
    assert result["result"]["result"] == "MATCH", result["result"]["reasons"]
    assert result["board_id"] == "PCB-0001"
    opened = client.post("/inspections", json={"identification_id": result["identification_id"]})
    assert opened.status_code == 201


def test_featureless_board_is_not_matched():
    # A bare board: nothing to verify its placement with.
    client = TestClient(main.app)
    bare = np.full((640, 1280, 3), MASK, np.uint8)
    registered = client.post(
        "/boards/golden", data={"board_name": "Bare", "width_mm": 40, "height_mm": 20},
        files={"file": ("golden.png", png(on_background(bare)), "image/png")},
    )
    assert registered.status_code == 201, registered.text
    body = inspect_photo(client, photo(bare))
    assert body["result"]["result"] != "MATCH"
    assert body["inspection_id"] is None


def test_too_little_geometric_evidence_is_uncertain(client, design, monkeypatch):
    # However alike the board looks, a MATCH needs enough features in a
    # consistent placement: here more than any photo can give.
    monkeypatch.setattr(board_identifier, "MIN_MATCH_FEATURES", 100_000)
    body = inspect_photo(client, photo(design))
    assert body["result"]["result"] == "UNCERTAIN"
    assert any("geometric evidence" in reason for reason in body["result"]["reasons"])
    assert body["inspection_id"] is None
