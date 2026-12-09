import os
import struct
import sys
import tempfile
import zlib
from pathlib import Path

# Use a throwaway storage folder so tests never touch storage/.
os.environ["INSPECTRA_STORAGE_DIR"] = tempfile.mkdtemp(prefix="inspectra-test-")

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest
from fastapi.testclient import TestClient

import main
from main import ai_inspect as run_onnx_inspection
from synthetic import stub_ai
import synthetic
from inspection.scan_plan import (
    CameraConfig,
    ScanPlanError,
    merge_overlapping_defects,
    plan_scan
)


def png(width=800, height=1280) -> bytes:
    """A PNG header with the given size (enough for size detection)."""

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    crc = zlib.crc32(b"IHDR" + ihdr) & 0xFFFFFFFF
    return (
        b"\x89PNG\r\n\x1a\n"
        + struct.pack(">I", 13) + b"IHDR" + ihdr + struct.pack(">I", crc)
        + b"\x00" * 16
    )


def jpeg(width=800, height=1280) -> bytes:
    """A JPEG header (APP0 + SOF0) with the given size."""

    app0 = b"\xff\xe0" + struct.pack(">H", 16) + b"JFIF\x00" + b"\x01\x01\x00" + b"\x00\x01\x00\x01\x00\x00"
    sof0 = b"\xff\xc0" + struct.pack(">HBHHB", 11, 8, height, width, 1) + b"\x01\x11\x00"
    return b"\xff\xd8" + app0 + sof0 + b"\x00" * 16


PNG = png()
JPEG = jpeg()

# config/machine.yaml: 800 x 1280 px at 0.0215 mm/px -> 17.2 x 27.52 mm,
# 20 % overlap kept despite 3 mm position error, so a 53 x 27 mm board
# needs 5 frames.
BOARD_REGIONS = 5


@pytest.fixture(autouse=True)
def reset_state(monkeypatch):
    main.boards.clear()
    main.inspections.clear()
    stub_ai(monkeypatch, main, "FAIL")
    yield


@pytest.fixture
def client():
    return TestClient(main.app)


def register_board(client, board_id="PCB-001", width_mm=53, height_mm=27):
    return client.post("/boards", json={
        "board_id": board_id,
        "board_name": "Test PCB",
        "width_mm": width_mm,
        "height_mm": height_mm
    })


def upload(client, inspection_id, region_no, name="r.png", data=PNG, scan_x_mm=None):
    form = {"region_no": region_no}
    if scan_x_mm is not None:
        form["scan_x_mm"] = scan_x_mm
    return client.post(
        f"/inspections/{inspection_id}/regions",
        data=form,
        files={"file": (name, data, "image/png")}
    )


def new_inspection(client, board_id="PCB-001"):
    return client.post(
        "/inspections", json={"board_id": board_id}
    ).json()["inspection_id"]


def upload_references(client, board_id="PCB-001", width_mm=53, height_mm=27):
    """Golden references cut from the clean synthetic board, as the builder does."""

    world = synthetic.make_board(width_mm, height_mm)
    for region in client.get(f"/boards/{board_id}/scan-plan").json()["regions"]:
        crop = synthetic.crop_mm(world, region["x_mm"], 0, region["width_mm"], height_mm)
        response = client.post(
            f"/boards/{board_id}/references",
            data={"region_no": region["region_no"]},
            files={"file": ("ref.png", synthetic.encode(crop), "image/png")}
        )
        assert response.status_code == 201, response.text


def upload_frames(client, inspection_id, world, board_id="PCB-001",
                  height_mm=27, overshoot_mm=0.0, replace=None):
    """
    Full camera frames (800 x 1280 px, taller than the board) taken with
    the camera overshooting each planned position by overshoot_mm.
    replace maps region_no -> image to upload instead.
    """

    regions = client.get(f"/boards/{board_id}/scan-plan").json()["regions"]
    single = len(regions) == 1
    for region in regions:
        x_mm = region["x_mm"] + overshoot_mm
        frame = (replace or {}).get(region["region_no"])
        if frame is None:
            frame = synthetic.camera_frame(
                world, x_mm, height_mm,
                region_width_mm=region["width_mm"] if single else None
            )
        response = upload(
            client, inspection_id, region["region_no"],
            data=synthetic.encode(frame), scan_x_mm=x_mm
        )
        assert response.status_code == 200, response.text


def ready_inspection(client, world=None, overshoot_mm=0.0, replace=None):
    register_board(client)
    upload_references(client)
    inspection_id = new_inspection(client)
    upload_frames(
        client, inspection_id,
        synthetic.make_board(53, 27) if world is None else world,
        overshoot_mm=overshoot_mm, replace=replace
    )
    return inspection_id


def run_and_get(client, inspection_id):
    assert client.post(f"/inspections/{inspection_id}/run").status_code == 202
    return client.get(f"/inspections/{inspection_id}").json()


# ------------------------------------------------------------
# Scan planner
# ------------------------------------------------------------

CAMERA = CameraConfig(resolution_px=(800, 1280), mm_per_px=0.0215)


def test_plan_covers_board_with_min_overlap():
    for width in (17.2, 20, 53, 100, 250.5):
        plan = plan_scan(width, 20, CAMERA)
        regions = plan.regions
        assert regions[0].x_mm == 0
        # The last frame ends at the board edge.
        assert regions[-1].x_mm + regions[-1].width_mm == pytest.approx(width, abs=1e-3)
        if plan.total_regions > 1:
            fov = CAMERA.fov_width_mm
            error = CAMERA.max_position_error_mm
            # Overlap stays above the minimum even when a neighbour is off
            # by the full position tolerance (needed for stitching)...
            assert 1 - (plan.step_mm + error) / fov >= CAMERA.min_overlap - 1e-4
            # ...and one frame fewer would not manage that.
            fewer = plan.total_regions - 1
            if fewer > 1:
                step = (width - fov) / (fewer - 1)
                assert 1 - (step + error) / fov < CAMERA.min_overlap


def test_plan_examples():
    assert plan_scan(10, 10, CAMERA).total_regions == 1
    assert plan_scan(53, 27, CAMERA).total_regions == 5
    assert plan_scan(100, 25, CAMERA).total_regions == 9


def test_plan_rejects_boards_the_camera_cannot_cover():
    with pytest.raises(ScanPlanError):
        plan_scan(53, 30, CAMERA)  # taller than the 27.52 mm FOV
    with pytest.raises(ScanPlanError):
        plan_scan(400, 20, CAMERA)  # needs more X travel than 300 mm


def test_merge_keeps_most_confident_duplicate():
    a = {"class": "open", "confidence": 0.9, "bbox_mm": [10, 5, 12, 7]}
    b = {"class": "open", "confidence": 0.6, "bbox_mm": [10.1, 5, 12.1, 7]}
    c = {"class": "short", "confidence": 0.7, "bbox_mm": [10, 5, 12, 7]}
    assert merge_overlapping_defects([b, a, c]) == [a, c]


# ------------------------------------------------------------
# Boards
# ------------------------------------------------------------

def test_create_board_returns_scan_plan(client):
    response = register_board(client)
    assert response.status_code == 201
    body = response.json()
    assert body["message"] == "Board registered successfully"
    assert body["total_regions"] == BOARD_REGIONS
    assert len(body["scan_plan"]["regions"]) == BOARD_REGIONS
    assert register_board(client).status_code == 409


def test_region_count_depends_on_board_size(client):
    assert register_board(client, "SMALL", 15, 20).json()["total_regions"] == 1
    assert register_board(client, "LONG", 100, 25).json()["total_regions"] == 9
    plan = client.get("/boards/LONG/scan-plan").json()
    assert [r["region_no"] for r in plan["regions"]] == list(range(1, 10))


def test_board_too_tall_is_rejected(client):
    response = register_board(client, height_mm=40)
    assert response.status_code == 422
    assert "field of view" in response.json()["detail"]


def test_scan_plan_preview(client):
    assert client.get(
        "/scan-plan", params={"width_mm": 53, "height_mm": 27}
    ).json()["total_regions"] == BOARD_REGIONS
    assert client.get(
        "/scan-plan", params={"width_mm": 53, "height_mm": 99}
    ).status_code == 422
    assert client.get("/camera").json()["fov_width_mm"] == pytest.approx(17.2)


def test_board_id_rejects_path_characters(client):
    assert register_board(client, "../evil").status_code == 422


def test_reference_upload(client, no_aws):
    register_board(client)
    response = client.post(
        "/boards/PCB-001/references",
        data={"region_no": 1},
        files={"file": ("ref.png", png(688, 1080), "image/png")}
    )
    assert response.status_code == 201
    body = response.json()
    assert body["scan_x_mm"] == body["planned_x_mm"] == 0
    assert body["px_per_mm"] == pytest.approx(40)
    board = client.get("/boards/PCB-001").json()
    assert board["reference_regions"] == ["references/PCB-001/region_1.png"]
    assert no_aws == []
    assert (main.STORAGE_ROOT / board["reference_regions"][0]).is_file()


def test_reference_upload_rejects_region_outside_plan(client):
    register_board(client, width_mm=15, height_mm=20)  # 1 region
    response = client.post(
        "/boards/PCB-001/references",
        data={"region_no": 2},
        files={"file": ("ref.png", PNG, "image/png")}
    )
    assert response.status_code == 400


# ------------------------------------------------------------
# Inspection uploads
# ------------------------------------------------------------

def test_upload_rejects_fake_image(client):
    register_board(client)
    response = upload(client, new_inspection(client), 1, data=b"not an image")
    assert response.status_code == 400


def test_upload_accepts_any_size_above_minimum(client):
    register_board(client)
    inspection_id = new_inspection(client)
    # Different sizes and formats are fine as long as they are fine enough.
    assert upload(client, inspection_id, 1, data=png(1600, 2560)).status_code == 200
    assert upload(client, inspection_id, 2, "r.jpg", jpeg(400, 600)).status_code == 200
    # Below 20 px/mm (344 x 540 px for this board) is rejected.
    response = upload(client, inspection_id, 3, data=png(300, 500))
    assert response.status_code == 422
    assert "344x540" in response.json()["detail"]


def test_upload_checks_camera_position(client):
    register_board(client)
    inspection_id = new_inspection(client)
    planned = client.get("/boards/PCB-001/scan-plan").json()["regions"][1]["x_mm"]

    ok = upload(client, inspection_id, 2, scan_x_mm=planned + 2.5)  # overshoot
    assert ok.status_code == 200
    assert ok.json()["scan_x_mm"] == pytest.approx(planned + 2.5)

    assert upload(client, inspection_id, 2, scan_x_mm=planned + 9).status_code == 400


def test_upload_rejects_frames_without_enough_overlap(client):
    register_board(client)
    inspection_id = new_inspection(client)
    planned = client.get("/boards/PCB-001/scan-plan").json()["regions"][1]["x_mm"]

    # Each is within the 3 mm tolerance, but together they leave only
    # 13 % overlap, too little to stitch.
    assert upload(client, inspection_id, 1, scan_x_mm=-3).status_code == 200
    response = upload(client, inspection_id, 2, scan_x_mm=planned + 3)
    assert response.status_code == 422
    assert "overlaps region 1" in response.json()["detail"]

    # A normal overshoot still leaves enough overlap.
    assert upload(client, inspection_id, 2, scan_x_mm=planned + 1.5).status_code == 200


def test_upload_response_matches_contract(client):
    register_board(client)
    inspection_id = new_inspection(client)
    body = upload(client, inspection_id, 1).json()
    assert body["scan_x_mm"] == 0
    assert body["width_px"] == 800 and body["height_px"] == 1280
    assert body["total_regions"] == BOARD_REGIONS
    assert body["s3_key"] == f"inspections/{inspection_id}/region_1.png"


def test_reupload_with_other_extension_removes_old_file(client):
    register_board(client)
    inspection_id = new_inspection(client)
    upload(client, inspection_id, 1, "a.png", PNG)
    upload(client, inspection_id, 1, "a.jpg", JPEG)
    folder = main.STORAGE_ROOT / "inspections" / inspection_id
    assert [path.name for path in folder.iterdir()] == ["region_1.jpg"]


# ------------------------------------------------------------
# Full flow
# ------------------------------------------------------------

def test_run_needs_every_planned_region(client):
    register_board(client)
    inspection_id = new_inspection(client)
    for region_no in range(1, BOARD_REGIONS):
        upload(client, inspection_id, region_no)
    response = client.post(f"/inspections/{inspection_id}/run")
    assert response.status_code == 400
    assert str(BOARD_REGIONS) in response.json()["detail"]


def test_run_needs_every_golden_reference(client):
    register_board(client)
    inspection_id = new_inspection(client)
    upload_frames(client, inspection_id, synthetic.make_board(53, 27))
    response = client.post(f"/inspections/{inspection_id}/run")
    assert response.status_code == 400
    assert "golden reference" in response.json()["detail"]
    assert client.get(f"/inspections/{inspection_id}").json()["status"] == "receiving"


def test_full_flow(client):
    inspection_id = ready_inspection(client)

    run = client.post(f"/inspections/{inspection_id}/run")
    assert run.status_code == 202
    assert run.json()["status"] == "inspecting"

    detail = client.get(f"/inspections/{inspection_id}").json()
    assert detail["status"] == "done", detail["error"]
    assert detail["decision"] == "FAIL"
    assert detail["review_reasons"] == []
    # The board matches its references: no CV differences.
    assert detail["cv_candidates"] == []

    # Annotated images follow the contract: storage keys plus URLs.
    assert detail["annotated_images"] == [
        f"inspections/{inspection_id}/annotated/region_{n}.png"
        for n in range(1, BOARD_REGIONS + 1)
    ]
    assert client.get(detail["annotated_image_urls"][0]).status_code == 200
    assert detail["scan_plan"]["total_regions"] == BOARD_REGIONS
    assert set(detail["timings"]) == {
        "upload_ms", "cv_inspection_ms", "ai_inspection_ms", "total_inspection_ms"
    }
    assert detail["created_at"].endswith("Z")
    assert "local_path" not in detail["regions"][0]

    # Mock defect bbox [120, 240, 180, 300] px in region 1 at 800 px over
    # 17.2 mm (46.512 px/mm), camera at x = 0.
    assert detail["defects"][0]["bbox_mm"] == pytest.approx(
        [2.58, 5.16, 3.87, 6.45], abs=0.01
    )

    image = client.get(detail["regions"][0]["image_url"])
    assert image.status_code == 200
    assert image.content.startswith(b"\x89PNG")

    assert client.post(f"/inspections/{inspection_id}/run").status_code == 409

    assert client.post(
        f"/inspections/{inspection_id}/sorted", json={"tray": "PASS"}
    ).status_code == 400
    assert client.post(
        f"/inspections/{inspection_id}/sorted", json={"tray": "FAIL"}
    ).status_code == 200
    assert client.post(
        f"/inspections/{inspection_id}/sorted", json={"tray": "FAIL"}
    ).status_code == 409

    stats = client.get("/stats").json()
    assert stats["fail_count"] == 1
    assert set(stats["defects_by_class"]) == set(main.DEFECT_CLASSES)
    assert stats["defects_by_class"]["open"] == 1
    assert stats["defects_by_region"] == {"1": 1, "2": 0, "3": 0, "4": 0, "5": 0}


def test_clean_board_passes_despite_overshoot(client, monkeypatch):
    stub_ai(monkeypatch, main, "PASS")
    detail = run_and_get(client, ready_inspection(client, overshoot_mm=2))
    assert detail["status"] == "done", detail["error"]
    assert detail["cv_candidates"] == []
    assert detail["decision"] == "PASS"


@pytest.mark.parametrize("overshoot_mm", [0, 1.5])
def test_cv_difference_sends_board_to_review(client, monkeypatch, overshoot_mm):
    # The AI finds nothing, but the board differs from its reference in
    # the strip shared by regions 3 and 4: never PASS silently.
    stub_ai(monkeypatch, main, "PASS")
    world = synthetic.add_defect(synthetic.make_board(53, 27), 30, 12, size_mm=1)

    detail = run_and_get(client, ready_inspection(client, world, overshoot_mm))
    assert detail["status"] == "done", detail["error"]
    assert detail["decision"] == "REVIEW"
    assert "not classified by the AI" in detail["review_reasons"][0]

    # Seen by two overlapping frames, reported once, at its board
    # position whatever the overshoot.
    [candidate] = detail["cv_candidates"]
    assert candidate["class"] == "visual_difference"
    assert candidate["source"] == "CV"
    assert candidate["bbox_mm"] == pytest.approx([29.5, 11.5, 30.5, 12.5], abs=0.1)


def test_unalignable_region_sends_board_to_review(client, monkeypatch):
    stub_ai(monkeypatch, main, "PASS")
    blank = synthetic.camera_frame(synthetic.make_board(53, 27), 0, 27) * 0 + 90

    detail = run_and_get(client, ready_inspection(client, replace={3: blank}))
    assert detail["status"] == "done", detail["error"]
    assert detail["decision"] == "REVIEW"
    assert detail["review_reasons"][0].startswith("Region 3 could not be aligned")
    assert len(detail["annotated_images"]) == BOARD_REGIONS


def test_single_region_board_flow(client):
    register_board(client, width_mm=15, height_mm=20)
    upload_references(client, width_mm=15, height_mm=20)
    inspection_id = new_inspection(client)
    upload_frames(client, inspection_id, synthetic.make_board(15, 20), height_mm=20)
    detail = run_and_get(client, inspection_id)
    assert detail["status"] == "done", detail["error"]
    assert detail["cv_candidates"] == []


def test_decision_rules(monkeypatch):
    fail = {"confidence": 0.9, "bbox_mm": [0, 0, 1, 1]}
    weak = {"confidence": 0.3, "bbox_mm": [0, 0, 1, 1]}
    cv_here = {"region_no": 1, "bbox_mm": [0.5, 0.5, 2, 2]}
    cv_elsewhere = {"region_no": 2, "bbox_mm": [10, 10, 11, 11]}
    failure = {"region_no": 1, "reason": "Region 1 could not be aligned"}

    assert main.decide([], [], []) == ("PASS", [])
    assert main.decide([fail], [cv_elsewhere], [failure])[0] == "FAIL"
    assert main.decide([weak], [], [])[0] == "REVIEW"
    assert main.decide([], [cv_elsewhere], [])[0] == "REVIEW"
    assert main.decide([], [], [failure]) == ("REVIEW", [failure["reason"]])
    # A CV difference the AI already explains does not add a reason.
    assert main.decide([weak], [cv_here], [])[1] == [
        "1 AI defect(s) below 0.5 confidence"
    ]


def test_decision_thresholds_from_config(monkeypatch):
    noise = {"class": "spur", "confidence": 0.1, "bbox_mm": [0, 0, 1, 1]}
    short = {"class": "short", "confidence": 0.42, "bbox_mm": [0, 0, 1, 1]}

    # Below min_confidence: ignored, so the board passes.
    monkeypatch.setattr(main, "MIN_CONFIDENCE", 0.2)
    assert main.decide([noise], [], []) == ("PASS", [])

    # 0.42 is under the general 0.5 but over the class's own 0.4.
    assert main.decide([short], [], [])[0] == "REVIEW"
    monkeypatch.setattr(main, "CLASS_FAIL_CONFIDENCE", {"short": 0.4})
    assert main.decide([short], [], [])[0] == "FAIL"


def test_bundled_onnx_detects_defects_in_region_coordinates(monkeypatch):
    image_path = (
        main.PROJECT_ROOT / "datasets" / "PCB_Type_1"
        / "defective" / "multiple_defects_02.png"
    )
    image = main.cv2.imread(str(image_path))
    monkeypatch.setattr(main, "load_stored_image", lambda key: image)
    result = run_onnx_inspection([{"s3_key": "sample.png", "region_no": 2}])

    assert result["model_version"] == "best.onnx"
    assert result["defects"]
    height, width = image.shape[:2]
    for raw_defect in result["defects"]:
        defect = main.Defect.model_validate(raw_defect)
        x1, y1, x2, y2 = defect.bbox
        assert 0 <= x1 < x2 <= width
        assert 0 <= y1 < y2 <= height
        assert defect.region_no == 2


def test_failed_run_can_be_retried(client, monkeypatch):
    inspection_id = ready_inspection(client)

    def broken(region_images):
        raise RuntimeError("model crashed")

    monkeypatch.setattr(main, "ai_inspect", broken)
    client.post(f"/inspections/{inspection_id}/run")
    detail = client.get(f"/inspections/{inspection_id}").json()
    assert detail["status"] == "error"
    assert detail["error"] == "model crashed"

    monkeypatch.setattr(main, "ai_inspect", run_onnx_inspection)
    assert client.post(f"/inspections/{inspection_id}/run").status_code == 202
    detail = client.get(f"/inspections/{inspection_id}").json()
    assert detail["status"] == "done", detail["error"]
    assert detail["model_version"] == "best.onnx"


def test_history_date_filters(client):
    register_board(client)
    created = client.post("/inspections", json={"board_id": "PCB-001"}).json()
    day = created["created_at"][:10]

    assert client.get("/inspections", params={"to": day}).json()["total"] == 1
    assert client.get(
        "/inspections", params={"from": created["created_at"]}
    ).json()["total"] == 1
    assert client.get(
        "/inspections", params={"from": "2999-01-01"}
    ).json()["total"] == 0
    assert client.get(
        "/inspections", params={"from": "garbage"}
    ).status_code == 400
