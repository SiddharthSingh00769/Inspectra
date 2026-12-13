"""New PCB registrations retain only the straightened golden board."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import numpy as np
from fastapi.testclient import TestClient

from backend import main


def test_registration_saves_only_straightened_image():
    analysis_data = {"board_px": [400, 200], "px_per_mm_x": 40, "px_per_mm_y": 40}
    analysis = SimpleNamespace(
        measured=True, scale_source="user_dimensions", width_mm=10, height_mm=5,
        to_dict=lambda: analysis_data,
    )
    report = {"plan_error": None, "max_inspectable_mm": [10, 5],
              "full_detail_mm": [10, 5], "similar_designs": [], "warnings": []}
    board = {"board_id": "PCB-test"}
    profile = SimpleNamespace(board_id=None)
    with patch.object(main, "analyse_upload", new_callable=AsyncMock, return_value=(analysis, b"original", ".png")), \
         patch.object(main, "golden_report", return_value=report), \
         patch.object(main, "add_board", return_value=board), \
         patch.object(main, "board_at", return_value=np.zeros((20, 40, 3), dtype=np.uint8)), \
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
