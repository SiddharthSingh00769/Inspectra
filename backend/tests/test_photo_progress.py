"""Photo preparation must expose real progress without blocking API reads."""

import threading
from unittest.mock import patch

from fastapi.testclient import TestClient

from backend import main


def test_progress_can_be_read_while_photo_preparation_is_blocked():
    started = threading.Event()
    release = threading.Event()
    responses = []

    async def prepare(_tasks, _file, _width, _height, _board, token, _batch, _item):
        main.set_photo_progress(token, "preparing_regions", regions_received=1, total_regions=3)
        started.set()
        assert release.wait(5)
        return {"inspection_id": "INS-1"}

    with TestClient(main.app) as client, patch.object(main, "_inspect_from_photo", prepare):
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
        finally:
            release.set()
            thread.join(5)
        assert not thread.is_alive()
        assert responses[0].json() == {"inspection_id": "INS-1"}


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

    async def prepare(_tasks, _file, _width, _height, _board, _token, batch_id, batch_item):
        observed.append((batch_id, batch_item))
        return {"inspection_id": "INS-1"}

    with patch.object(main, "_inspect_from_photo", prepare):
        response = TestClient(main.app).post(
            "/inspections/from-photo", data={"batch_id": "batch-1", "batch_item": "2"},
            files={"file": ("board.png", b"image", "image/png")},
        )
    assert response.status_code == 200
    assert observed == [("batch-1", 2)]
