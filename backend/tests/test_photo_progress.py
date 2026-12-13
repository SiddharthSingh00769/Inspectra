"""Photo preparation must expose real progress without blocking API reads."""

import threading
from unittest.mock import patch

from fastapi.testclient import TestClient

from backend import main


def test_progress_can_be_read_while_photo_preparation_is_blocked():
    started = threading.Event()
    release = threading.Event()
    responses = []

    async def prepare(_tasks, _file, _width, _height, _board, token):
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
