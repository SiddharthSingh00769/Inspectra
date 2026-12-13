"""Whole-board inputs are temporary; the final annotation is the preview and S3 file."""

from unittest.mock import patch

import numpy as np

from backend import main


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


def test_input_removed_only_after_cloud_confirmation(tmp_path):
    key = "inspections/INS-test/regions/region_1.png"
    path = tmp_path / key
    path.parent.mkdir(parents=True)
    path.write_bytes(b"input")
    record = {"inspection_id": "INS-test", "comparison_mode": "whole_board", "discard_input_image": True,
              "regions": {1: {"s3_key": key}}}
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
    key = "inspections/INS-test/regions/region_1.png"
    path = tmp_path / key
    path.parent.mkdir(parents=True)
    path.write_bytes(b"input")
    record = {"inspection_id": "INS-test", "comparison_mode": "whole_board", "discard_input_image": True,
              "regions": {1: {"s3_key": key}}}
    cloud = {"stitched_image": {"status": "uploaded", "s3_key": main.stitched_image_key("INS-test")}}
    with patch.object(main, "STORAGE_ROOT", tmp_path), \
         patch.object(main.persistence, "cloud_inspection", return_value=cloud), \
         patch.object(main.s3_client, "client", side_effect=RuntimeError("offline")):
        assert not main.cleanup_uploaded_inspection_input(record)
    assert path.read_bytes() == b"input"
