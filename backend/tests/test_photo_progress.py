"""Photo preparation must expose real progress without blocking API reads."""

import threading
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from backend import main
from backend.services import persistence


def test_progress_can_be_read_while_photo_preparation_is_blocked():
    started = threading.Event()
    release = threading.Event()
    responses = []

    async def prepare(_tasks, _file, _width, _height, _board, token, _batch, _item, **_source):
        main.set_photo_progress(token, "preparing_regions", regions_received=1, total_regions=3)
        main.update_live_photo(token, "preparing_image", board_id="PCB-1")
        started.set()
        assert release.wait(5)
        return {"inspection_id": "INS-1"}

    with TestClient(main.app) as client, patch.object(main, "_inspect_from_photo", prepare), \
         patch.dict(main._live_photo, {}, clear=True), patch.object(main, "notify_live_photo"):
        thread = threading.Thread(target=lambda: responses.append(client.post(
            "/inspections/from-photo", data={"progress_token": "test-progress"},
            files={"file": ("board.png", b"image", "image/png")},
        )))
        thread.start()
        try:
            assert started.wait(5)
            progress = client.get("/photo-progress/test-progress")
            assert progress.status_code == 200
            assert progress.json() == {"phase": "preparing_regions", "regions_received": 1, "total_regions": 3}
            # Another dashboard can read this without knowing the client token.
            shared = client.get("/photo-progress/live/current").json()
            assert shared["token"] == "test-progress"
            assert shared["phase"] == "preparing_image" and shared["board_id"] == "PCB-1"
        finally:
            release.set()
            thread.join(5)
        assert not thread.is_alive()
        assert responses[0].json() == {"inspection_id": "INS-1"}


def test_photo_preparation_failure_is_visible_to_other_devices():
    async def fail(*_args, **_source):
        raise RuntimeError("image could not be read")

    with patch.dict(main._live_photo, {}, clear=True), \
         patch.object(main, "notify_live_photo"), patch.object(main, "_inspect_from_photo", fail):
        client = TestClient(main.app, raise_server_exceptions=False)
        response = client.post("/inspections/from-photo", data={"progress_token": "failed"},
                               files={"file": ("board.png", b"bad", "image/png")})
        assert response.status_code == 500
        shared = client.get("/photo-progress/live/current").json()
        assert shared["phase"] == "error" and shared["error_phase"] == "identifying"
        assert "image could not be read" in shared["error"]


def test_batch_is_shared_counts_success_once_and_keeps_retries_separate():
    with patch.dict(main._photo_batches, {}, clear=True), \
         patch.dict(main._inspection_batches, {}, clear=True):
        client = TestClient(main.app)
        assert client.get("/photo-progress/batches/current").json()["total"] == 0
        created = client.post("/photo-progress/batches", json={"total": 2}).json()
        batch_id = created["batch_id"]
        main.link_photo_batch_item("INS-1", batch_id, 0)
        main.link_photo_batch_item("INS-1-retry", batch_id, 0)
        main.complete_photo_batch_item("INS-1")
        main.complete_photo_batch_item("INS-1-retry")
        assert client.get("/photo-progress/batches/current").json() == {
            "batch_id": batch_id, "total": 2, "completed": 1,
        }
        main.link_photo_batch_item("INS-error", batch_id, 1)
        main.discard_photo_batch_item("INS-error")
        assert client.get("/photo-progress/batches/current").json()["completed"] == 1
        main.link_photo_batch_item("INS-2", batch_id, 1)
        main.complete_photo_batch_item("INS-2")
        assert client.get("/photo-progress/batches/current").json()["completed"] == 2
        assert client.post("/photo-progress/batches", json={"total": 0}).status_code == 422


def test_photo_request_passes_batch_metadata_to_preparation():
    observed = []

    async def prepare(_tasks, _file, _width, _height, _board, _token, batch_id, batch_item, **_source):
        observed.append((batch_id, batch_item))
        return {"inspection_id": "INS-1"}

    with patch.object(main, "_inspect_from_photo", prepare):
        response = TestClient(main.app).post(
            "/inspections/from-photo", data={"batch_id": "batch-1", "batch_item": "2"},
            files={"file": ("board.png", b"image", "image/png")},
        )
    assert response.status_code == 200
    assert observed == [("batch-1", 2)]


def test_esp32_cannot_acknowledge_an_unconfirmed_selection():
    async def prepare(*_args, **_source):
        return {"inspection_id": "INS-12345678", "board_id": "PCB-1", "resolved_board_id": None,
                "result": {"result": "MATCH", "board_id": "PCB-2"}}

    boundary = "----InspectraESP32Boundary"
    body = (f'--{boundary}\r\nContent-Disposition: form-data; name="board_id"\r\n\r\nPCB-1\r\n'
            f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="pcb.jpg"\r\n'
            f'Content-Type: image/jpeg\r\n\r\nimage\r\n--{boundary}--\r\n')
    with patch.object(main, "_inspect_from_photo", prepare):
        response = TestClient(main.app).post(
            "/inspections/from-photo", content=body.encode(),
            headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
        )
    assert response.status_code == 200
    assert response.json()["result"] == {"result": "MATCH", "board_id": "PCB-2"}


def test_shared_progress_uses_latest_photo_and_retains_failure_stage():
    with patch.dict(main._live_photo, {}, clear=True), patch.object(main, "notify_live_photo"):
        client = TestClient(main.app)
        assert client.get("/photo-progress/live/current").json() == {"phase": "idle"}
        main.begin_live_photo("first", None)
        main.update_live_photo("first", "preparing_image", board_id="PCB-1")
        assert client.get("/photo-progress/live/current").json()["phase"] == "preparing_image"
        main.begin_live_photo("second", "PCB-2")
        main.update_live_photo("first", "done", decision="PASS")
        current = client.get("/photo-progress/live/current").json()
        assert current["token"] == "second" and current["phase"] == "identifying"
        assert current["identification_method"] == "selected"
        main.update_live_photo("second", "error", error="bad image")
        current = client.get("/photo-progress/live/current").json()
        assert current["error_phase"] == "identifying" and current["error"] == "bad image"


def test_live_notification_failure_does_not_interrupt_inspection():
    with patch.dict(main._live_photo, {}, clear=True), \
         patch.object(main.notifications, "publish", side_effect=RuntimeError("stream unavailable")):
        main.begin_live_photo("token", None)
        main.update_live_photo("token", "comparing")
        assert main.get_live_photo()["phase"] == "comparing"


@pytest.mark.parametrize("outcome", ["done", "upload_failed"])
def test_progress_follows_comparison_annotation_and_actual_upload(tmp_path, outcome):
    comparing = threading.Event()
    finish_compare = threading.Event()
    uploading = threading.Event()
    finish_upload = threading.Event()
    phases = []
    key = main.stitched_image_key("INS-live")
    path = tmp_path / key
    path.parent.mkdir(parents=True)
    path.write_bytes(b"local annotated preview")
    record = {"inspection_id": "INS-live", "board_id": "PCB-live", "comparison_mode": "whole_board",
              "status": "inspecting", "plan": main.whole_board_plan(10, 5), "_live_token": "token",
              "regions": {1: {"region_no": 1, "upload_ms": 0}}}

    def cv(*_args):
        comparing.set()
        assert finish_compare.wait(5)
        return {"defects": [], "regions": [], "alignment_failures": []}

    def upload(*_args, **_kwargs):
        uploading.set()
        assert finish_upload.wait(5)
        if outcome == "upload_failed":
            raise RuntimeError("S3 offline")

    def notified():
        phases.append(main.get_live_photo()["phase"])

    with patch.dict(main._live_photo, {}, clear=True), \
         patch.dict(main.inspections, {"INS-live": record}, clear=True), \
         patch.dict(main.boards, {"PCB-live": {}}, clear=True), \
         patch.object(main, "notify_live_photo", side_effect=notified), \
         patch.object(main, "cv_inspect", side_effect=cv), \
         patch.object(main, "save_annotated_images", return_value=[key]), \
         patch.object(main, "STORAGE_ROOT", tmp_path), \
         patch.object(main, "image_dimensions", return_value=(10, 5)), \
         patch.object(main, "upload_file", side_effect=upload), \
         patch.object(main, "save_record", return_value=True), \
         patch.object(main, "cleanup_uploaded_inspection_input"), \
         patch.object(main.notifications, "publish"), \
         patch.object(main.iot_mqtt.link, "publish_result",
                      side_effect=lambda _: phases.append("mqtt")) as mqtt:
        main.begin_live_photo("token", "PCB-live")
        main.update_live_photo("token", "starting_inspection", inspection_id="INS-live")
        worker = threading.Thread(target=main.process_inspection, args=("INS-live",))
        worker.start()
        try:
            assert comparing.wait(5)
            assert main.get_live_photo()["phase"] == "comparing"
            finish_compare.set()
            assert uploading.wait(5)
            assert main.get_live_photo()["phase"] == "uploading"
            assert main.get_live_photo()["decision"] == "PASS"
            mqtt.assert_not_called()
            assert "_live_token" not in persistence.to_item("inspection", record)
        finally:
            finish_compare.set()
            finish_upload.set()
            worker.join(5)
        assert not worker.is_alive()
        assert main.get_live_photo()["phase"] == outcome
        assert main.get_live_photo()["decision"] == "PASS"
        mqtt.assert_called_once_with(record)
        assert phases == ["identifying", "starting_inspection", "comparing", "deciding", "annotating", "saving_result", "uploading", outcome, "mqtt"]


def test_upload_retry_updates_failed_live_status(tmp_path):
    key = main.stitched_image_key("INS-retry")
    path = tmp_path / key
    path.parent.mkdir(parents=True)
    path.write_bytes(b"annotated")
    record = {"inspection_id": "INS-retry", "comparison_mode": "whole_board",
              "_live_token": "token", "decision": "FAIL"}
    with patch.dict(main._live_photo, {}, clear=True), \
         patch.object(main, "notify_live_photo"), \
         patch.object(main, "STORAGE_ROOT", tmp_path), \
         patch.object(main, "image_dimensions", return_value=(10, 5)), \
         patch.object(main, "upload_file", side_effect=[RuntimeError("S3 offline"), None]), \
         patch.object(main, "save_record", return_value=True), \
         patch.object(main, "cleanup_uploaded_inspection_input"):
        main.begin_live_photo("token", "PCB-live")
        assert main.upload_stitched_image(record)["status"] == "failed"
        assert main.get_live_photo()["phase"] == "upload_failed"
        assert main.upload_stitched_image(record)["status"] == "uploaded"
        assert main.get_live_photo()["phase"] == "done"
        assert main.get_live_photo()["error"] is None
