"""
Alignment, lighting, reference checks and candidate grouping of the CV
comparison (inspection/preprocess.py, inspection/defect_detection.py),
on a synthetic design whose defects are known.
"""

import cv2
import numpy as np
import pytest

from inspection.defect_detection import (
    DetectionSettings,
    detect_defects,
    load_detection_settings,
    match_lighting,
)
from inspection.preprocess import AlignmentError, align, structure_image
from sim.design_generator import MASK, generate_design

PPM = 40.0  # canonical
SETTINGS = load_detection_settings()


@pytest.fixture(scope="module")
def golden():
    board = generate_design(21, 30, 20)  # 32 px/mm
    return cv2.resize(board, (int(30 * PPM), int(20 * PPM)), interpolation=cv2.INTER_CUBIC)


def detect(capture, golden, settings=SETTINGS):
    return detect_defects(capture, golden, PPM, PPM, settings=settings)


def warp(image, matrix):
    return cv2.warpAffine(image, np.float64(matrix), image.shape[1::-1],
                          flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)


# ------------------------------------------------------------ alignment

def test_clean_board_against_itself(golden):
    result = detect(golden.copy(), golden)
    assert result.defects == []
    assert result.lighting_matched is True


@pytest.mark.parametrize("matrix", [
    [[1, 0, 6.0], [0, 1, -4.0]],                                    # translation
    cv2.getRotationMatrix2D((600, 400), 0.8, 1.0),                  # rotation
    [[1.015, 0, -6.0], [0, 0.995, 2.0]],                            # scale per axis
    [[1.0, 0.008, -3.0], [0, 1.0, 0.0]],                            # slight shear
])
def test_alignment_removes_shift_turn_and_scale(golden, matrix):
    # A per-axis scale (photo and golden mapped from their own outlines)
    # left dozens of edge differences with a similarity alignment.
    result = detect(warp(golden, matrix), golden)
    assert result.defects == [], [d["bbox_px"] for d in result.defects]


def test_structure_image_does_not_depend_on_colour_rendering(golden):
    # The same board rendered so that a trace's contrast against the
    # mask reverses in grey: its structure (edges) stays where it was.
    inverted = 255 - golden
    a = structure_image(golden).astype(np.float32)
    b = structure_image(inverted).astype(np.float32)
    assert np.corrcoef(a.ravel(), b.ravel())[0, 1] > 0.95
    assert np.corrcoef(cv2.cvtColor(golden, cv2.COLOR_BGR2GRAY).ravel(),
                       cv2.cvtColor(inverted, cv2.COLOR_BGR2GRAY).ravel())[0, 1] < -0.9


def test_differently_rendered_golden_still_aligns(golden):
    desaturated = cv2.addWeighted(golden, 0.5, np.full_like(golden, (90, 115, 95)), 0.5, 0)
    shifted = warp(golden, [[1, 0, 5.0], [0, 1, 3.0]])
    alignment = align(shifted, desaturated)
    assert alignment.method == "features"
    assert alignment.transform[0, 2] == pytest.approx(-5.0, abs=0.6)
    assert alignment.transform[1, 2] == pytest.approx(-3.0, abs=0.6)


def test_alignment_failure_is_reported(golden):
    other = generate_design(77, 30, 20)
    other = cv2.resize(other, golden.shape[1::-1])
    noise = np.random.default_rng(0).integers(0, 255, golden.shape, dtype=np.uint8)
    with pytest.raises(AlignmentError):
        align(noise, other)


def test_insufficient_overlap_is_not_compared(golden):
    # A capture covering only 70 % of its reference is refused (REVIEW in
    # the backend), not compared over what it has.
    with pytest.raises(AlignmentError, match="covers"):
        detect(golden[:, :int(0.7 * golden.shape[1])].copy(), golden)


def test_background_outside_the_capture_is_not_a_difference(golden):
    # Shifted by 12 px: the strip the capture does not cover is outside
    # the alignment mask, so it is not compared.
    result = detect(warp(golden, [[1, 0, 12.0], [0, 1, 0]]), golden)
    assert result.defects == []


# ------------------------------------------------------------ lighting

def test_lighting_fit_is_exact_on_full_size_regions():
    # A full camera region at 40 px/mm (1440 x 2304 px): the fit in
    # float32 returned a gain of 0.26 for 0.89 and was always rejected.
    rng = np.random.default_rng(1)
    reference = rng.integers(30, 220, (2304, 1440, 3)).astype(np.uint8)
    image = np.clip(reference.astype(np.float32) * 1.2 - 10, 0, 255).astype(np.uint8)
    report = []
    match_lighting(image, reference, np.full(reference.shape[:2], 255, np.uint8), report=report)
    assert [entry["applied"] for entry in report] == [True, True, True]
    assert all(entry["gain"] == pytest.approx(1.2, abs=0.01) for entry in report)


def test_lighting_change_is_not_a_defect(golden):
    brighter = np.clip(golden.astype(np.float32) * 1.15 + 8, 0, 255).astype(np.uint8)
    result = detect(brighter, golden)
    assert result.lighting_matched and result.defects == []
    assert max(result.reference_residual) <= SETTINGS.max_reference_residual


def test_reference_rendered_differently_is_flagged(golden):
    # A desaturated golden: lighting cannot explain it.
    grey = cv2.cvtColor(cv2.cvtColor(golden, cv2.COLOR_BGR2GRAY), cv2.COLOR_GRAY2BGR)
    desaturated = cv2.addWeighted(golden, 0.35, grey, 0.65, 0)
    result = detect(golden.copy(), desaturated)
    assert (result.lighting_matched is False
            or max(result.reference_residual) > SETTINGS.max_reference_residual)


# ------------------------------------------------------------ grouping

def dashed_scratch(image, start, end, dash=14, gap=8, colour=(200, 200, 205)):
    """A scratch broken into dashes (gap px apart)."""
    out = image.copy()
    (x0, y0), (x1, y1) = start, end
    length = int(np.hypot(x1 - x0, y1 - y0))
    for s in range(0, length, dash + gap):
        a = s / length
        b = min(1.0, (s + dash) / length)
        cv2.line(out, (int(x0 + a * (x1 - x0)), int(y0 + a * (y1 - y0))),
                 (int(x0 + b * (x1 - x0)), int(y0 + b * (y1 - y0))), colour, 3)
    return out


def test_one_fragmented_scratch_is_one_candidate(golden):
    damaged = dashed_scratch(golden, (300, 300), (700, 420))
    ungrouped = detect(damaged, golden, SETTINGS.replace(group_distance_mm=0))
    grouped = detect(damaged, golden)
    assert len(ungrouped.defects) > 1                  # the threshold breaks it
    assert len(grouped.defects) == 1                   # one physical scratch
    assert grouped.defects[0]["fragments"] == len(ungrouped.defects)
    assert grouped.defects[0]["bbox_px"][0] <= 302 and grouped.defects[0]["bbox_px"][2] >= 680


def test_separate_defects_stay_separate(golden):
    damaged = golden.copy()
    cv2.circle(damaged, (300, 300), 10, (200, 200, 205), -1)
    cv2.circle(damaged, (300 + int(2 * PPM), 300), 10, (200, 200, 205), -1)   # 2 mm away
    cv2.circle(damaged, (900, 600), 10, (20, 20, 20), -1)
    assert len(detect(damaged, golden).defects) == 3


def test_nearby_defects_just_beyond_the_grouping_distance_stay_separate(golden):
    gap_px = int(SETTINGS.group_distance_mm * PPM)
    damaged = golden.copy()
    cv2.rectangle(damaged, (400, 300), (420, 320), (200, 200, 205), -1)
    cv2.rectangle(damaged, (420 + gap_px + 6, 300), (440 + gap_px + 6, 320), (200, 200, 205), -1)
    assert len(detect(damaged, golden).defects) == 2


def test_small_genuine_defect_survives(golden):
    damaged = golden.copy()
    cv2.circle(damaged, (500, 500), 4, (200, 200, 205), -1)   # 0.2 mm across
    defects = detect(damaged, golden).defects
    assert len(defects) == 1 and defects[0]["fragments"] == 1


def test_defect_with_surrounding_noise_is_one_candidate(golden):
    damaged = golden.copy()
    cv2.circle(damaged, (600, 400), 14, (20, 20, 20), -1)
    rng = np.random.default_rng(3)
    for _ in range(40):  # specks around it, each below the minimum area
        x, y = rng.integers(570, 630), rng.integers(370, 430)
        damaged[y, x] = (200, 200, 205)
    defects = detect(damaged, golden).defects
    assert len(defects) == 1


def test_noise_specks_alone_are_not_a_defect(golden):
    noisy = golden.copy()
    rng = np.random.default_rng(4)
    for _ in range(300):
        x, y = rng.integers(0, golden.shape[1]), rng.integers(0, golden.shape[0])
        noisy[y, x] = (200, 200, 205)
    assert detect(noisy, golden).defects == []
