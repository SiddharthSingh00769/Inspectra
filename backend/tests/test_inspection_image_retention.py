"""Inspection image lifecycle from local preview to S3-backed cache expiry."""

import os
import threading
import time
from unittest.mock import patch

import numpy as np
import pytest
from fastapi import HTTPException

from backend import main
from backend.services import persistence


def test_whole_board_annotation_is_written_directly_to_final_path(tmp_path):
    inspection = {"comparison_mode": "whole_board", "pending_files": []}
    region = {"region_no": 1, "s3_key": "input.png"}
    rendered = np.zeros((20, 40, 3), dtype=np.uint8)
    with patch.object(main, "STORAGE_ROOT", tmp_path), \
         patch.dict(main.inspections, {"INS-test": inspection}, clear=True), \
         patch.object(main, "create_annotated_image", return_value=rendered), \
         patch.object(main, "store_file", side_effect=AssertionError("upload started before result was saved")):
        keys = main.save_annotated_images(
            "INS-test", [region], {1: {"aligned": True, "aligned_image": rendered,
                                        "alignment_transform": np.eye(2, 3)}}, [], [],
        )
    assert keys == ["inspections/INS-test/annotated_stitched.png"]
    assert (tmp_path / keys[0]).is_file()
    assert not (tmp_path / "inspections/INS-test/annotated/region_1.png").exists()


def _temporary_input(tmp_path):
    key = "inspections/INS-test/regions/region_1.png"
    path = tmp_path / key
    path.parent.mkdir(parents=True)
    path.write_bytes(b"input")
    record = {"inspection_id": "INS-test", "comparison_mode": "whole_board", "discard_input_image": True,
              "regions": {1: {"s3_key": key}}}
    return path, record


def test_input_removed_only_after_cloud_confirmation(tmp_path):
    path, record = _temporary_input(tmp_path)
    final = main.stitched_image_key("INS-test")

    class S3:
        def head_object(self, **_kwargs):
            return {"ContentLength": 123}

    with patch.object(main, "STORAGE_ROOT", tmp_path), \
         patch.object(main.s3_client, "client", return_value=S3()), \
         patch.object(main.persistence, "cloud_inspection") as cloud:
        cloud.return_value = {"stitched_image": {"status": "failed", "s3_key": final}}
        assert not main.cleanup_uploaded_inspection_input(record)
        assert path.exists()
        cloud.return_value = {"stitched_image": {"status": "uploaded", "s3_key": final}}
        assert main.cleanup_uploaded_inspection_input(record)
        assert not path.exists()


def test_input_kept_when_s3_cannot_be_verified(tmp_path):
    path, record = _temporary_input(tmp_path)
    cloud = {"stitched_image": {"status": "uploaded", "s3_key": main.stitched_image_key("INS-test")}}
    with patch.object(main, "STORAGE_ROOT", tmp_path), \
         patch.object(main.persistence, "cloud_inspection", return_value=cloud), \
         patch.object(main.s3_client, "client", side_effect=RuntimeError("offline")):
        assert not main.cleanup_uploaded_inspection_input(record)
    assert path.read_bytes() == b"input"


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


def test_cleanup_keeps_recent_and_unconfirmed_files(tmp_path):
    now = time.time()
    root = tmp_path / "inspections"
    paths = {}
    for name in ("old-uploaded", "recent", "failed", "missing-s3", "size-mismatch"):
        folder = root / name
        folder.mkdir(parents=True)
        paths[name] = folder / "annotated_stitched.png"
        paths[name].write_bytes(b"annotated")
        if name != "recent":
            os.utime(paths[name], (now - 90000, now - 90000))
    input_image = root / "old-uploaded" / "region.png"
    input_image.write_bytes(b"only-local")

    def cloud_record(inspection_id):
        status = "failed" if inspection_id == "failed" else "uploaded"
        return {"stitched_image": {"status": status, "s3_key": main.stitched_image_key(inspection_id)}}

    class FakeS3:
        def head_object(self, *, Bucket, Key):
            if "missing-s3" in Key:
                raise RuntimeError("S3 object missing")
            return {"ContentLength": 1 if "size-mismatch" in Key else len(b"annotated")}

    with patch.object(main, "STORAGE_ROOT", tmp_path), \
         patch.object(main.persistence, "cloud_inspection", side_effect=cloud_record), \
         patch.object(main.s3_client, "client", return_value=FakeS3()):
        assert main.cleanup_annotated_image_cache(now) == 1

    assert not paths["old-uploaded"].exists()
    assert all(paths[name].exists() for name in ("recent", "failed", "missing-s3", "size-mismatch"))
    assert input_image.read_bytes() == b"only-local"


def test_cached_views_refresh_expiry_and_download_on_miss(tmp_path):
    key = "inspections/INS-test/annotated_stitched.png"
    target = tmp_path / key
    target.parent.mkdir(parents=True)
    target.write_bytes(b"image")
    old = time.time() - 90000
    os.utime(target, (old, old))

    with patch.object(main, "STORAGE_ROOT", tmp_path), \
         patch.object(main.s3_client, "download_file") as download:
        assert main.cached_file(key) == target.resolve()
        assert target.stat().st_mtime > old
        download.assert_not_called()
        target.unlink()
        download.side_effect = lambda _key, dest: open(dest, "wb").close()
        assert main.cached_file(key) == target.resolve()
        download.assert_called_once_with(key, str(target.resolve()))
