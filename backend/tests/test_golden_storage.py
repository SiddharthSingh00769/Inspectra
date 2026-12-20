"""New PCB registrations retain only the straightened golden board."""

import hashlib
import io
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import cv2
import numpy as np
import pytest
from fastapi.testclient import TestClient

from backend import main


def test_reused_board_id_refreshes_file_and_profile_even_at_same_size(tmp_path):
    key = "boards/PCB-test/golden/golden_board.png"
    path = tmp_path / key
    path.parent.mkdir(parents=True)
    first = np.full((200, 400, 3), 54, np.uint8)
    second = np.full_like(first, 135)
    raw = cv2.imencode(".png", first)[1].tobytes()
    path.write_bytes(raw)
    board = dict(board_id="PCB-test", created_at="first", width_mm=10, height_mm=5,
                 profile_source="golden", golden={"board_key": key}, record_version=2)
    with patch.object(main, "STORAGE_ROOT", tmp_path), patch.dict(main.boards, {"PCB-test": board}), \
         patch.object(main.s3_client, "client") as client:
        s3 = client.return_value
        s3.head_object.return_value = dict(ContentLength=len(raw), ETag=hashlib.md5(raw).hexdigest())
        assert main.design_profile(board).image.mean() == 54
        main.design_profile(board)
        assert s3.head_object.call_count == 1
        s3.get_object.assert_not_called()

        new = cv2.imencode(".png", second)[1].tobytes()
        board["created_at"] = "second"
        s3.head_object.return_value = dict(ContentLength=len(new), ETag=hashlib.md5(new).hexdigest())
        s3.get_object.return_value = {"Body": io.BytesIO(new)}
        assert main.design_profile(board).image.mean() == 135
        assert path.read_bytes() == new
        assert s3.get_object.call_count == 1

        board["created_at"] = "third"
        s3.head_object.side_effect = RuntimeError("offline")
        with pytest.raises(main.HTTPException) as error:
            main.design_profile(board)
        assert error.value.status_code == 503
        assert path.read_bytes() == new


def test_registration_saves_only_straightened_image():
    analysis_data = {"board_px": [400, 200], "px_per_mm_x": 40, "px_per_mm_y": 40}
    analysis = SimpleNamespace(
        measured=True, scale_source="user_dimensions", width_mm=10, height_mm=5,
        to_dict=lambda: analysis_data, px_per_mm=40, source_jpeg=False, background_hint=None,
        board_image=np.zeros((200, 400, 3), dtype=np.uint8),
    )
    report = {"plan_error": None, "max_inspectable_mm": [10, 5],
              "full_detail_mm": [10, 5], "similar_designs": [], "warnings": []}
    board = {"board_id": "PCB-test"}
    profile = SimpleNamespace(board_id=None)
    with patch.object(main, "analyse_upload", new_callable=AsyncMock, return_value=(analysis, b"original", ".png")), \
         patch.object(main, "golden_report", return_value=report), \
         patch.object(main, "add_board", return_value=board), \
         patch.object(main, "design_features", return_value=(profile, {})), \
         patch.object(main, "save_record"), \
         patch.object(main, "board_response", side_effect=lambda item: {"golden": main.golden_response(item["golden"])}), \
         patch.object(main, "store_file", return_value=True) as store:
        response = TestClient(main.app).post(
            "/boards/golden", data={"board_name": "Test", "width_mm": "10", "height_mm": "5"},
            files={"file": ("golden.png", b"original", "image/png")},
        )
    assert response.status_code == 201
    assert store.call_count == 1
    assert store.call_args.args[0] == "boards/PCB-test/golden/golden_board.png"
    assert "image_key" not in board["golden"]
    assert response.json()["golden"]["image_url"] is None
    assert response.json()["golden"]["board_image_url"].endswith("/golden_board.png")


def test_older_original_image_remains_available_in_response():
    golden = {"image_key": "boards/old/golden/golden.jpg", "board_key": "boards/old/golden/golden_board.png",
              "analysis": {"board_px": [400, 200], "px_per_mm_x": 40, "px_per_mm_y": 40}, "features": {}}
    assert main.golden_response(golden)["image_url"].endswith("/golden.jpg")
