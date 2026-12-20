"""Local comparison regressions. No stored boards or cloud services."""
import cv2
import numpy as np
import pytest
from fastapi.testclient import TestClient

from backend import opencv_lab as lab
from backend.lab_tiles import TileComparison, scale_settings
from inspection.defect_detection import detect_defects
from inspection.golden_reference import GoldenImageError, analyse_golden
from backend.whole_board_cv import review_message
from inspection.local_comparison import _ssim_loss


def board(changed=False):
    photo = np.full((600, 800, 3), 230, np.uint8)
    cv2.rectangle(photo, (100, 100), (700, 500), (20, 55, 20), -1)
    rng = np.random.default_rng(11)
    for x, y in rng.integers((120, 120), (680, 480), (250, 2)):
        cv2.circle(photo, (int(x), int(y)), 6, (180, 185, 175), 2)
    if changed:
        cv2.rectangle(photo, (360, 280), (400, 315), (245, 245, 245), -1)
    return cv2.imencode(".png", photo)[1].tobytes()


def test_comparison_and_visible_change():
    reference = board()
    options = lab.Options(width=24, height=16)
    same = lab.compare(reference, reference, options)
    assert same["status"] == "No differences found", same["message"]
    assert same["metrics"]["Changed pixels"] == "0.000%"
    assert len(same["stages"]) == 8
    changed = lab.compare(reference, board(True), options)
    assert changed["status"] == "Differences found", changed["message"]
    assert changed["metrics"]["Candidates"] > 0
    baseline = lab.compare(reference, board(True), options.model_copy(update={"enhanced": False}))
    assert baseline["metrics"]["Candidates"] == changed["metrics"]["Candidates"]
    assert baseline["metrics"]["Threshold"] == changed["metrics"]["Threshold"]
    assert baseline["stages"][6]["images"] == changed["stages"][6]["images"]
    assert "Matched detail" in [s["name"] for s in changed["stages"]]


def test_low_detail_warns_for_photos_but_low_level_default_stays_strict():
    image = board()
    options = lab.Options(width=36, height=24)
    trial = lab.compare(image, image, options)
    assert sum("below the recommended" in w for w in trial["warnings"]) == 2
    assert 16 < float(trial["metrics"]["Scale"].split()[0]) < 17
    assert trial["status"] == "No differences found", trial["message"]
    with pytest.raises(GoldenImageError) as exc:
        analyse_golden(lab.decode(image, 0), lab.camera, 36, 24)
    assert exc.value.code == "low_resolution"


@pytest.mark.parametrize("resolution", [0, 640, 800, 1024, 1600, 2048])
def test_all_resolutions_use_same_cropping_and_adaptive_review(resolution, monkeypatch):
    original_limit = lab.colour_limit
    calls = []

    def observe(region, processed, baseline):
        calls.append(original_limit(region, processed, baseline))
        return calls[-1]

    monkeypatch.setattr(lab, "colour_limit", observe)
    image = board()
    trial = lab.compare(image, image, lab.Options(width=36, height=24, resolution=resolution))
    assert trial["status"] == "No differences found", trial["message"]
    assert calls == [lab.settings.max_reference_residual]
    for stage in trial["stages"][:3]:
        assert stage["images"][0] == stage["images"][1]
    assert str(min(resolution or 800, 800)) in trial["stages"][0]["labels"][0]
    assert trial["metrics"]["Changed pixels"] == "0.000%"
    assert trial["metrics"]["Similarity (SSIM)"] == "1.0000"


def test_secondary_check_keeps_added_and_missing_marks_and_ignores_shift():
    a = np.full((100, 100, 3), 200, np.uint8)
    a[:, :20] = 30
    b = a.copy()
    b[:, :21] = 30
    a[35:41, 50:56] = 30
    b[60:80, 70:72] = 30
    mask = cv2.absdiff(a, b)[:, :, 0]
    boxes = [{"bbox_px": box} for box in [(20, 0, 21, 100), (50, 35, 56, 41), (70, 60, 72, 80)]]
    kept = TileComparison().persistent_changes(a, b, (5, 5), 5, mask, boxes, scale_settings(lab.settings, .125))
    assert kept == boxes[1:]
    assert len(boxes) == 3


def test_invalid_uploads():
    client = TestClient(lab.app)
    def send(split):
        return client.post("/compare", params={"split": split, "options": "{}"},
                           content=b"badbad", headers={"Content-Type": "application/octet-stream"})
    assert send(0).status_code == 422
    assert send(3).json()["status"] == "Stopped"


def test_review_explains_residual_separately_from_lighting_failure():
    region = dict(defects=[{}], lighting_matched=True, reference_residual=[8, 8, 9])
    message = review_message(region, "unreliable", 6)
    assert "9 (limit 6)" in message
    assert "same lighting" in message
    assert "outside" in review_message(dict(region, lighting_matched=False), "unreliable", 6)
    assert review_message(dict(region, defects=[]), "unreliable", 6) == "unreliable"


def test_adaptive_colour_limit_excludes_defects_and_caps_noise():
    image = np.full((160, 160, 3), 120, np.uint8)
    mask = np.full(image.shape[:2], 255, np.uint8)
    changed = np.zeros_like(mask)
    region = dict(lighting_matched=True, threshold_image=changed)
    frames = dict(left=image, right=image.copy(), mask=mask)
    assert lab.colour_limit(region, frames, 6) == 6
    noise = np.random.default_rng(42).normal(0, 3, image.shape).round()
    frames["right"] = (image + noise).astype(np.uint8)
    assert lab.colour_limit(region, frames, 6) == 9
    changed[70:85, 70:85] = 255
    frames["right"][changed > 0] = 0
    assert lab.colour_limit(region, frames, 6) == 9
    frames["right"] = (image + 4 * noise).astype(np.uint8)
    assert lab.colour_limit(region, frames, 6) == 12
    assert lab.colour_limit(dict(region, lighting_matched=False), frames, 6) == 6
    frames["right"][:40, :40] += 20
    assert lab.colour_limit(region, frames, 6) == 6
    frames["right"] = (image + noise).astype(np.uint8)
    changed[:50] = 255
    assert lab.colour_limit(region, frames, 6) == 6


def test_oversized_design_warns_and_detects_change():
    image = board()
    options = lab.Options(width=150, height=100)
    trial = lab.compare(image, board(True), options)
    assert any("below the recommended" in w for w in trial["warnings"])
    assert trial["metrics"]["Scale"].startswith("4.0")
    assert trial["metrics"]["Candidates"] > 0
    adjusted = scale_settings(lab.settings, .1)
    assert adjusted.min_difference == lab.settings.min_difference
    assert np.isclose(adjusted.min_blob_area, lab.settings.min_blob_area * .1**2)
    assert adjusted.group_distance_mm == lab.settings.group_distance_mm


def test_tiles_match_full_frame_at_seams_and_partial_edges():
    # Odd dimensions expose any shift in the half-scale structural grid.
    rng = np.random.default_rng(8)
    reference = np.full((481, 647, 3), 60, np.uint8)
    for x, y in rng.integers((5, 5), (640, 475), (350, 2)):
        cv2.circle(reference, (int(x), int(y)), 3, (175, 190, 215), -1)
    capture = reference.copy()
    for x, y in [(128, 128), (256, 205), (415, 384), (635, 460)]:
        cv2.rectangle(capture, (x-6, y-6), (x+6, y+6), (255, 255, 255), -1)
    tiles = TileComparison(size=128)
    args = dict(inspection_image=capture, reference_image=reference, image_px_per_mm=40,
                settings=lab.settings)
    direct = detect_defects(**args)
    tiled = detect_defects(**args, comparison=tiles)
    assert len(direct.defects) == 4
    assert direct.defects == tiled.defects
    assert direct.otsu_threshold == tiled.otsu_threshold
    np.testing.assert_array_equal(tiled.difference_image, direct.difference_image)
    np.testing.assert_array_equal(tiled.threshold_image, direct.threshold_image)
    a, b = capture[:, :, 0], reference[:, :, 0]
    mask = np.full(a.shape, 255, np.uint8)
    mask[:23] = 0
    expected = 1 - cv2.mean(_ssim_loss(a, b), mask=mask)[0]
    assert abs(tiles.similarity(a, b, mask) - expected) < 1e-6
