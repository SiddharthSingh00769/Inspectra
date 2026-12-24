"""Camera ROI and whole-frame fallbacks for raw ESP32-CAM photos.

The scenes are synthetic 1600 x 1200 px frames that imitate the
conveyor (white platform, black belt, rubber pads, IR sensor boards and
brackets). They are not physical captures.
"""

import math

import cv2
import numpy as np
import pytest
from fastapi.testclient import TestClient

from backend import main
from inspection import golden_reference as gr
from inspection.calibration import CameraCalibration, save_calibration
from inspection.golden_reference import CameraROI, GoldenImageError, analyse_golden

ESP32_BOUNDARY = "----InspectraESP32Boundary"
ROI = CameraROI.from_config({"enabled": True, "x_min": 0.0125, "x_max": 0.9875,
                             "y_min": 0.2083333333, "y_max": 0.9166666667})


def pcb(width=670, height=300, seed=19):
    """A green board with pads and a label, 10 px/mm for 67 x 30 mm."""
    rng = np.random.default_rng(seed)
    board = np.full((height, width, 3), [40, 110, 42], np.uint8)
    for x, y in rng.integers([25, 25], [width - 30, height - 25], size=(width * height // 2300, 2)):
        cv2.rectangle(board, (int(x), int(y)), (int(x) + 14, int(y) + 8), (70, 170, 210), -1)
    cv2.putText(board, "U1", (60, 120), cv2.FONT_HERSHEY_SIMPLEX, 2, (220, 220, 220), 3)
    return board


def capture(board, centre=(800, 680), angle=0.0, hardware=True):
    """A synthetic ESP32-CAM frame with the board on the belt."""
    image = np.full((1200, 1600, 3), 225, np.uint8)
    image[330:1030] = 22
    for x in (60, 380, 1220, 1480):
        cv2.rectangle(image, (x, 360), (x + 70, 1000), (55, 52, 60), -1)
    if hardware:
        cv2.rectangle(image, (150, 40), (520, 210), (40, 110, 42), -1)
        cv2.rectangle(image, (1050, 30), (1500, 220), (40, 110, 42), -1)
        cv2.rectangle(image, (0, 1120), (1600, 1200), (90, 90, 95), -1)
        cv2.circle(image, (300, 120), 30, (20, 20, 20), -1)
    if board is not None:
        height, width = board.shape[:2]
        matrix = cv2.getRotationMatrix2D((width / 2, height / 2), angle, 1)
        matrix[:, 2] += np.array(centre) - (width / 2, height / 2)
        cv2.warpAffine(board, matrix, (1600, 1200), dst=image, borderMode=cv2.BORDER_TRANSPARENT)
    return image


def board_box(board, centre=(800, 680)):
    height, width = board.shape[:2]
    x0, y0 = centre[0] - width / 2, centre[1] - height / 2
    return [[x0, y0], [x0 + width, y0], [x0 + width, y0 + height], [x0, y0 + height]]


def esp32_body(fields, image_bytes):
    body = b""
    for name, value in fields.items():
        body += (f'--{ESP32_BOUNDARY}\r\nContent-Disposition: form-data; name="{name}"'
                 f'\r\n\r\n{value}\r\n').encode()
    body += (f'--{ESP32_BOUNDARY}\r\nContent-Disposition: form-data; name="file"; '
             'filename="pcb.jpg"\r\nContent-Type: image/jpeg\r\n\r\n').encode()
    return body + image_bytes + f"\r\n--{ESP32_BOUNDARY}--\r\n".encode()


def esp32_post(client, url, fields, image_bytes):
    return client.post(url, content=esp32_body(fields, image_bytes),
                       headers={"Content-Type": f"multipart/form-data; boundary={ESP32_BOUNDARY}"})


def png(image):
    return cv2.imencode(".png", image)[1].tobytes()


def jpg(image):
    # The firmware sends JPEG.
    return cv2.imencode(".jpg", image, [cv2.IMWRITE_JPEG_QUALITY, 95])[1].tobytes()


@pytest.fixture
def client(tmp_path, monkeypatch):
    # The real routes and PNG storage, without cloud services.
    monkeypatch.setattr(main, "STORAGE_ROOT", tmp_path)
    monkeypatch.setattr(main, "CONFIG_PATH", tmp_path / "machine.yaml")
    monkeypatch.setattr(main, "CAMERA_ROI", ROI)
    for name in ("boards", "inspections", "identifications", "_live_photo", "_photo_progress"):
        monkeypatch.setattr(main, name, {})
    monkeypatch.setattr(main, "TAKEN_BOARD_IDS", set())
    monkeypatch.setattr(main, "current_designs", lambda: dict(main.boards))
    monkeypatch.setattr(main, "golden_file", lambda board: main.local_path(board["golden"]["board_key"]))
    for name in ("create_record", "save_record", "upload_file", "cleanup_uploaded_inspection_input",
                 "remove_board_files"):
        monkeypatch.setattr(main, name, lambda *args, **kwargs: True)
    monkeypatch.setattr(main.persistence, "create", lambda *args: None)
    monkeypatch.setattr(main.persistence, "delete", lambda *args: None)
    monkeypatch.setattr(main.notifications, "publish", lambda *args: None)
    monkeypatch.setattr(main.iot_mqtt.link, "publish_result", lambda inspection: None)
    monkeypatch.setattr(main, "ai_inspect", lambda *_: pytest.fail("Unexpected AI call"))
    return TestClient(main.app)


# ------------------------------------------------------------------ ROI

def test_roi_for_a_1600_x_1200_capture():
    assert ROI.box((1200, 1600, 3)) == (20, 250, 1580, 1100)
    image = np.arange(1200 * 1600 * 3, dtype=np.uint32).reshape(1200, 1600, 3)
    x0, y0, x1, y1 = ROI.box(image.shape)
    roi = image[y0:y1, x0:x1]
    assert roi.shape[:2] == (850, 1560)
    assert np.array_equal(roi, image[250:1100, 20:1580])


def test_machine_yaml_roi_gives_the_requested_pixels():
    assert main.CAMERA_ROI is not None
    assert main.CAMERA_ROI.box((1200, 1600)) == (20, 250, 1580, 1100)
    # Same framing at another resolution: the same shares of the frame.
    assert main.CAMERA_ROI.box((600, 800)) == (10, 125, 790, 550)


def test_roi_is_skipped_for_other_proportions():
    assert ROI.box((720, 1280)) is None
    assert ROI.box((1600, 1200)) is None


@pytest.mark.parametrize("config", [
    None, {}, {"enabled": False, "x_min": .1, "x_max": .9, "y_min": .1, "y_max": .9},
    {"enabled": "yes", "x_min": .1, "x_max": .9, "y_min": .1, "y_max": .9},
    {"enabled": True, "x_min": .1, "x_max": .9, "y_min": .1},
    {"enabled": True, "x_min": .9, "x_max": .1, "y_min": .1, "y_max": .9},
    {"enabled": True, "x_min": .1, "x_max": 1.2, "y_min": .1, "y_max": .9},
    {"enabled": True, "x_min": -.1, "x_max": .9, "y_min": .1, "y_max": .9},
    {"enabled": True, "x_min": "a", "x_max": .9, "y_min": .1, "y_max": .9},
    {"enabled": True, "x_min": math.nan, "x_max": .9, "y_min": .1, "y_max": .9},
    {"enabled": True, "x_min": .1, "x_max": .9, "y_min": .1, "y_max": .9, "reference_px": [0, 1]},
])
def test_invalid_or_disabled_roi_config_turns_the_roi_off(config):
    assert CameraROI.from_config(config) is None


def test_tiny_roi_is_not_used():
    tiny = CameraROI(.5, .5001, .5, .5001)
    assert tiny.box((1200, 1600)) is None


def test_detection_runs_inside_the_roi_and_maps_back(monkeypatch):
    image = capture(pcb())
    original = image.copy()
    seen = []
    locate = gr.locate_board
    monkeypatch.setattr(gr, "locate_board", lambda search, *a, **k: seen.append(search.shape) or locate(search, *a, **k))
    result = analyse_golden(image, main.CAMERA, 67, 30, raw_capture=True, camera_roi=ROI)
    assert seen == [(850, 1560, 3)]
    # Full-frame coordinates for the dashboard's outline and the background hint.
    assert result.image_px == (1600, 1200)
    assert np.allclose(result.corners_px, board_box(pcb()), atol=1)
    assert result.located_by == "detected" and result.board_px == (670, 300)
    assert np.mean(cv2.absdiff(result.board_image, pcb())) < 2
    # The caller's photo is not changed.
    assert np.array_equal(image, original)


def test_roi_off_behaviour_is_unchanged():
    image = capture(pcb())
    before = analyse_golden(image, main.CAMERA, 67, 30)
    for kwargs in ({}, {"camera_roi": ROI}, {"raw_capture": False, "camera_roi": ROI}):
        after = analyse_golden(image, main.CAMERA, 67, 30, **kwargs)
        assert after.corners_px == before.corners_px
        assert np.array_equal(after.board_image, before.board_image)
        assert after.warnings == before.warnings


def test_board_outside_the_roi_is_not_searched():
    # A board lying on the platform above the belt is outside the inspection area.
    image = capture(None, hardware=False)
    image[20:230, 400:867] = cv2.resize(pcb(), (467, 210))
    assert analyse_golden(image, main.CAMERA, 67, 30).located_by == "detected"
    with pytest.raises(GoldenImageError):
        analyse_golden(image, main.CAMERA, 67, 30, raw_capture=True, camera_roi=ROI)


def test_other_framing_gets_a_warning_not_a_guess():
    image = cv2.resize(capture(pcb()), (1280, 720))
    result = analyse_golden(image, main.CAMERA, raw_capture=True, camera_roi=ROI)
    assert any("Camera ROI skipped" in warning for warning in result.warnings)


def test_roi_after_lens_correction(tmp_path, monkeypatch):
    # The calibration is for the full frame: correct first, then cut the ROI.
    monkeypatch.setattr(main, "CONFIG_PATH", tmp_path / "machine.yaml")
    monkeypatch.setattr(main, "CAMERA_ROI", ROI)
    k = np.array([[1400., 0, 800], [0, 1400., 600], [0, 0, 1.]])
    d = np.array([-.20, .02, 0., 0., 0.])
    save_calibration(CameraCalibration((1600, 1200), k, d, .25, None, 12),
                     tmp_path / "camera_calibration.yaml")
    grid = np.indices((1200, 1600), dtype=np.float32)[::-1].transpose(1, 2, 0).copy()
    sampling = cv2.undistortPoints(grid.reshape(-1, 2), k, d, P=k).reshape(grid.shape)
    distorted = cv2.remap(capture(pcb()), sampling, None, cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
    raw = png(distorted)
    plain = main._analyse_image(raw, 67, 30, False)
    camera = main._analyse_image(raw, 67, 30, False, None, True)
    assert not any("Lens correction skipped" in warning for warning in camera.warnings)
    assert camera.board_px == plain.board_px == (670, 300)
    assert np.allclose(camera.corners_px, plain.corners_px, atol=.5)
    # Corners are on the uploaded (distorted) photo, where the board was drawn.
    expected = cv2.projectPoints(
        np.column_stack((cv2.undistortPoints(np.float64(board_box(pcb())), k, None).reshape(-1, 2),
                         np.ones(4))), np.zeros(3), np.zeros(3), k, d)[0].reshape(-1, 2)
    assert np.allclose(camera.corners_px, expected, atol=1.5)


# ------------------------------------------------- border colour variation

DETECTORS = ("estimate_boundary", "_conveyor_outline", "_adaptive_outline", "_texture_outline")


def spy(monkeypatch, share):
    calls = []
    real = gr._border_background
    monkeypatch.setattr(gr, "_border_background", lambda image: (real(image)[0], share))
    for name in DETECTORS:
        original = getattr(gr, name)

        def wrapped(*args, _name=name, _original=original, **kwargs):
            calls.append(_name)
            return _original(*args, **kwargs)
        monkeypatch.setattr(gr, name, wrapped)
    return calls


@pytest.mark.parametrize("share", [.10, .25, .35, .60, .90])
def test_camera_board_is_detected_at_any_border_variation(monkeypatch, share):
    calls = spy(monkeypatch, share)
    result = analyse_golden(capture(pcb()), main.CAMERA, 67, 30, raw_capture=True, camera_roi=ROI)
    assert calls, "boundary detection was not attempted"
    assert result.located_by == "detected"
    assert np.allclose(result.corners_px, board_box(pcb()), atol=1)


@pytest.mark.parametrize("share", [.10, .25, .35, .60, .90])
def test_camera_capture_without_a_board_is_never_taken_whole(monkeypatch, share):
    calls = spy(monkeypatch, share)
    with pytest.raises(GoldenImageError):
        analyse_golden(capture(None), main.CAMERA, 67, 30, raw_capture=True, camera_roi=ROI)
    # The background-subtraction outline still runs after a mixed border.
    assert "estimate_boundary" in calls


def test_old_mixed_border_shortcut_is_kept_for_other_photos(monkeypatch):
    # A tight crop with a mixed border: still taken whole for scripts and uploads.
    monkeypatch.setattr(gr, "_border_background", lambda image: ([40, 110, 42], .9))
    for name in DETECTORS[1:]:
        monkeypatch.setattr(gr, name, lambda *a, **k: None)
    monkeypatch.setattr(gr, "_check_crop", lambda image: None)
    image = cv2.resize(pcb(), (1600, 1200))
    assert gr._coarse_board(image, .8)["located_by"] == "cropped"
    with pytest.raises(GoldenImageError):
        gr._coarse_board(image, .8, raw_capture=True)


def test_whole_frame_fallback_is_off_for_camera_captures():
    # No outline, and the border colour fills the frame (BOARD_IS_BACKGROUND).
    image = cv2.resize(pcb(), (1600, 1200))
    assert analyse_golden(image, main.CAMERA, 80, 60).located_by == "cropped"
    with pytest.raises(GoldenImageError):
        analyse_golden(image, main.CAMERA, 80, 60, raw_capture=True)
    # A board that fills the whole ROI is not taken as the board either.
    full = capture(None)
    full[250:1100, 20:1580] = pcb(1560, 850)
    with pytest.raises(GoldenImageError):
        analyse_golden(full, main.CAMERA, 78, 42.5, raw_capture=True, camera_roi=ROI)


# ------------------------------------------------------- source detection

@pytest.mark.parametrize("url, fields", [
    ("/boards/golden", {"board_name": "T", "width_mm": 67, "height_mm": 30}),
    ("/boards/golden/analyze", {"width_mm": 67, "height_mm": 30}),
    ("/inspections/from-photo", {}),
])
def test_only_esp32_requests_are_camera_captures(client, monkeypatch, url, fields):
    seen = []

    def analyse(contents, width, height, allow_turns, design_aspect=None, raw_capture=False):
        seen.append(raw_capture)
        raise main.HTTPException(status_code=418, detail="stop")

    monkeypatch.setattr(main, "_analyse_image", analyse)
    esp32_post(client, url, fields, jpg(capture(pcb())))
    # A script (requests / httpx) sends a random boundary.
    client.post(url, data=fields, files={"file": ("pcb.png", png(capture(pcb())), "image/png")})
    assert seen == [True, False]


def test_esp32_helper_matches_the_firmware_header_only():
    class Request:
        def __init__(self, value):
            self.headers = {} if value is None else {"content-type": value}

    assert main.is_esp32_capture(Request(f"multipart/form-data; boundary={ESP32_BOUNDARY}"))
    for other in (None, "multipart/form-data; boundary=abc123",
                  f"multipart/form-data; boundary={ESP32_BOUNDARY}x", "image/jpeg"):
        assert not main.is_esp32_capture(Request(other))


# ------------------------------------------------------- golden registration

@pytest.mark.parametrize("board, size, angle", [
    (pcb(), (67, 30), 0.0),
    (pcb(400, 270, 5), (40, 27), 0.0),
    (pcb(900, 450, 7), (90, 45), 0.0),
    (pcb(), (67, 30), 3.0),
])
def test_esp32_registration(client, board, size, angle):
    raw = jpg(capture(board, angle=angle))
    response = esp32_post(client, "/boards/golden",
                          {"board_name": "Cam", "width_mm": size[0], "height_mm": size[1]}, raw)
    assert response.status_code == 201, response.text[:300]
    record = main.boards[response.json()["board_id"]]
    analysis = record["golden"]["analysis"]
    assert analysis["located_by"] == "detected"
    assert analysis["image_px"] == [1600, 1200]
    assert np.allclose(analysis["board_px"], board.shape[1::-1], atol=3)
    centre = np.mean(analysis["corners_px"], axis=0)
    assert np.allclose(centre, (800, 680), atol=2)
    stored = main.load_stored_image(record["golden"]["board_key"])
    assert stored.shape[:2] == tuple(analysis["board_px"][::-1])
    # No stretching to the typed size: the native crop is kept.
    if angle == 0:
        assert np.mean(cv2.absdiff(stored, cv2.resize(board, stored.shape[1::-1]))) < 3


def test_esp32_registration_with_wrong_size_is_rejected(client):
    response = esp32_post(client, "/boards/golden",
                          {"board_name": "Cam", "width_mm": 67, "height_mm": 40}, jpg(capture(pcb())))
    assert response.status_code == 422
    assert "does not match" in response.json()["detail"]
    assert not main.boards


def test_esp32_registration_within_aspect_tolerance(client):
    # 2 % off the board's proportions: still inside the 3 % tolerance.
    response = esp32_post(client, "/boards/golden",
                          {"board_name": "Cam", "width_mm": 67, "height_mm": 30.6}, jpg(capture(pcb())))
    assert response.status_code == 201, response.text[:300]


@pytest.mark.parametrize("image", [capture(None), cv2.resize(pcb(), (1600, 1200))],
                         ids=["empty belt", "no outline"])
def test_esp32_registration_without_a_board_stores_nothing(client, image):
    response = esp32_post(client, "/boards/golden",
                          {"board_name": "Cam", "width_mm": 80, "height_mm": 60}, jpg(image))
    assert response.status_code == 422
    assert not main.boards


def test_script_registration_of_a_tight_crop_still_works(client):
    raw = png(cv2.resize(pcb(), (1600, 1200)))
    response = client.post("/boards/golden", files={"file": ("pcb.png", raw, "image/png")},
                           data={"board_name": "Crop", "width_mm": 80, "height_mm": 60})
    assert response.status_code == 201, response.text[:300]
    assert main.boards[response.json()["board_id"]]["golden"]["analysis"]["located_by"] == "cropped"


# --------------------------------------------------------------- inspection

def register(client, image=None):
    raw = jpg(capture(pcb()) if image is None else image)
    response = esp32_post(client, "/boards/golden", {"board_name": "Cam", "width_mm": 67, "height_mm": 30}, raw)
    assert response.status_code == 201, response.text[:300]
    return response.json()["board_id"]


@pytest.mark.parametrize("selected", [True, False])
def test_esp32_inspection_passes_against_its_registration(client, selected):
    board_id = register(client)
    # The same board a little further along the belt and slightly turned.
    raw = jpg(capture(pcb(), centre=(760, 700), angle=1.0))
    response = esp32_post(client, "/inspections/from-photo", {"board_id": board_id} if selected else {}, raw)
    assert response.status_code == 200, response.text[:300]
    body = response.json()
    assert body["photo"]["image_px"] == [1600, 1200]
    record = main.inspections[body["inspection_id"]]
    assert record["board_id"] == board_id
    assert record["decision"] == "PASS", record.get("decision_reasons")
    if selected:
        # The firmware's acknowledgement is unchanged.
        assert body["result"]["result"] == "SKIPPED" and body["result"]["verification"] == "MATCH"
    else:
        assert body["result"]["result"] == "MATCH"


def test_esp32_inspection_without_a_board_fails_safely(client):
    register(client)
    response = esp32_post(client, "/inspections/from-photo", {}, jpg(capture(None)))
    assert response.status_code == 200, response.text[:300]
    body = response.json()
    assert body["result"]["method"] == "photo check"
    assert body["failure_stage"] == "identification"
    record = main.inspections[body["inspection_id"]]
    assert record["decision"] == "FAIL"
    # The rejected photo itself is kept as the inspection's image.
    image = main.load_stored_image(record["regions"][1]["s3_key"])
    assert image.shape[:2] == (1200, 1600)


def test_script_inspection_of_a_tight_crop_still_works(client):
    crop = png(cv2.resize(pcb(), (1600, 1200)))
    registered = client.post("/boards/golden", files={"file": ("pcb.png", crop, "image/png")},
                             data={"board_name": "Crop", "width_mm": 80, "height_mm": 60})
    assert registered.status_code == 201, registered.text[:300]
    response = client.post("/inspections/from-photo", files={"file": ("pcb.png", crop, "image/png")})
    assert response.status_code == 200, response.text[:300]
    body = response.json()
    assert body["photo"]["located_by"] == "cropped"
    assert main.inspections[body["inspection_id"]]["decision"] == "PASS"
