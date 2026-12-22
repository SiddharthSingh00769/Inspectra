"""The local annotated preview is available before the S3 upload finishes."""

import threading
from unittest.mock import patch

import pytest
from fastapi import HTTPException

from backend import main
from backend.services import persistence


def test_preview_visible_while_result_is_being_saved(tmp_path):
    preview = tmp_path / "preview.png"
    preview.write_bytes(b"finished image")
    key = "inspections/INS-test/annotated/region_1.png"
    record = {
        "inspection_id": "INS-test", "board_id": "PCB-test", "comparison_mode": "whole_board",
        "status": "inspecting", "plan": main.whole_board_plan(10, 5),
        "regions_received": 1, "total_regions": 1,
        "regions": {1: {"region_no": 1, "planned_x_mm": 0, "scan_x_mm": 0,
                        "width_px": 400, "height_px": 200, "px_per_mm": 40,
                        "s3_key": "input.png", "upload_ms": 0, "uploaded_at": "now"}},
        "decision": None, "defects": [], "failure_reasons": [], "cv_candidates": [],
        "timings": {}, "model_version": None, "annotated_images": [], "error": None,
        "sorted_tray": None, "created_at": "now", "completed_at": None, "sorted_at": None,
    }
    saving = threading.Event()
    release = threading.Event()

    def blocked_save(*_args, **_kwargs):
        saving.set()
        assert release.wait(5)

    with patch.dict(main.inspections, {"INS-test": record}, clear=True), \
         patch.dict(main.boards, {"PCB-test": {}}, clear=True), \
         patch.object(main, "cv_inspect", return_value={"defects": [], "regions": [], "alignment_failures": []}), \
         patch.object(main, "ai_inspect", return_value={"defects": [], "model_version": "test"}), \
         patch.object(main, "save_annotated_images", return_value=[key]), \
         patch.object(main, "save_record", side_effect=blocked_save), \
         patch.object(main, "upload_stitched_image"), \
         patch.object(main.iot_mqtt.link, "publish_result"), \
         patch.object(main.persistence, "cloud_inspection", return_value=record), \
         patch.object(main, "local_path", return_value=preview):
        worker = threading.Thread(target=main.process_inspection, args=("INS-test",))
        worker.start()
        try:
            assert saving.wait(5)
            result = main.get_inspection("INS-test")
            assert result["annotated_preview_url"] == main.file_url(key)
            assert result["stitched_image"] is None
            assert "_annotated_preview_key" not in persistence.to_item("inspection", record)
        finally:
            release.set()
            worker.join(5)
        assert not worker.is_alive()


def test_preview_does_not_restore_a_deleted_cloud_inspection():
    with patch.dict(main.inspections, {"INS-deleted": {"_annotated_preview_key": "old.png"}}, clear=True), \
         patch.object(main.persistence, "cloud_inspection", return_value=None):
        with pytest.raises(HTTPException) as exc:
            main.get_inspection("INS-deleted")
    assert exc.value.status_code == 404
