"""Exercise the production whole-board OpenCV path without AWS or hardware."""
import cv2
import numpy as np
import pytest

from backend import main, photo_processing
from backend.lab_tiles import TileComparison, comparison_scale, scale_settings
from backend.whole_board_cv import compare_grid, inspect_photo_grid
from inspection.golden_reference import resize_board


def pcb():
    image = np.full((320, 480, 3), (42, 100, 54), np.uint8)
    rng = np.random.default_rng(912)
    for x, y in rng.integers([16, 16], [454, 302], (130, 2)):
        cv2.circle(image, (int(x), int(y)), 6, (70, 184, 202), -1)
        cv2.circle(image, (int(x), int(y)), 2, (20, 20, 20), -1)
    image[125:195, 150:320] = (42, 100, 54)
    image[155:162, 165:305] = (70, 184, 202)
    return image


def camera_frame(image, seed, noise, quality):
    grain = np.random.default_rng(seed).normal(0, noise, image.shape)
    frame = np.clip(image + grain, 0, 255).astype(np.uint8)
    encoded = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, quality])[1]
    return cv2.imdecode(encoded, cv2.IMREAD_COLOR)


def test_denoise_reduces_grain_without_erasing_a_thin_trace():
    image = np.full((121, 171, 3), 65, np.uint8)
    image[:, 85:87] = 190
    mask = np.full(image.shape[:2], 255, np.uint8)
    noise = np.random.default_rng(1).normal(0, 7, image.shape)
    noisy = np.clip(image + noise, 0, 255).astype(np.uint8)
    filtered = photo_processing.denoise(noisy, mask)
    assert filtered[:, :80].std() < .75 * noisy[:, :80].std()
    assert filtered[:, 85:87].mean() > 180
    np.testing.assert_array_equal(photo_processing.denoise(image, mask), image)


def test_paired_clahe_increases_contrast_without_creating_differences():
    image = np.full((191, 257, 3), 90, np.uint8)
    image[:, ::4] = 100
    mask = np.full(image.shape[:2], 255, np.uint8)
    left, right = photo_processing.paired_clahe(image, image.copy(), mask)
    np.testing.assert_array_equal(left, right)
    assert left.std() > image.std()
    assert cv2.absdiff(left, image).max() <= 8


def test_local_threshold_penalty_is_bounded_and_ignores_invalid_pixels():
    d = np.zeros((128, 256), np.uint8)
    d[:, 128:] = np.random.default_rng(3).integers(0, 26, (128, 128), dtype=np.uint8)
    d[60:65, 60:65] = d[60:65, 180:185] = 34
    d[90:95, 180:185] = 55
    valid = np.full_like(d, 255)
    signal = photo_processing.noise_adjusted_difference(d, valid, 30)
    assert signal[62, 62] == 34
    assert 24 <= signal[62, 182] < 30
    assert signal[92, 182] >= 45
    valid[:, 128:] = 0
    np.testing.assert_array_equal(photo_processing.noise_adjusted_difference(d, valid, 30), d)


def inspect(reference, capture):
    return inspect_photo_grid(reference, capture, {"source_jpeg": True},
                              {"source_jpeg": True, "comparison_ppm": 10}, 40, main.CV_SETTINGS)


@pytest.mark.parametrize("capture_ppm", [5., 10.])
@pytest.mark.parametrize("change, point_mm", [
    ("clean", None), ("cut", (21.4, 15.8)), ("short", (21.4, 16.8)),
    ("scratch", (19., 13.7)), ("faint", (19., 13.8)), ("hole", (21., 14.)),
])
def test_recompressed_boards_preserve_defect_locations(change, point_mm, capture_ppm):
    original = pcb()
    original[175:182, 165:305] = (70, 184, 202)  # Second parallel trace.
    reference = camera_frame(original, 12, 1, 95)
    if change == "cut":
        original[154:163, 211:218] = (42, 100, 54)
    elif change == "short":
        original[155:182, 211:218] = (70, 184, 202)
    elif change == "scratch":
        original[136:139, 175:220] = (240, 230, 235)
    elif change == "faint":
        original[130:147, 180:215] += 30
    elif change == "hole":
        cv2.circle(original, (210, 140), 5, (0, 0, 0), -1)
    capture = camera_frame(resize_board(original, 48, 32, capture_ppm), 42, 2, 75)
    ppm = comparison_scale(10, capture_ppm, 40, jpeg=True)
    assert ppm == capture_ppm
    result = inspect_photo_grid(
        resize_board(reference, 48, 32, ppm), capture,
        {"source_jpeg": True, "native_ppm": 10},
        {"source_jpeg": True, "comparison_ppm": ppm, "native_ppm": capture_ppm},
        40, main.CV_SETTINGS,
    )
    assert not result["alignment_failures"] and not result["reference_mismatches"]
    decision, _ = main.decide([], result["defects"], [], [])
    if point_mm is None:
        assert decision == "PASS" and not result["defects"]
    else:
        # A failure due to lighting or an unrelated artifact is not a detection.
        x, y = point_mm
        assert decision == "FAIL"
        assert any(x0 <= x < x1 and y0 <= y < y1 for x0, y0, x1, y1 in
                   (defect["bbox_mm"] for defect in result["defects"]))


def test_jpeg_and_focus_run_once_before_first_difference(monkeypatch):
    from backend import lab_refinement

    events = []

    def track(module, name):
        original = getattr(module, name)

        def observe(*args, **kwargs):
            events.append(name)
            return original(*args, **kwargs)

        monkeypatch.setattr(module, name, observe)

    for module in (photo_processing, lab_refinement):
        track(module, "jpeg_cleanup")
        track(module, "match_focus")
    track(TileComparison, "difference")
    reference = pcb()
    capture = reference.copy()
    capture[140:180, 205:235] = 245
    result = inspect_photo_grid(reference, camera_frame(capture, 4, 2, 90), {},
                                {"source_jpeg": True, "comparison_ppm": 10},
                                40, main.CV_SETTINGS)
    assert result["defects"]
    assert events[:3] == ["jpeg_cleanup", "match_focus", "difference"]
    assert events.count("jpeg_cleanup") == events.count("match_focus") == 1


def test_noisy_good_board_reduces_false_candidates_without_mutating_inputs():
    original = pcb()
    ref = camera_frame(original, 12, 3, 90)
    photo = camera_frame(cv2.GaussianBlur(original, (0, 0), .7), 35, 7, 80)
    ref_before, photo_before = ref.copy(), photo.copy()
    baseline, _ = compare_grid(ref, photo, 10, scale_settings(main.CV_SETTINGS, .25),
                               TileComparison())
    result = inspect(ref, photo)
    assert not result["alignment_failures"]
    assert len(result.get("raw_candidates", [])) < len(baseline["defects"])
    assert not result["defects"]
    np.testing.assert_array_equal(ref, ref_before)
    np.testing.assert_array_equal(photo, photo_before)


@pytest.mark.parametrize("change, point", [
    ("cut", (214, 158)), ("faint", (197, 138)), ("scratch", (178, 176)),
])
def test_noise_correction_keeps_real_changes(change, point):
    original = pcb()
    reference = camera_frame(original, 12, 3, 90)
    if change == "cut":
        original[154:163, 211:218] = (42, 100, 54)
    elif change == "faint":
        original[130:147, 180:215] += 30
    else:
        original[175:178, 160:207] = (240, 230, 235)
    photo = camera_frame(cv2.GaussianBlur(original, (0, 0), .7), 35, 7, 80)
    result = inspect(reference, photo)
    assert not result["alignment_failures"]
    x, y = point
    assert any(x0 <= x < x1 and y0 <= y < y1 for x0, y0, x1, y1 in
               (candidate["bbox_px"] for candidate in result["defects"]))
    assert main.decide([], result["defects"], [], result["reference_mismatches"])[0] == "FAIL"
