"""Only confirmed S3-backed annotated images may expire from the local cache."""

import os
import time
from unittest.mock import patch

from backend import main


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
