"""Tests for M3: detection settings, evaluation metrics, thresholds, calibration."""

from pathlib import Path

import cv2
import numpy as np
import pytest

from inspection.calibration import CameraCalibration, calibrate, undistort
from inspection.defect_detection import DetectionSettings, detect_defects
from inspection.evaluation import BACKGROUND, CV_CLASS, MISSED, summarize
from inspection.thresholds import ScoredDetection, suggest_thresholds

ROOT = Path(__file__).resolve().parents[2]


# ------------------------------------------------------------
# Detection
# ------------------------------------------------------------

@pytest.fixture(scope="module")
def board_region():
    """A 15 x 15 mm piece of the golden board at 40 px/mm."""

    golden = cv2.imread(str(ROOT / "data" / "golden_board.png"))
    px_per_mm = golden.shape[1] / 53.0
    piece = golden[: int(15 * px_per_mm), int(10 * px_per_mm): int(25 * px_per_mm)]
    return cv2.resize(piece, (600, 600), interpolation=cv2.INTER_AREA)


def tuned():
    return DetectionSettings(
        colour_difference=True, match_lighting=True, min_blob_area=10
    )


def test_settings_reject_unknown_keys():
    with pytest.raises(ValueError, match="Unknown cv setting"):
        DetectionSettings.from_config({"cv": {"min_diference": 20}})

    assert DetectionSettings.from_config({}) == DetectionSettings()


def test_lighting_change_is_not_a_defect(board_region):
    brighter = np.clip(board_region.astype(np.float32) * 1.12 + 18, 0, 255).astype(np.uint8)

    plain = detect_defects(brighter, board_region, 40.0, settings=DetectionSettings())
    matched = detect_defects(brighter, board_region, 40.0, settings=tuned())

    assert plain.defects, "without lighting matching the change shows up"
    assert matched.defects == []


def test_defect_still_found_under_new_lighting(board_region):
    damaged = board_region.copy()
    cv2.circle(damaged, (300, 300), 7, (20, 140, 20), -1)  # a copper-coloured blob
    damaged = np.clip(damaged.astype(np.float32) * 0.9 - 12, 0, 255).astype(np.uint8)

    result = detect_defects(damaged, board_region, 40.0, settings=tuned())

    assert any(
        x1 <= 300 <= x2 and y1 <= 300 <= y2
        for x1, y1, x2, y2 in (d["bbox_px"] for d in result.defects)
    )


# ------------------------------------------------------------
# Metrics
# ------------------------------------------------------------

def test_summarize_counts_recall_precision_and_confusion():
    boards = [
        {   # one defect found, one missed, one false alarm
            "ground_truth": [
                {"class": "open", "bbox_mm": [1, 1, 2, 2]},
                {"class": "spur", "bbox_mm": [10, 10, 11, 11]},
            ],
            "predictions": [
                {"class": CV_CLASS, "bbox_mm": [1.5, 1.5, 2.5, 2.5]},
                {"class": CV_CLASS, "bbox_mm": [30, 5, 31, 6]},
            ],
        },
        {"ground_truth": [], "predictions": []},  # clean, quiet
    ]

    summary = summarize(boards)
    overall = summary["overall"]

    assert overall["recall_percent"] == 50.0
    assert overall["precision_percent"] == 50.0
    assert overall["board_false_alarm_rate_percent"] == 0.0
    assert summary["recall_by_class"]["open"]["found"] == 1
    assert summary["recall_by_class"]["spur"]["found"] == 0

    matrix = summary["confusion_matrix"]
    cell = {
        (row, column): matrix["counts"][i][j]
        for i, row in enumerate(matrix["rows"])
        for j, column in enumerate(matrix["columns"])
    }
    assert cell[("open", CV_CLASS)] == 1
    assert cell[("spur", MISSED)] == 1
    assert cell[(BACKGROUND, CV_CLASS)] == 1


def test_ai_wrong_class_counts_against_precision():
    boards = [{
        "ground_truth": [{"class": "short", "bbox_mm": [0, 0, 1, 1]}],
        "predictions": [{"class": "spur", "bbox_mm": [0, 0, 1, 1]}],
    }]

    summary = summarize(boards)

    assert summary["recall_by_class"]["short"]["found"] == 0
    assert summary["recall_by_class"]["short"]["wrong_class"] == 1
    assert summary["precision_by_class"]["spur"]["correct"] == 0


# ------------------------------------------------------------
# Threshold calibration
# ------------------------------------------------------------

def test_threshold_suggestion():
    detections = (
        [ScoredDetection(c, True) for c in (0.92, 0.88, 0.81, 0.75, 0.7, 0.62, 0.35)]
        + [ScoredDetection(c, False) for c in (0.55, 0.4, 0.2, 0.1)]
    )

    suggestion = suggest_thresholds(
        detections, target_precision=0.95, target_recall=0.99, min_support=3
    )

    # Above 0.55 every detection is real, so automatic FAIL from there.
    assert 0.55 < suggestion["fail_confidence"] <= 0.62
    # The weakest real defect is 0.35: ignoring anything above that
    # would let it escape.
    assert suggestion["min_confidence"] <= 0.35
    assert suggestion["min_confidence"] <= suggestion["fail_confidence"]


# ------------------------------------------------------------
# Camera calibration
# ------------------------------------------------------------

def _checkerboard(square_px=40, inner=(9, 6), margin=120):
    columns, rows = inner[0] + 1, inner[1] + 1
    image = np.full((rows * square_px + 2 * margin, columns * square_px + 2 * margin), 255, np.uint8)
    for r in range(rows):
        for c in range(columns):
            if (r + c) % 2 == 0:
                y, x = margin + r * square_px, margin + c * square_px
                image[y:y + square_px, x:x + square_px] = 0
    return image


def _distort(ideal, matrix, dist):
    """What a lens with `dist` makes of `ideal` (same size)."""

    height, width = ideal.shape[:2]
    grid = np.stack(np.meshgrid(np.arange(width), np.arange(height)), -1).reshape(-1, 1, 2).astype(np.float32)
    # For each distorted pixel, where it comes from in the ideal image.
    source = cv2.undistortPoints(grid, matrix, dist, P=matrix).reshape(height, width, 2)
    return cv2.remap(ideal, source[..., 0], source[..., 1], cv2.INTER_LINEAR, borderValue=255)


def test_calibration_recovers_distortion_and_scale():
    board = _checkerboard()
    height, width = 800, 1000
    matrix = np.array([[900.0, 0, width / 2], [0, 900.0, height / 2], [0, 0, 1]])
    dist = np.array([-0.18, 0.05, 0, 0, 0])

    frames = []
    for angle, scale, shift in [
        (0, 1.0, (0, 0)), (8, 0.9, (40, -30)), (-10, 0.85, (-60, 20)),
        (15, 0.8, (30, 50)), (-5, 0.95, (-20, -40)), (20, 0.75, (0, 0)),
    ]:
        place = cv2.getRotationMatrix2D((board.shape[1] / 2, board.shape[0] / 2), angle, scale)
        place[:, 2] += [(width - board.shape[1]) / 2 + shift[0], (height - board.shape[0]) / 2 + shift[1]]
        warped = cv2.warpAffine(board, place, (width, height), borderValue=255)
        # A slight tilt so the views are not all parallel to the sensor.
        tilt = np.float32([[0, 0], [width, 0], [width, height], [0, height]])
        skew = tilt + np.float32([[0, 0], [-15, 10], [0, 0], [12, -8]]) * (angle / 10)
        warped = cv2.warpPerspective(warped, cv2.getPerspectiveTransform(tilt, skew), (width, height), borderValue=255)
        frames.append(cv2.cvtColor(_distort(warped, matrix, dist), cv2.COLOR_GRAY2BGR))

    # Flat, square-on frame: 40 px squares of 2 mm -> 0.05 mm/px.
    calibration = calibrate(frames, (9, 6), square_mm=2.0, scale_image=frames[0])

    assert calibration.rms_error_px < 0.5
    assert calibration.dist_coeffs[0] < -0.1  # barrel distortion found
    assert calibration.mm_per_px == pytest.approx(0.05, rel=0.02)

    restored = CameraCalibration.from_dict(calibration.to_dict())
    assert undistort(frames[0], restored).shape == frames[0].shape


# ------------------------------------------------------------
# Scan coverage
# ------------------------------------------------------------

def test_scan_covers_whole_board_despite_overshoot():
    from inspection.scan_plan import camera_targets, load_camera_config, plan_scan

    plan = plan_scan(53, 27, load_camera_config())
    repeatability = 0.1

    for overshoot in (0.0, 1.5, 3.0):
        targets = camera_targets(plan, overshoot, repeatability)
        # Position on the board = target - overshoot +/- repeatability.
        first = targets[0] - overshoot + repeatability
        last = targets[-1] - overshoot - repeatability + plan.regions[-1].width_mm

        assert first <= 1e-9
        assert last >= plan.board_width_mm - 1e-9
        for region, target in zip(plan.regions, targets):
            assert abs(target - overshoot - region.x_mm) <= plan.camera.max_position_error_mm


def test_simulated_scan_has_no_uncovered_strip():
    from sim.camera import VirtualCamera

    camera = VirtualCamera(
        image_path=str(ROOT / "data" / "golden_board.png"),
        board_width_mm=53, board_height_mm=27, seed=3,
    )
    last = camera.plan.regions[-1]

    for _ in range(50):
        camera.prepare_scan()
        assert camera.actual_positions[1] <= 1e-9
        assert camera.actual_positions[last.region_no] + last.width_mm >= 53 - 1e-9
