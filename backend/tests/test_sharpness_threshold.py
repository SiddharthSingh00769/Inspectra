"""The configurable focus threshold (INSPECTRA_MIN_PCB_SHARPNESS / processing.min_pcb_sharpness)."""

import cv2
import numpy as np
import pytest

from backend import main
from backend import opencv_lab as lab
from backend.tests.test_photo_validation import board, frame, local_photo_client  # noqa: F401
from inspection import golden_reference as gr
from inspection.golden_reference import GoldenImageError, analyse_golden

ENV = "INSPECTRA_MIN_PCB_SHARPNESS"


@pytest.fixture(autouse=True)
def clean_threshold(monkeypatch):
    monkeypatch.delenv(ENV, raising=False)
    monkeypatch.delenv("INSPECTRA_CONFIG", raising=False)
    gr._configured_sharpness.cache_clear()
    gr._valid_sharpness.cache_clear()
    yield
    gr._configured_sharpness.cache_clear()
    gr._valid_sharpness.cache_clear()


def use_config(monkeypatch, tmp_path, text):
    path = tmp_path / "machine.yaml"
    path.write_text(text, encoding="utf-8")
    monkeypatch.setenv("INSPECTRA_CONFIG", str(path))


def soft(board):
    """Like an ESP32-CAM capture: sharpness 4, between the prototype's 3 and the default 5."""
    return cv2.GaussianBlur(board, (0, 0), 4)


def test_default_is_five_without_setting(monkeypatch, tmp_path):
    use_config(monkeypatch, tmp_path, "processing:\n  px_per_mm: 40\n")
    assert gr.min_pcb_sharpness() == 5.0
    use_config(monkeypatch, tmp_path, "")
    gr._configured_sharpness.cache_clear()
    assert gr.min_pcb_sharpness() == 5.0
    monkeypatch.setenv("INSPECTRA_CONFIG", str(tmp_path / "missing.yaml"))
    assert gr.min_pcb_sharpness() == 5.0


def test_repository_config_sets_prototype_threshold():
    assert gr.min_pcb_sharpness() == 3.0


def test_config_value_and_environment_override(monkeypatch, tmp_path):
    use_config(monkeypatch, tmp_path, "processing:\n  min_pcb_sharpness: 3.5\n")
    assert gr.min_pcb_sharpness() == 3.5
    monkeypatch.setenv(ENV, "4.25")
    assert gr.min_pcb_sharpness() == 4.25
    monkeypatch.setenv(ENV, "  ")
    assert gr.min_pcb_sharpness() == 3.5


@pytest.mark.parametrize("value", ["abc", "", "0", "-3", "0.5", "nan", "inf", "-inf", "25", "3,0"])
def test_invalid_environment_values_fall_back_to_default(monkeypatch, tmp_path, value):
    use_config(monkeypatch, tmp_path, "processing:\n  min_pcb_sharpness: 3.0\n")
    monkeypatch.setenv(ENV, value)
    expected = 3.0 if not value.strip() else 5.0
    assert gr.min_pcb_sharpness() == expected


@pytest.mark.parametrize("value", ["abc", "0", "-1", "21", ".nan", "true", "[3]", "{a: 1}"])
def test_invalid_config_values_fall_back_to_default(monkeypatch, tmp_path, value):
    use_config(monkeypatch, tmp_path, f"processing:\n  min_pcb_sharpness: {value}\n")
    assert gr.min_pcb_sharpness() == 5.0


def test_range_limits_are_accepted(monkeypatch):
    for value in ("1", "1.0", "20", "20.0"):
        monkeypatch.setenv(ENV, value)
        assert gr.min_pcb_sharpness() == float(value)


def test_unreadable_config_keeps_default(monkeypatch, tmp_path):
    use_config(monkeypatch, tmp_path, "processing: [unclosed\n")
    assert gr.min_pcb_sharpness() == 5.0


def test_message_reports_score_and_threshold(monkeypatch, board):
    monkeypatch.setenv(ENV, "5")
    with pytest.raises(GoldenImageError) as exc:
        gr._check_sharpness(soft(board))
    assert exc.value.code == "blurred"
    assert "(sharpness 4.00, required 5.00)" in str(exc.value)
    assert "Check focus and lighting and retake the photo." in str(exc.value)


def test_threshold_decides_soft_photo(monkeypatch, board):
    monkeypatch.setenv(ENV, "5.0")
    with pytest.raises(GoldenImageError, match="blurred|sharp detail"):
        analyse_golden(frame(soft(board)), main.CAMERA)
    monkeypatch.setenv(ENV, "3.0")
    analysis = analyse_golden(frame(soft(board)), main.CAMERA)
    assert analysis.board_image.size
    # A very blurred photo is still rejected at the prototype threshold.
    with pytest.raises(GoldenImageError) as exc:
        gr._check_sharpness(cv2.GaussianBlur(board, (0, 0), 12))
    assert exc.value.code == "blurred"


def test_invalid_setting_cannot_disable_the_check(monkeypatch, board):
    monkeypatch.setenv(ENV, "0")
    with pytest.raises(GoldenImageError) as exc:
        gr._check_sharpness(soft(board))
    assert "required 5.00" in str(exc.value)


def test_other_checks_unchanged(monkeypatch, board):
    # Glare is still checked after a lowered focus threshold.
    monkeypatch.setenv(ENV, "1")
    board[150:350, 200:470] = 255
    with pytest.raises(GoldenImageError, match="highlight"):
        analyse_golden(frame(board), main.CAMERA)
    with pytest.raises(GoldenImageError) as exc:
        gr._check_sharpness(np.full((8, 8, 3), 120, np.uint8))
    assert exc.value.code == "low_resolution"


def test_lab_uses_the_shared_check():
    assert lab._check_sharpness is gr._check_sharpness


def test_registration_and_inspection_endpoints_use_threshold(monkeypatch, board, local_photo_client):
    client = local_photo_client
    photo = cv2.imencode(".png", frame(soft(board)))[1].tobytes()
    form = {"board_name": "ESP32-CAM", "width_mm": 18, "height_mm": 12}

    monkeypatch.setenv(ENV, "5.0")
    rejected = client.post("/boards/golden", files={"file": ("soft.png", photo, "image/png")}, data=form)
    assert rejected.status_code == 422, rejected.text[:300]
    assert "required 5.00" in rejected.text

    monkeypatch.setenv(ENV, "3.0")
    registered = client.post("/boards/golden", files={"file": ("soft.png", photo, "image/png")}, data=form)
    assert registered.status_code == 201, registered.text[:300]
    board_id = registered.json()["board_id"]

    def inspect():
        return client.post("/inspections/from-photo", data={"board_id": board_id},
                           files={"file": ("soft.png", photo, "image/png")})

    monkeypatch.setenv(ENV, "5.0")
    rejected = inspect()
    # Old: a blurred inspection photo was a 422 and stopped at stage 1.
    # assert rejected.status_code == 422, rejected.text[:300]
    # Now the board is inspected as FAIL with the photo check's reason.
    assert rejected.status_code == 200, rejected.text[:300]
    failed = main.inspections[rejected.json()["inspection_id"]]
    assert failed["decision"] == "FAIL"
    assert "required 5.00" in failed["review_reasons"][0]

    monkeypatch.setenv(ENV, "3.0")
    accepted = inspect()
    assert accepted.status_code == 200, accepted.text[:300]
    assert main.inspections[accepted.json()["inspection_id"]]["decision"] == "PASS"
