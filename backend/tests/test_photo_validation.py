"""Exercise photo geometry and comparison without cloud writes."""

import json
import cv2
import numpy as np
import pytest
from fastapi.testclient import TestClient

from backend import main
from inspection import calibration
from inspection.board_identifier import DesignProfile, Identification, identify
from inspection.calibration import CameraCalibration, save_calibration
from inspection.defect_detection import detect_defects, group_regions
from inspection.golden_reference import GoldenImageError, analyse_golden
from inspection.local_comparison import local_reference, structural_evidence


@pytest.fixture
def board():
    rng = np.random.default_rng(19)
    board = np.full((480, 720, 3), [40, 110, 42], np.uint8)
    for x, y in rng.integers([25, 25], [690, 455], size=(150, 2)):
        cv2.rectangle(board, (x, y), (x + 14, y + 8), (70, 170, 210), -1)
    cv2.putText(board, "U1", (70, 160), cv2.FONT_HERSHEY_SIMPLEX, 2, (220, 220, 220), 3)
    return board


def frame(board):
    return cv2.copyMakeBorder(board, 70, 70, 70, 70, cv2.BORDER_CONSTANT, value=(185, 185, 185))


def conveyor(board):
    """Vertical belt, pale workbench, partial sensor board and a green wire."""
    photo = np.full((800, 600, 3), 210, np.uint8)
    photo[:, 190:410] = 18
    for y in range(0, 800, 54):
        photo[y:y+3, 190:410] = 90
    photo[480:680, :140] = (40, 110, 42)
    cv2.line(photo, (599, 70), (475, 690), (40, 110, 42), 3)
    if board is not None:
        photo[225:575, 220:380] = np.rot90(cv2.resize(board, (350, 160)))
    return photo


@pytest.mark.parametrize("turns", range(4))
def test_conveyor_reference_and_incoming_rotation(board, turns):
    scene = conveyor(board)
    ref = analyse_golden(scene, main.CAMERA, 70, 32)
    assert ref.located_by == "detected"
    assert ref.board_px == (350, 160)
    assert (ref.width_mm, ref.height_mm) == (70, 32)
    assert np.allclose(ref.corners_px, [[220, 575], [220, 225], [380, 225], [380, 575]], atol=1)
    assert np.mean(cv2.absdiff(ref.board_image, cv2.resize(board, (350, 160)))) < 2
    incoming = analyse_golden(np.rot90(scene, turns), main.CAMERA, allow_turns=True)
    assert incoming.located_by == "detected"
    profile = DesignProfile.from_image("A", 70, 32, ref.board_image, main.ID_SETTINGS)
    design = {"width_mm": 70, "height_mm": 32, "_profile": profile}
    aligned, _ = main.whole_board_photo(incoming, design)
    assert np.mean(cv2.absdiff(aligned, cv2.resize(ref.board_image, aligned.shape[1::-1]))) < 2


def test_conveyor_does_not_become_the_reference(board):
    for scene in (conveyor(None), conveyor(board)[:450]):
        with pytest.raises(GoldenImageError):
            analyse_golden(scene, main.CAMERA)
    with pytest.raises(GoldenImageError) as error:
        analyse_golden(conveyor(board), main.CAMERA, 60, 32)
    assert error.value.code == "size_mismatch"


def test_conveyor_selects_central_board_over_larger_sensor(board):
    scene = conveyor(board)
    scene[355:700, 10:185] = (40, 110, 42)
    scene[:, :8] = 210
    photo = analyse_golden(scene, main.CAMERA, 70, 32)
    assert photo.board_px == (350, 160)
    assert min(x for x, _ in photo.corners_px) > 215


def test_conveyor_tilted_jpeg_and_perspective(board):
    scene = conveyor(None)
    src = np.float32([[0, 0], [159, 0], [159, 349], [0, 349]])
    dst = np.float32([[204, 233], [365, 220], [392, 568], [235, 580]])
    upright = np.rot90(cv2.resize(board, (350, 160)))
    cv2.warpPerspective(upright, cv2.getPerspectiveTransform(src, dst), (600, 800),
                        dst=scene, borderMode=cv2.BORDER_TRANSPARENT)
    raw = cv2.imencode(".jpg", scene, [cv2.IMWRITE_JPEG_QUALITY, 75])[1].tobytes()
    reference = main._analyse_image(raw, 70, 32, False)
    incoming = main._analyse_image(raw, 70, 32, True)
    assert np.allclose(incoming.corners_px, dst, atol=3)
    assert reference.board_px == incoming.board_px[::-1]
    assert (incoming.width_mm, incoming.height_mm) == (32, 70)
    assert np.array_equal(reference.board_image, np.rot90(incoming.board_image, -1))


@pytest.fixture
def local_photo_client(tmp_path, monkeypatch):
    # Exercise the real routes and PNG storage without cloud services.
    monkeypatch.setattr(main, "STORAGE_ROOT", tmp_path)
    monkeypatch.setattr(main, "CONFIG_PATH", tmp_path / "machine.yaml")
    for name in ("boards", "inspections", "identifications", "_live_photo", "_photo_progress"):
        monkeypatch.setattr(main, name, {})
    monkeypatch.setattr(main, "TAKEN_BOARD_IDS", set())
    monkeypatch.setattr(main, "current_designs", lambda: dict(main.boards))
    monkeypatch.setattr(main, "golden_file", lambda board: main.local_path(board["golden"]["board_key"]))
    for name in ("create_record", "save_record", "upload_file", "cleanup_uploaded_inspection_input", "remove_board_files"):
        monkeypatch.setattr(main, name, lambda *args, **kwargs: True)
    monkeypatch.setattr(main.persistence, "create", lambda *args: None)
    monkeypatch.setattr(main.persistence, "delete", lambda *args: None)
    monkeypatch.setattr(main.notifications, "publish", lambda *args: None)
    monkeypatch.setattr(main.iot_mqtt.link, "publish_result", lambda inspection: None)
    monkeypatch.setattr(main, "ai_inspect", lambda *_: pytest.fail("Unexpected AI call"))
    return TestClient(main.app)


@pytest.mark.parametrize("source", ["python", "dashboard", "esp32"])
@pytest.mark.parametrize("selected, outcome, soft", [
    (True, "PASS", False), (False, "PASS", False),
    (True, "PASS", True), (False, "PASS", True),
    (True, "mismatch", False), (False, "unknown", False),
])
def test_photo_clients_share_one_pipeline(board, local_photo_client, monkeypatch, source, selected, outcome, soft):
    client = local_photo_client
    if soft:
        board = cv2.GaussianBlur(board, (0, 0), 8)
    width, height = (72, 48) if soft else (18, 12)
    raw = cv2.imencode(".jpg", frame(board))[1].tobytes()
    files = {"file": ("pcb.jpg", raw, "image/jpeg")}
    registered = client.post("/boards/golden", files=files,
                             data={"board_name": "Test", "width_mm": width, "height_mm": height})
    assert registered.status_code == 201, registered.text[:300]
    board_id = registered.json()["board_id"]
    if outcome != "PASS":
        identification = (Identification("MATCH", "PCB-9999", 0.99, [], []) if selected else
                          Identification("UNKNOWN", None, 0.05, [], []))
        monkeypatch.setattr(main, "identify", lambda *args, **kwargs: identification)
        monkeypatch.setattr(main, "cv_inspect", lambda *_: pytest.fail("Unexpected comparison"))
    monkeypatch.setattr(main.iot_mqtt.link, "enabled", True)
    sent = []
    monkeypatch.setattr(main.iot_mqtt.link, "publish_result", lambda record: sent.append(
        main.iot_mqtt.link.result_message(record)))
    cursor = main.photo_changes()["cursor"]
    if source == "esp32":
        boundary = "----InspectraESP32Boundary"
        head = ""
        if selected:
            head += f'--{boundary}\r\nContent-Disposition: form-data; name="board_id"\r\n\r\n{board_id}\r\n'
        head += (f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="pcb.jpg"\r\n'
                 'Content-Type: image/jpeg\r\n\r\n')
        response = client.post("/inspections/from-photo",
                               headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
                               content=head.encode() + raw + f"\r\n--{boundary}--\r\n".encode())
    else:
        data = {"progress_token": "browser"} if source == "dashboard" else {}
        if selected:
            data["board_id"] = board_id
        response = client.post("/inspections/from-photo", data=data, files=files)
    assert response.status_code == 200, response.text[:300]
    body = response.json()
    expected = "UNKNOWN" if outcome == "unknown" else "MATCH"
    if source == "esp32" and selected:
        assert body["board_id"] == board_id and body["result"]["result"] == "SKIPPED"
        assert body["result"]["verification"] == ("MATCH" if outcome == "PASS" else "FAILED")
    else:
        assert body["result"]["result"] == expected
    assert main.identifications[body["identification_id"]]["result"]["result"] == expected
    assert len(sent) == 1
    message = sent[0]
    assert message["inspection_id"] == body["inspection_id"]
    assert message["decision"] == message["tray"] == ("PASS" if outcome == "PASS" else "FAIL")
    assert len(json.dumps(message).encode()) < 1536
    photos = client.get("/photo-progress/live/events", params={"after": cursor}).json()["photos"]
    assert len({item["token"] for item in photos}) == 1
    assert photos[0]["token"] and (photos[0]["token"] == "browser") == (source == "dashboard")
    assert all(item["decision"] == message["decision"] for item in photos[-4:])
    if outcome == "PASS":
        assert "failure_reason" not in message and "failure_reason" not in photos[-1]
        assert [item["phase"] for item in photos] == [
            "identifying", "preparing_image", "starting_inspection", "comparing", "deciding",
            "annotating", "saving_result", "uploading", "done"]
        return

    assert [item["phase"] for item in photos] == [
        "identifying", "starting_inspection", "deciding", "annotating", "saving_result", "uploading", "done"]
    reason = body["failure_reason"]
    assert ("PCB-9999" in reason and board_id in reason) if selected else "golden reference" in reason
    record = main.inspections[body["inspection_id"]]
    item = main.persistence.to_item("inspection", record)
    saved = main.persistence.from_item("inspection", item)
    monkeypatch.setattr(main.persistence, "cloud_inspection", lambda _: saved)
    monkeypatch.setattr(main.persistence, "cloud_inspections", lambda: {body["inspection_id"]: saved})
    detail = client.get("/inspections/" + body["inspection_id"]).json()
    row = client.get("/inspections").json()["inspections"][0]
    for result in [detail, row, message, *photos[-4:]]:
        assert result["decision"] == "FAIL"
        assert result["failure_stage"] == "identification" and result["failure_reason"] == reason


@pytest.mark.parametrize("automatic", [True, False])
def test_same_upload_matches_registered_pixels(board, local_photo_client, monkeypatch, automatic):
    raw = cv2.imencode(".png", frame(board))[1].tobytes()
    files = {"file": ("board.png", raw, "image/png")}
    client = local_photo_client
    registered = client.post("/boards/golden", files=files,
                             data={"board_name": "Test", "width_mm": 18, "height_mm": 12})
    assert registered.status_code == 201, registered.text[:300]
    board_id = registered.json()["board_id"]
    golden = main.load_stored_image(main.boards[board_id]["golden"]["board_key"])

    analyse = main._analyse_image
    calls = []

    def track(contents, width, height, *args, **kwargs):
        assert contents == raw
        calls.append((width, height))
        photo = analyse(contents, width, height, *args, **kwargs)
        if width is None:
            # Simulate a preliminary outline including a few background pixels.
            photo.board_image = np.roll(photo.board_image, 4, axis=0)
        return photo

    monkeypatch.setattr(main, "_analyse_image", track)
    data = {} if automatic else {"board_id": board_id}
    response = client.post("/inspections/from-photo", data=data, files=files)
    assert response.status_code == 200, response.text[:300]
    assert calls == ([(None, None), (18, 12)] if automatic else [(18, 12)])
    assert response.json()["photo"]["scale_source"] == "design"
    record = main.inspections[response.json()["inspection_id"]]
    incoming = main.load_stored_image(record["regions"][1]["s3_key"])
    assert np.array_equal(incoming, golden)
    assert record["decision"] == "PASS"
    assert not record["cv_candidates"]


@pytest.mark.parametrize("turns", [0, 1, 2, 3])
def test_orientation_before_physical_scaling(board, turns):
    profile = DesignProfile.from_image("A", 18, 12, board, main.ID_SETTINGS)
    photo = analyse_golden(frame(np.rot90(board, turns)), main.CAMERA, 18, 12, allow_turns=True)
    found = identify(main.image_boundary(photo), photo.px_per_mm, [profile], main.ID_SETTINGS, allow_turns=True)
    assert found.result == "MATCH"
    assert found.candidates[0].rotation_deg == 90 * turns
    design = {"width_mm": 18, "height_mm": 12, "_profile": profile}
    for candidate in (None, found.candidates[0]):
        image, _ = main.whole_board_photo(photo, design, candidate)
        assert image.shape == board.shape
        assert np.mean(cv2.absdiff(image, board)) < 8


def test_ambiguous_orientation_stops_before_comparison(board):
    symmetric = np.maximum(board, cv2.rotate(board, cv2.ROTATE_180))
    profile = DesignProfile.from_image("A", 18, 12, symmetric, main.ID_SETTINGS)
    photo = analyse_golden(frame(symmetric), main.CAMERA, 18, 12, allow_turns=True)
    found = identify(main.image_boundary(photo), photo.px_per_mm, [profile], main.ID_SETTINGS, allow_turns=True)
    assert found.result == "UNCERTAIN"
    assert found.candidates[0].rotation_margin < main.ID_SETTINGS.min_margin
    design = {"width_mm": 18, "height_mm": 12, "_profile": profile}
    with pytest.raises(main.HTTPException) as error:
        main.whole_board_photo(photo, design)
    assert error.value.status_code == 422
    assert "orientation" in error.value.detail


def test_perspective_and_uneven_background(board):
    frame = np.tile(np.linspace(52, 232, 1000, dtype=np.uint8)[None, :, None], (720, 1, 3))
    corners = np.float32([[152, 115], [845, 98], [883, 592], [119, 601]])
    transform = cv2.getPerspectiveTransform(np.float32([[0, 0], [719, 0], [719, 479], [0, 479]]), corners)
    cv2.warpPerspective(board, transform, (1000, 720), dst=frame, borderMode=cv2.BORDER_TRANSPARENT)
    photo = analyse_golden(frame, main.CAMERA)
    assert np.allclose(photo.corners_px, corners, atol=6)
    corrected = cv2.resize(photo.board_image, (720, 480))
    assert np.mean(cv2.absdiff(corrected, board)) < 8


def test_small_frames_are_located_by_geometry():
    photo = np.full((24, 48, 3), 180, np.uint8)
    with pytest.raises(GoldenImageError, match="No clear PCB outline"):
        analyse_golden(photo, main.CAMERA)
    photo[4:-4, 4:-4] = (25, 120, 35)
    result = analyse_golden(photo, main.CAMERA, 80, 32)
    assert result.board_px == (40, 16)
    assert result.px_per_mm == pytest.approx(0.5)


def test_soft_and_overexposed_photos_still_get_cropped(board):
    soft = cv2.GaussianBlur(board, (0, 0), 12)
    board[150:350, 200:470] = 255
    for image in (soft, board):
        photo = analyse_golden(frame(image), main.CAMERA, 72, 48)
        assert photo.located_by == "detected"
        assert photo.board_px == pytest.approx((720, 480), abs=2)
        assert photo.px_per_mm == pytest.approx(10, abs=.1)


def test_diffuse_light_and_local_defect(board):
    x = np.linspace(-1, 1, board.shape[1], dtype=np.float32)
    shift = 15 * x + 12 * (1 - x*x)
    capture = np.clip(board + shift[None, :, None], 0, 255).astype(np.uint8)
    result = detect_defects(capture, board, 40, settings=main.CV_SETTINGS)
    assert not result.defects
    assert max(result.reference_residual) <= main.CV_SETTINGS.max_reference_residual
    capture[118:148, 370:400] = 255
    capture[350:366, 500:516] = 0
    result = detect_defects(capture, board, 40, settings=main.CV_SETTINGS)
    assert any(x <= 508 < r and y <= 358 < b for x, y, r, b in
               (item["bbox_px"] for item in result.defects))


def test_whole_board_distinguishes_poor_capture_from_local_damage(board, monkeypatch):
    images = {"golden": board}
    monkeypatch.setattr(main, "load_stored_image", images.__getitem__)
    region = dict(region_no=1, scan_x_mm=0, planned_x_mm=0, s3_key="incoming", px_per_mm=40)
    design = {"golden": {"board_key": "golden"}}

    def check(incoming):
        images["incoming"] = incoming
        result = main.cv_inspect([region], design, whole_board=True)
        assert not result["alignment_failures"]
        decision, reasons = main.decide([], result["defects"], [], result["reference_mismatches"])
        return decision, reasons, result["defects"]

    assert check(board.copy()) == ("PASS", [], [])

    # A strong shadow on one half and glare on the other affect the whole surface.
    shift = np.where(np.arange(board.shape[1]) < board.shape[1] // 2, -55, 55)
    uneven = np.clip(board + shift[None, :, None], 0, 255).astype(np.uint8)
    decision, reasons, defects = check(uneven)
    assert decision == "FAIL" and not defects
    assert "retake" in reasons[0]

    # A large but localized change also raises the residual check. Keep the defect.
    damaged = board.copy()
    damaged[100:350, 200:450] = 210
    decision, reasons, defects = check(damaged)
    assert decision == "FAIL" and defects
    assert any("golden reference" in reason for reason in reasons)


def test_protruding_connector_and_subpixel_edges(board):
    photo = frame(board)
    photo[250:365, 790:832] = 10
    result = analyse_golden(photo, main.CAMERA, 18, 12)
    assert result.board_px == (720, 480)
    assert np.allclose(result.corners_px, [[69.5, 69.5], [789.5, 69.5],
                                           [789.5, 549.5], [69.5, 549.5]], atol=.25)


@pytest.mark.parametrize("left,right", [(32, 496), (304, 768), (144, 656)])
def test_long_headers_leave_short_sections_of_substrate(board, left, right):
    body = cv2.resize(board, (800, 540))
    photo = cv2.copyMakeBorder(body, 160, 160, 160, 160, cv2.BORDER_CONSTANT,
                               value=(212, 212, 212))
    for start, stop in [(136, 198), (662, 724)]:
        photo[start:stop, 160+left:160+right] = 10
    registered = analyse_golden(photo, main.CAMERA, 40, 27)
    assert np.allclose(registered.board_px, (800, 540), atol=2)
    assert np.allclose(registered.corners_px, [[159.5, 159.5], [959.5, 159.5],
                                               [959.5, 699.5], [159.5, 699.5]], atol=2)
    incoming = analyse_golden(np.rot90(photo), main.CAMERA, allow_turns=True,
                              design_aspect=40/27)
    assert not incoming.measured
    assert np.allclose(incoming.board_px, (540, 800), atol=2)
    automatic = analyse_golden(photo, main.CAMERA)
    assert automatic.board_px == registered.board_px
    # With two plausible edges a matching design can select the other
    # observed outline. It must still retain the native pixel dimensions.
    other = analyse_golden(photo, main.CAMERA, allow_turns=True, design_aspect=40/29.5)
    assert np.allclose(other.board_px, (800, 588), atol=2)
    assert any("Several edges" in warning for warning in other.warnings)
    with pytest.raises(GoldenImageError) as exc:
        analyse_golden(photo, main.CAMERA, 40, 34)
    assert exc.value.code == "size_mismatch"


def test_dimensions_cannot_override_a_clear_outline(board):
    with pytest.raises(GoldenImageError) as exc:
        analyse_golden(frame(board), main.CAMERA, 18, 12.5)
    assert exc.value.code == "size_mismatch"


def test_calibration_from_folder_requires_distinct_views(tmp_path):
    pattern = np.indices((7, 10)).sum(axis=0) % 2
    target = np.kron(pattern * 255, np.ones((64, 64))).astype(np.uint8)
    k = np.float64([[800, 0, 400], [0, 800, 300], [0, 0, 1]])
    world = np.float32([[-50, -35, 0], [50, -35, 0], [50, 35, 0], [-50, 35, 0]])
    pixels = np.float32([[0, 0], [639, 0], [639, 447], [0, 447]])
    poses = [(0, 0), (.4, 0), (-.4, 0), (0, .4), (0, -.4), (.2, .3), (-.2, -.3), (.3, -.3)]
    for index, (a, b) in enumerate(poses):
        projected, _ = cv2.projectPoints(world, np.float64([a, b, 0]),
                                         np.float64([0, 0, 200]), k, None)
        transform = cv2.getPerspectiveTransform(pixels, projected)
        view = cv2.warpPerspective(target, transform, (800, 600), borderValue=180)
        assert cv2.imwrite(str(tmp_path / f"{index}.png"), view)
    output = tmp_path / "camera.yaml"
    flat = str(tmp_path / "0.png")
    args = ["--pattern", "9x6", "--square-mm", "10", "--scale-frame", flat, "--output", str(output)]
    assert calibration.main([str(tmp_path), *args]) == 0
    profile = calibration.load_calibration(output)
    assert profile.frames_used == len(poses)
    assert profile.mm_per_px == pytest.approx(.25, abs=.005)
    saved = output.read_bytes()
    with pytest.raises(SystemExit):
        calibration.main([flat] * 4 + args)
    assert output.read_bytes() == saved


def test_similar_coloured_textured_belt(board):
    noise = np.random.default_rng(6).normal(0, 50, (740, 1040, 1))
    photo = np.clip(noise + [40, 110, 42], 0, 255).astype(np.uint8)
    with pytest.raises(GoldenImageError):
        analyse_golden(photo, main.CAMERA)
    photo[130:610, 160:880] = board
    result = analyse_golden(photo, main.CAMERA, 18, 12)
    assert result.located_by == "detected"
    assert np.allclose(result.board_px, [720, 480], atol=5)


def test_calibrated_upload_corrects_lens_and_preserves_preview_coordinates(board, tmp_path, monkeypatch):
    monkeypatch.setattr(main, "CONFIG_PATH", tmp_path / "machine.yaml")
    k = np.array([[720., 0, 430], [0, 720., 310], [0, 0, 1.]])
    d = np.array([-.20, .02, 0., 0., 0.])
    calibration = CameraCalibration((860, 620), k, d, .25, None, 12)
    save_calibration(calibration, tmp_path / "camera_calibration.yaml")
    grid = np.indices((620, 860), dtype=np.float32)[::-1].transpose(1, 2, 0).copy()
    sampling = cv2.undistortPoints(grid.reshape(-1, 2), k, d, P=k).reshape(grid.shape)
    distorted = cv2.remap(frame(board), sampling, None, cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
    raw = cv2.imencode(".png", distorted)[1].tobytes()
    for allow_turns in (False, True):
        result = main._analyse_image(raw, 18, 12, allow_turns)
        assert result.board_px == (720, 480)
        assert np.mean(cv2.absdiff(result.board_image, board)) < 2
        assert np.allclose(result.corners_px[0], (95, 86), atol=1)
    other = analyse_golden(frame(board), main.CAMERA,
                           calibration=main.replace(calibration, image_size=(800, 600)))
    assert any("skipped" in warning for warning in other.warnings)


def test_local_alignment_needs_coherent_motion(board):
    y, x = np.indices(board.shape[:2], dtype=np.float32)
    capture = cv2.remap(board, x + 1.6*np.sin(2*np.pi*y/480), y, cv2.INTER_LINEAR)
    mask = np.full(x.shape, 255, np.uint8)
    corrected = local_reference(capture, board, mask, 2.5)
    assert cv2.absdiff(corrected, capture).mean() < .75 * cv2.absdiff(board, capture).mean()
    capture = board.copy()
    capture[150:180, 420:450] = 0
    assert np.array_equal(local_reference(capture, board, mask, 2.5), board)


def test_structure_supports_weak_trace_change_and_preserves_reflective_defect():
    ref = np.full((200, 200), 100, np.uint8)
    ref[20:80, 20:80] = 250
    ref[126:138, 20:175] = 125
    capture = ref.copy()
    capture[20:80, 20:80] = 218
    capture[40:56, 43:59] = 25
    capture[126:138, 100:112] = 100
    seeds, weak = structural_evidence(capture, ref, cv2.absdiff(capture, ref), 30, 30, 3)
    assert not seeds[32, 32]
    assert seeds[49, 50]
    assert seeds[126:138, 100:112].any()
    assert np.all(weak[seeds])


def test_merge_respects_physical_gap():
    regions = [dict(box=box, pixels=20, area=16., difference_sum=900, fragments=1)
               for box in ([0, 0, 5, 5], [10, 0, 15, 5], [19, 9, 24, 14])]
    groups = group_regions(regions, 5)
    assert [group["fragments"] for group in groups] == [2, 1]
    assert groups[0]["box"] == [0, 0, 15, 5]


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


def test_low_detail_whole_photo_decisions_and_coordinates(board, local_photo_client, monkeypatch):
    def upload(image):
        return {"file": ("photo.jpg", cv2.imencode(".jpg", frame(image))[1].tobytes(), "image/jpeg")}

    client = local_photo_client
    registered = client.post("/boards/golden", files=upload(board),
                             data={"board_name": "Low detail", "width_mm": 72, "height_mm": 48})
    assert registered.status_code == 201, registered.text[:300]
    board_id = registered.json()["board_id"]
    golden = main.boards[board_id]["golden"]
    assert golden["source_jpeg"] and golden["background_hint"] is not None
    assert not any("px/mm" in w for w in golden["analysis"]["warnings"])

    def inspect(image):
        response = client.post("/inspections/from-photo", data={"board_id": board_id}, files=upload(image))
        assert response.status_code == 200, response.text[:300]
        assert not any("px/mm" in w for w in response.json()["warnings"])
        record = main.inspections[response.json()["inspection_id"]]
        assert record["regions"][1]["px_per_mm"] == pytest.approx(10, abs=.1)
        assert record["regions"][1]["source_jpeg"]
        return record

    clean = inspect(board)
    assert clean["decision"] == "PASS"
    assert not clean.get("unverified_cv_boxes")
    marked = board.copy()
    cv2.rectangle(marked, (320, 225), (365, 255), (240, 240, 240), -1)
    monkeypatch.setattr(main, "ai_inspect", lambda *_: {"defects": [], "model_version": None})
    result = inspect(marked)
    assert result["decision"] == "FAIL"
    assert not result.get("unverified_cv_boxes")
    assert any(np.allclose(c["bbox_mm"], [32, 22.5, 36.5, 25.5], atol=.6)
               for c in result["cv_candidates"])

    # A second pass that cannot confirm any change must not clear the board.
    monkeypatch.setattr("backend.whole_board_cv.confirm_changes", lambda *_: [])
    uncertain = inspect(marked)
    assert uncertain["decision"] == "FAIL"
    assert "second comparison" in uncertain["failure_reason"]
    assert not uncertain["cv_candidates"] and not uncertain["defects"]
    boxes = uncertain["unverified_cv_boxes"]
    assert any(np.allclose(box, [320, 225, 365, 255], atol=6) for box in boxes)
    item = main.persistence.to_item("inspection", uncertain)
    monkeypatch.setattr(main.persistence.dynamodb_client, "get_record", lambda *args, **kwargs: item)
    detail = client.get(f"/inspections/{uncertain['inspection_id']}").json()
    assert detail["unverified_cv_boxes"] == boxes and detail["cv_candidates"] == []
    annotated = main.load_stored_image(uncertain["annotated_images"][0])
    for x, y, _, _ in boxes:
        assert np.array_equal(annotated[y, x], [0, 220, 255])
    message = main.iot_mqtt.link.result_message(uncertain)
    assert message["decision"] == message["tray"] == "FAIL"
    assert message["failure_reason"] == uncertain["failure_reason"]
    monkeypatch.setattr(main, "ai_inspect", lambda *_: {
        "defects": [{"class": "missing_hole", "confidence": .99, "source": "AI",
                     "bbox": [320, 225, 365, 255], "region_no": 1}], "model_version": "test"})
    assert inspect(marked)["decision"] == "FAIL"


def test_lower_resolution_jpeg_uses_capture_scale(board, local_photo_client):
    def upload(image, quality):
        encoded = cv2.imencode(".jpg", image, [cv2.IMWRITE_JPEG_QUALITY, quality])[1]
        return {"file": ("board.jpg", encoded.tobytes(), "image/jpeg")}

    original = frame(board)
    registration = local_photo_client.post(
        "/boards/golden", files=upload(original, 95),
        data={"board_name": "Mixed JPEG", "width_mm": 72, "height_mm": 48})
    assert registration.status_code == 201
    capture = cv2.resize(original, None, fx=.5, fy=.5, interpolation=cv2.INTER_AREA)
    response = local_photo_client.post(
        "/inspections/from-photo", files=upload(capture, 75),
        data={"board_id": registration.json()["board_id"]})
    assert response.status_code == 200
    record = main.inspections[response.json()["inspection_id"]]
    assert record["decision"] == "PASS"
    region = record["regions"][1]
    assert region["native_ppm"] == pytest.approx(5, abs=.1)
    assert region["comparison_ppm"] == region["native_ppm"]
    assert not record["cv_candidates"]


def test_legacy_canonical_golden_matches_original_photo(board, local_photo_client):
    raw = cv2.imencode(".png", frame(board))[1].tobytes()
    files = {"file": ("board.png", raw, "image/png")}
    reg = local_photo_client.post("/boards/golden", files=files,
                                  data={"board_name": "Legacy", "width_mm": 24, "height_mm": 16})
    board_id = reg.json()["board_id"]
    golden = main.boards[board_id]["golden"]
    for key in ("native_ppm", "background_hint", "source_jpeg"):
        golden.pop(key)
    path = main.local_path(golden["board_key"])
    canonical = main.board_at(main._analyse_image(raw, 24, 16, False), main.CAMERA.canonical_px_per_mm)
    path.write_bytes(cv2.imencode(".png", canonical)[1].tobytes())
    result = local_photo_client.post("/inspections/from-photo", files=files, data={"board_id": board_id})
    record = main.inspections[result.json()["inspection_id"]]
    assert record["decision"] == "PASS"
    assert record["regions"][1]["comparison_ppm"] == main.CAMERA.canonical_px_per_mm
