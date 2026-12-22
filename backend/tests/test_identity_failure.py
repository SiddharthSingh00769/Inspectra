"""Stage 1 FAIL: a photo whose PCB type cannot be identified, or is not the
selected type, ends as a FAIL inspection instead of stopping."""

from contextlib import ExitStack
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import cv2
import numpy as np
from fastapi import HTTPException
from fastapi.testclient import TestClient

from backend import main
from inspection.board_identifier import Candidate, Identification
from inspection.golden_reference import GoldenImageError

BOARDS = {
    board_id: {"board_id": board_id, "board_name": board_id, "width_mm": 10, "height_mm": 5,
               "golden": {"board_key": f"{board_id}.png"}, "references": {},
               "plan": main.whole_board_plan(10, 5)}
    for board_id in ("PCB-A", "PCB-B")
}


def analysis():
    return SimpleNamespace(
        board_image=np.full((200, 400, 3), 90, dtype=np.uint8), board_px=(400, 200),
        warnings=[], to_dict=lambda: {}, measured=True, provisional_size=lambda: (10, 5),
    )


def identification(result, board_id=None):
    candidates = [Candidate(board_id or "PCB-A", 0.9, 0.9, 0.9, 10, False, None, None, None)]
    return Identification(result, board_id, 0.9, [f"{result} reason"], candidates)


def post_photo(identified, data=None, upload=None, content=b"image"):
    """POST /inspections/from-photo with the image work mocked; returns
    (response, mocks). run_inspection is mocked: the request is checked
    up to the start of the inspection."""
    with ExitStack() as stack:
        enter = stack.enter_context
        enter(patch.dict(main.boards, BOARDS, clear=True))
        enter(patch.dict(main.inspections, {}, clear=True))
        enter(patch.dict(main.identifications, {}, clear=True))
        mocks = SimpleNamespace(
            upload=enter(patch.object(main, "analyse_upload", new_callable=AsyncMock,
                                      **(upload or {"return_value": (analysis(), b"image", ".png")}))),
            identify=enter(patch.object(main, "identify", return_value=identified)),
            photo=enter(patch.object(main, "whole_board_photo",
                                     return_value=(np.zeros((200, 400, 3), np.uint8), []))),
            run=enter(patch.object(main, "run_inspection")),
        )
        enter(patch.object(main, "current_designs", return_value=dict(BOARDS)))
        enter(patch.object(main, "design_profile"))
        enter(patch.object(main, "image_boundary"))
        enter(patch.object(main, "save_region_file", return_value="inspections/x/regions/region_1.png"))
        enter(patch.object(main, "create_record"))
        enter(patch.object(main, "save_record"))
        enter(patch.object(main, "board_response", return_value={}))
        enter(patch.object(main, "board_preview", return_value="preview"))
        response = TestClient(main.app).post(
            "/inspections/from-photo", data=data or {},
            files={"file": ("board.png", content, "image/png")},
        )
        body = response.json()
        mocks.inspection = main.inspections.get(body.get("inspection_id")) if response.status_code == 200 else None
        mocks.identification = next(iter(main.identifications.values()), None)
        return response, mocks


def assert_stage1_fail(response, mocks, board_id, reason_part):
    assert response.status_code == 200
    body = response.json()
    inspection = mocks.inspection
    assert body["inspection_id"] and inspection is not None
    assert inspection["board_id"] == board_id
    assert reason_part in inspection["_identity_failure"]
    assert body["failure_stage"] == "identification"
    assert body["failure_reason"] == inspection["_identity_failure"]
    assert inspection["comparison_mode"] == "whole_board" and list(inspection["regions"]) == [1]
    # Linked both ways, as for an identified board.
    assert inspection["identification_id"] == mocks.identification["identification_id"]
    assert mocks.identification["inspection_id"] == body["inspection_id"]
    assert mocks.identification["resolved_board_id"] is None
    mocks.photo.assert_not_called()  # no mapping onto a golden image
    mocks.run.assert_called_once()


def test_unidentified_photo_becomes_a_fail_inspection():
    response, mocks = post_photo(identification("UNCERTAIN"))
    assert_stage1_fail(response, mocks, main.UNIDENTIFIED_BOARD_ID, "with enough confidence")
    assert response.json()["board_id"] is None


def test_existing_identification_reasons_are_available_only_for_fail():
    reason = "PCB could not be identified (identification is UNKNOWN)"
    record = {"decision": "FAIL", "failure_reasons": [reason]}
    assert main.failure_details(record) == {"failure_stage": "identification", "failure_reason": reason}
    assert main.failure_details({**record, "decision": "REVIEW"}) == {}


def test_selected_type_identified_as_another_design_fails():
    response, mocks = post_photo(identification("MATCH", "PCB-B"), data={"board_id": "PCB-A"})
    assert_stage1_fail(response, mocks, "PCB-A", "matches PCB-B instead of the selected type PCB-A")
    assert response.json()["board_id"] == "PCB-A"


def test_selected_type_not_confirmed_fails():
    response, mocks = post_photo(identification("UNKNOWN"), data={"board_id": "PCB-A"})
    assert_stage1_fail(response, mocks, "PCB-A", "could not be matched to the selected type PCB-A")


def test_selected_type_confirmed_runs_the_normal_comparison():
    response, mocks = post_photo(identification("MATCH", "PCB-A"), data={"board_id": "PCB-A"})
    assert response.status_code == 200
    assert mocks.inspection["board_id"] == "PCB-A"
    assert "_identity_failure" not in mocks.inspection
    assert mocks.identification["resolved_board_id"] == "PCB-A"
    mocks.photo.assert_called_once()
    mocks.run.assert_called_once()
    # The size came from the selection, so only proportions are compared.
    assert mocks.identify.call_args.kwargs["boundary_size_known"] is False


def test_size_mismatch_with_selected_type_fails():
    mismatch = HTTPException(status_code=422, detail="proportions")
    mismatch.__cause__ = GoldenImageError("size_mismatch", "proportions")
    response, mocks = post_photo(
        identification("MATCH", "PCB-A"), data={"board_id": "PCB-A"},
        upload={"side_effect": [mismatch, (analysis(), b"image", ".png")]},
    )
    assert_stage1_fail(response, mocks, "PCB-A", "proportions differ")
    # The board is found again without a size, for its image.
    assert mocks.upload.call_args_list[1].args[1:] == (None, None)


def test_size_mismatch_with_a_typed_size_is_still_rejected():
    # The typed size, not the selected type, disagrees with the photo.
    mismatch = HTTPException(status_code=422, detail="proportions")
    mismatch.__cause__ = GoldenImageError("size_mismatch", "proportions")
    response, mocks = post_photo(
        identification("MATCH", "PCB-A"),
        data={"board_id": "PCB-A", "width_mm": "30", "height_mm": "5"},
        upload={"side_effect": mismatch},
    )
    assert response.status_code == 422
    mocks.run.assert_not_called()


def test_stage1_fail_skips_comparison_and_ai_and_ends_as_fail(tmp_path):
    image = np.full((50, 100, 3), 90, dtype=np.uint8)
    region_key = "inspections/INS-stage1/regions/region_1.png"
    (tmp_path / region_key).parent.mkdir(parents=True)
    cv2.imwrite(str(tmp_path / region_key), image)
    reason = "PCB could not be identified (identification is UNCERTAIN)"
    record = {
        "inspection_id": "INS-stage1", "board_id": main.UNIDENTIFIED_BOARD_ID,
        "comparison_mode": "whole_board", "status": "receiving",
        "plan": main.whole_board_plan(10, 5), "total_regions": 1, "regions_received": 1,
        "regions": {1: {"region_no": 1, "s3_key": region_key, "upload_ms": 3,
                        "comparison_ppm": 10, "px_per_mm": 10}},
        "_selected_design": {"board_id": main.UNIDENTIFIED_BOARD_ID, "width_mm": 10, "height_mm": 5},
        "_identity_failure": reason, "_live_token": "token", "error": None,
    }
    phases = []
    with patch.dict(main.inspections, {"INS-stage1": record}, clear=True), \
         patch.dict(main.boards, {}, clear=True), \
         patch.dict(main._live_photo, {}, clear=True), \
         patch.object(main, "STORAGE_ROOT", tmp_path), \
         patch.object(main, "notify_live_photo",
                      side_effect=lambda: phases.append(main.get_live_photo()["phase"])), \
         patch.object(main, "cv_inspect", side_effect=AssertionError("compared")), \
         patch.object(main, "ai_inspect", side_effect=AssertionError("AI ran")), \
         patch.object(main, "save_record", return_value=True), \
         patch.object(main, "upload_file"), \
         patch.object(main, "cleanup_uploaded_inspection_input"), \
         patch.object(main.notifications, "publish"), \
         patch.object(main.iot_mqtt.link, "publish_result") as publish:
        main.begin_live_photo("token", None)
        tasks = main.BackgroundTasks()
        # No registered design, yet the stage 1 FAIL may run.
        main.run_inspection("INS-stage1", tasks)
        main.process_inspection("INS-stage1")

    assert record["status"] == "done"
    assert record["decision"] == "FAIL"
    assert record["failure_reasons"] == [reason]
    assert record["defects"] == [] and record["cv_candidates"] == []
    assert record["timings"]["total_inspection_ms"] >= 0
    assert record["stitched_image"]["status"] == "uploaded"
    publish.assert_called_once_with(record)  # MQTT result, as for any FAIL
    assert main.tray_for(record["decision"]) == "FAIL"
    assert "comparing" not in phases
    assert phases[-1] == "done"


def rejection(code, message):
    error = HTTPException(status_code=422, detail=message)
    error.__cause__ = GoldenImageError(code, message)
    return error


PHOTO = cv2.imencode(".png", np.full((2000, 3000, 3), 200, np.uint8))[1].tobytes()
NO_BOARD = "No clear PCB outline or layout found."


def test_photo_check_rejection_becomes_a_fail_inspection():
    response, mocks = post_photo(identification("MATCH", "PCB-A"),
                                 upload={"side_effect": rejection("board_not_found", NO_BOARD)}, content=PHOTO)
    assert_stage1_fail(response, mocks, main.UNIDENTIFIED_BOARD_ID, "Photo rejected at stage 1")
    assert NO_BOARD in mocks.inspection["_identity_failure"]
    mocks.identify.assert_not_called()
    # The whole photo, scaled down, is the inspection's image.
    assert mocks.inspection["regions"][1]["width_px"] == main.REJECTED_PHOTO_MAX_PX


def test_photo_check_rejection_with_selected_type_fails_under_that_type():
    response, mocks = post_photo(identification("MATCH", "PCB-A"), data={"board_id": "PCB-A"},
                                 upload={"side_effect": rejection("board_not_found", "No PCB")},
                                 content=PHOTO)
    assert_stage1_fail(response, mocks, "PCB-A", "No PCB")


def test_invalid_typed_size_is_still_rejected():
    response, mocks = post_photo(identification("MATCH", "PCB-A"),
                                 upload={"side_effect": rejection("invalid_value", "width_mm must be greater than 0")},
                                 content=PHOTO)
    assert response.status_code == 422
    mocks.run.assert_not_called()
