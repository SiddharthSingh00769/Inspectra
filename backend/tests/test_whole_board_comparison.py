"""Whole-photo inspections compare one complete image against the golden board."""

import base64
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import numpy as np
import cv2
from fastapi.testclient import TestClient

from backend import main
from backend.services.persistence import plan_from_dict
from inspection.board_identifier import Candidate, Identification
from inspection.golden_reference import _locate_by_edges, analyse_golden


def _candidate(board_id):
    return Candidate(board_id, 0.9, 0.9, 0.9, 10, False, None, None, None)


def test_preview_preserves_masked_peaks_and_partial_edge_blocks():
    diff = np.zeros((5, 193), np.uint8)
    diff[0, :3] = [51, 99, 255]
    diff[-1, -1] = 212
    mask = np.full_like(diff, 255)
    mask[0, 2] = 0
    preview = main.comparison_preview(
        {"aligned": True, "difference_image": diff, "threshold_image": mask},
        [{"bbox_mm": [1, 0, 2, 0.2]}], 20,
    )
    assert preview["ai_boxes"] == [[20, 0, 40, 4]]
    assert preview["step"] == 2
    png = np.frombuffer(base64.b64decode(preview["heatmap_png"]), np.uint8)
    restored = cv2.imdecode(png, cv2.IMREAD_GRAYSCALE)
    assert restored.shape == (3, 97)
    assert restored[0, 0] == 99 and restored[-1, -1] == 212
    assert np.count_nonzero(restored) == 2
    assert diff[0, 2] == 255
    assert main.comparison_preview({"aligned": False}, [], 20) == {"aligned": False}


def test_dark_board_with_interrupted_outline_on_textured_background():
    gray = np.random.default_rng(2).normal(85, 30, (768, 1024)).clip(0, 255).astype(np.uint8)
    photo = cv2.cvtColor(gray, cv2.COLOR_GRAY2BGR)
    assert _locate_by_edges(photo) is None
    cv2.rectangle(photo, (270, 225), (750, 545), (15, 15, 15), -1)
    for x in range(320, 710, 40):
        cv2.rectangle(photo, (x, 235), (x + 20, 265), (95, 95, 95), 2)
    # Reflective components blend into the background at the right edge.
    cv2.rectangle(photo, (420, 355), (630, 455), (97, 97, 97), -1)
    cv2.rectangle(photo, (550, 285), (750, 400), (87, 87, 87), -1)
    result = analyse_golden(photo, main.CAMERA, width_mm=21, height_mm=14)
    assert result.located_by == "detected"
    assert np.allclose(result.corners_px, [[270, 225], [750, 225], [750, 545], [270, 545]], atol=5)
    assert _locate_by_edges(photo[:, 400:]) is None


def test_whole_board_plan_spans_board_and_survives_persistence():
    # Larger than the original camera field of view: no camera travel is needed.
    plan = main.whole_board_plan(150, 80)
    assert plan.total_regions == 1
    assert plan.region(1).width_mm == 150
    assert plan.region(1).x_mm == 0
    assert plan_from_dict(plan.to_dict()) == plan


def test_comparison_uses_whole_golden_image_once():
    incoming = np.zeros((30, 60, 3), dtype=np.uint8)
    golden = np.ones((30, 60, 3), dtype=np.uint8)
    board = {"golden": {"board_key": "whole-golden.png"}, "references": {}}
    image = {"region_no": 1, "planned_x_mm": 0, "scan_x_mm": 0,
             "s3_key": "whole-photo.png", "px_per_mm": 40}

    def load(key):
        return {"whole-photo.png": incoming, "whole-golden.png": golden}[key]

    with patch.object(main, "load_stored_image", side_effect=load), \
         patch.object(main, "load_reference_image", side_effect=AssertionError("region reference used")), \
         patch.object(main, "inspect_regions", return_value={}) as inspect:
        main.cv_inspect([image], board, whole_board=True)

    inputs = inspect.call_args.kwargs["regions"]
    assert len(inputs) == 1
    assert inputs[0]["image"] is incoming
    assert inputs[0]["reference"] is golden


def test_whole_board_cv_detects_a_visible_change():
    golden = np.random.default_rng(11).integers(0, 256, (300, 400, 3), dtype=np.uint8)
    photo = golden.copy()
    cv2.rectangle(photo, (150, 100), (185, 135), (0, 0, 0), -1)
    result = main.inspect_regions(
        [{"region_no": 1, "scan_x_mm": 0, "image": photo,
          "reference": golden, "image_px_per_mm": 40}],
        canonical_px_per_mm=40, stitch=False, settings=main.CV_SETTINGS,
    )
    assert not result["alignment_failures"]
    assert result["defects"]


def test_photo_request_creates_one_whole_board_capture():
    board = {"board_id": "PCB-test", "width_mm": 10, "height_mm": 5,
             "golden": {"board_key": "golden.png"},
             "references": {}, "plan": main.whole_board_plan(10, 5)}
    analysis = SimpleNamespace(
        board_image=np.zeros((200, 400, 3), dtype=np.uint8), board_px=(400, 200),
        warnings=[], to_dict=lambda: {}, measured=True, provisional_size=lambda: (10, 5),
    )
    image = np.zeros((200, 400, 3), dtype=np.uint8)
    # Identification now always runs: it confirms the selected type.
    confirmed = Identification("MATCH", "PCB-test", 0.9, [], [_candidate("PCB-test")])

    with patch.dict(main.boards, {"PCB-test": board}, clear=True), \
         patch.dict(main.inspections, {}, clear=True), \
         patch.dict(main.identifications, {}, clear=True), \
         patch.object(main, "current_designs", return_value={"PCB-test": board}), \
         patch.object(main, "analyse_upload", new_callable=AsyncMock, return_value=(analysis, b"image", ".png")), \
         patch.object(main, "whole_board_photo", return_value=(image, [])), \
         patch.object(main, "identify", return_value=confirmed), \
         patch.object(main, "design_profile"), patch.object(main, "image_boundary"), \
         patch.object(main, "store_file", return_value=True) as store, \
         patch.object(main, "save_region_file", return_value="whole-photo.png"), \
         patch.object(main, "create_record"), patch.object(main, "save_record"), \
         patch.object(main, "board_response", return_value={}), \
         patch.object(main, "identification_response", return_value={}), \
         patch.object(main, "board_preview", return_value="preview"), \
         patch.object(main, "link_photo_batch_item") as link_batch, \
         patch.object(main, "run_inspection") as run:
        response = TestClient(main.app).post(
            "/inspections/from-photo", data={"board_id": "PCB-test", "batch_id": "batch-1", "batch_item": "0"},
            files={"file": ("board.png", b"image", "image/png")},
        )
        assert response.status_code == 200
        inspection = main.inspections[response.json()["inspection_id"]]
        assert inspection["comparison_mode"] == "whole_board"
        assert inspection["total_regions"] == 1
        assert list(inspection["regions"]) == [1]
        assert inspection["regions"][1]["width_px"] == 400
        identification = next(iter(main.identifications.values()))
        assert identification["resolved_board_id"] == "PCB-test"
        assert "_identity_failure" not in inspection
        assert identification["photo_key"] is None
        assert identification["board_key"] is None
        store.assert_not_called()
        link_batch.assert_called_once_with(response.json()["inspection_id"], "batch-1", 0)
        run.assert_called_once()
