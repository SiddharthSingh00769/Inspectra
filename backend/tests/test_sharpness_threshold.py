"""Whole-board photo preprocessing must not depend on capture quality."""

import cv2
import pytest

from backend import main
from backend.tests.test_photo_validation import board, frame, local_photo_client  # noqa: F401


@pytest.mark.parametrize("quality", ["blur", "glare"])
def test_registration_and_inspection_accept_soft_or_bright_photos(
    quality, board, local_photo_client, monkeypatch
):
    # Existing installations may still have the former override set.
    monkeypatch.setenv("INSPECTRA_MIN_PCB_SHARPNESS", "20")
    if quality == "blur":
        board = cv2.GaussianBlur(board, (0, 0), 8)
    else:
        board[150:350, 200:470] = 255
    raw = cv2.imencode(".jpg", frame(board))[1].tobytes()
    files = {"file": ("pcb.jpg", raw, "image/jpeg")}
    form = {"board_name": "ESP32", "width_mm": 72, "height_mm": 48}
    client = local_photo_client

    preview = client.post("/boards/golden/analyze", files=files, data=form)
    assert preview.status_code == 200, preview.text[:300]
    assert preview.json()["ready"]
    assert preview.json()["analysis"]["px_per_mm"] == pytest.approx(10, abs=.1)

    registered = client.post("/boards/golden", files=files, data=form)
    assert registered.status_code == 201, registered.text[:300]
    board_id = registered.json()["board_id"]
    response = client.post("/inspections/from-photo", files=files, data={"board_id": board_id})
    assert response.status_code == 200, response.text[:300]
    record = main.inspections[response.json()["inspection_id"]]
    assert record["decision"] == "PASS", record.get("failure_reasons")
    assert record["regions"][1]["comparison_ppm"] == pytest.approx(10, abs=.1)
