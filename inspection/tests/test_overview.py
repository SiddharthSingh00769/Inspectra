"""
Identification stage: overview sweep, board measurement, overview
stitching and design identification, on synthetic boards whose true
size and identity are known only to the test.
"""

from dataclasses import replace
from pathlib import Path

import cv2
import numpy as np
import pytest

from inspection.board_identifier import DesignProfile, IdentificationSettings, identify
from inspection.overview_scanner import (
    OverviewError,
    OverviewScanner,
    OverviewSettings,
    build_overview,
    plan_overview,
)
from inspection.scan_plan import load_camera_config
from inspection.stitch import stitch_regions
from inspection.tests.overview_world import FixtureWorld
from sim.design_generator import generate_design, similar_design

ROOT = Path(__file__).resolve().parents[2]
CAMERA = load_camera_config()
SETTINGS = OverviewSettings()
ID_SETTINGS = IdentificationSettings()
PPM = 32.0  # generated designs


@pytest.fixture(scope="module")
def golden():
    return cv2.imread(str(ROOT / "data" / "golden_board.png")), 1741 / 53


@pytest.fixture(scope="module")
def designs():
    return {
        "D1": generate_design(1, 40, 20),
        "D2": generate_design(2, 40, 20),  # same size as D1
        "D3": generate_design(3, 25, 15),
        "D4": generate_design(4, 12, 9),   # smaller than one frame
        "D5": generate_design(5, 30, 18, fiducials=False),
    }


def sweep(board, ppm, camera=CAMERA, settings=SETTINGS, **world):
    world.setdefault("seed", 1)
    fixture = FixtureWorld(board, ppm, camera, **world)
    scan = OverviewScanner(camera, settings).run(fixture.capture)
    overview = build_overview(
        [f.image for f in scan.frames], [f.camera_x_mm for f in scan.frames],
        camera, settings,
    )
    return fixture, scan, overview


def size_error(fixture, boundary):
    return (
        abs(boundary.width_mm - fixture.board_width_mm),
        abs(boundary.height_mm - fixture.board_height_mm),
    )


# ------------------------------------------------------------
# Planning the sweep
# ------------------------------------------------------------

def test_sweep_plan_comes_from_calibration_not_board_size():
    plan = plan_overview(CAMERA, SETTINGS)

    assert plan.step_mm == pytest.approx(CAMERA.max_step_mm)
    assert plan.step_mm < CAMERA.fov_width_mm * (1 - CAMERA.min_overlap)
    assert plan.max_x_mm == CAMERA.x_travel_mm
    assert plan.max_board_width_mm == pytest.approx(
        CAMERA.x_travel_mm + CAMERA.fov_width_mm - SETTINGS.end_margin_mm
    )

    with pytest.raises(OverviewError, match="larger than the safe step"):
        plan_overview(CAMERA, replace(SETTINGS, step_mm=CAMERA.max_step_mm + 1))

    with pytest.raises(ValueError, match="Unknown overview setting"):
        OverviewSettings.from_config({"overview": {"stepmm": 3}})


def test_frame_count_follows_the_board(designs, golden):
    counts = {}
    for name, board, ppm in [("D4", designs["D4"], PPM), ("D3", designs["D3"], PPM),
                             ("golden", *golden)]:
        _, scan, overview = sweep(board, ppm)
        assert scan.complete, scan.reason
        assert overview.boundary.status == "ok", overview.boundary.reasons
        counts[name] = len(scan.frames)

    assert counts["D4"] < counts["D3"] < counts["golden"]
    # The sweep stops at the board's far edge, long before the gantry's end.
    assert counts["golden"] < plan_overview(CAMERA, SETTINGS).max_frames / 4


# ------------------------------------------------------------
# Measuring the board
# ------------------------------------------------------------

@pytest.mark.parametrize("name, skew", [("D4", 0.0), ("D3", 0.8), ("D1", -1.0)])
def test_size_and_position_measured(designs, name, skew):
    fixture, scan, overview = sweep(
        designs[name], PPM, offset_mm=1.8, skew_deg=skew, position_error_mm=0.1
    )
    boundary = overview.boundary

    assert boundary.status == "ok"
    width_error, height_error = size_error(fixture, boundary)
    assert width_error < 0.15 and height_error < 0.15
    # The reported uncertainty covers the error.
    assert width_error < 3 * boundary.width_uncertainty_mm
    assert boundary.angle_deg == pytest.approx(-skew, abs=0.2)
    # Where the board actually lies (placement / overshoot), in machine mm.
    assert boundary.x_start_mm == pytest.approx(
        1.8 - fixture.board_height_mm / 2 * abs(np.sin(np.radians(skew))), abs=0.25
    )


def test_board_nearly_as_tall_as_the_view_still_measured(golden):
    # 27 mm board, 27.5 mm field of view, skewed: corner tips leave the frame.
    fixture, _, overview = sweep(*golden, offset_mm=1.0, skew_deg=0.8)
    boundary = overview.boundary

    assert boundary.measured
    width_error, height_error = size_error(fixture, boundary)
    assert width_error < 0.15 and height_error < 0.15


def test_lighting_and_shadow(designs):
    for lighting, shadow in [((0.85, -20), 1.0), ((1.15, 20), 1.0), ((1.0, 0), 0.7)]:
        fixture, _, overview = sweep(designs["D1"], PPM, lighting=lighting, shadow=shadow)
        assert overview.boundary.status == "ok"
        assert max(size_error(fixture, overview.boundary)) < 0.2


def test_lost_contrast_gives_no_size(golden):
    # Dark board, dark belt, deep shadow: never invent a size.
    _, _, overview = sweep(*golden, lighting=(0.85, -20), shadow=0.6)

    assert overview.boundary.status != "ok"
    assert not overview.boundary.measured or overview.boundary.confidence < SETTINGS.min_boundary_confidence


def test_camera_position_error_is_corrected_by_stitching(designs):
    # The axis reports positions up to 0.8 mm off; the overlaps fix it.
    fixture, scan, overview = sweep(designs["D1"], PPM, report_error_mm=0.8, seed=4)

    assert overview.stitch.status == "ok"
    assert overview.stitch.quality()["verified_joints"] >= 1
    assert max(size_error(fixture, overview.boundary)) < 0.2


# ------------------------------------------------------------
# Sweeps that cannot finish
# ------------------------------------------------------------

def test_board_before_the_first_frame(designs):
    _, scan, _ = sweep(designs["D3"], PPM, offset_mm=-7)
    assert scan.status == "starts_before_scan"


def test_no_board():
    camera = replace(CAMERA, x_travel_mm=30)
    empty = np.full((10, 10, 3), 40, np.uint8)
    _, scan, overview = sweep(empty, PPM, camera=camera)
    assert scan.status == "no_board"
    assert not overview.boundary.measured


def test_board_near_and_beyond_gantry_limit():
    camera = replace(CAMERA, x_travel_mm=60)
    limit = plan_overview(camera, SETTINGS).max_board_width_mm  # 76.2 mm

    fixture, scan, overview = sweep(generate_design(7, limit - 3, 20), PPM, camera=camera)
    assert scan.complete
    assert max(size_error(fixture, overview.boundary)) < 0.2

    _, scan, overview = sweep(generate_design(8, limit + 8, 20), PPM, camera=camera)
    assert scan.status == "incomplete"
    assert "longer than this machine supports" in scan.reason
    assert not overview.boundary.measured


def test_board_taller_than_the_view_is_unsupported():
    _, scan, overview = sweep(generate_design(9, 30, 29), PPM)
    assert overview.boundary.status == "unsupported"
    assert "Y axis" in overview.boundary.reasons[0]
    assert not overview.boundary.measured


def test_insufficient_overlap_fails_stitching(designs):
    fixture = FixtureWorld(designs["D1"], PPM, CAMERA, seed=2)
    step = CAMERA.fov_width_mm * 0.9  # only 10 % overlap
    frames = [fixture.capture(-5 + i * step) for i in range(4)]
    overview = build_overview([f for f, _ in frames], [x for _, x in frames], CAMERA, SETTINGS)

    assert overview.stitch.status == "failed"
    assert overview.boundary.status != "ok"
    assert overview.boundary.confidence == 0


# ------------------------------------------------------------
# Stitching keeps the mm mapping
# ------------------------------------------------------------

def test_stitch_maps_pixels_to_mm(designs):
    fixture = FixtureWorld(designs["D3"], PPM, CAMERA, offset_mm=2.0, seed=3)
    xs = [-3.0, 7.0, 17.0]
    frames = [fixture.capture(x)[0] for x in xs]
    stitched = stitch_regions(
        frames, xs, [CAMERA.native_px_per_mm] * 3, canonical_px_per_mm=20, min_overlap=0.2
    )

    assert stitched.origin_mm[0] == pytest.approx(-3.0)
    assert stitched.to_mm(20 * 5, 0)[0] == pytest.approx(2.0)
    assert stitched.coverage.all()
    assert len(stitched.joints) == 2 and stitched.status == "ok"


# ------------------------------------------------------------
# Identification
# ------------------------------------------------------------

@pytest.fixture(scope="module")
def profiles(designs, golden):
    sizes = {"D1": (40, 20), "D2": (40, 20), "D3": (25, 15), "D4": (12, 9), "D5": (30, 18)}
    registered = [
        DesignProfile.from_image(name, *sizes[name], designs[name], ID_SETTINGS)
        for name in sizes
    ]
    registered.append(DesignProfile.from_image("GOLDEN", 53, 27, golden[0], ID_SETTINGS))
    return registered


@pytest.mark.parametrize("name", ["D1", "D2", "D3", "D4", "D5"])
def test_registered_designs_are_identified(designs, profiles, name):
    # Only the images reach identify(); the name stays with the test.
    _, _, overview = sweep(designs[name], PPM, offset_mm=1.5, skew_deg=0.5,
                           lighting=(1.1, 8), position_error_mm=0.1)
    result = identify(overview.boundary, overview.stitch.px_per_mm, profiles, ID_SETTINGS)

    assert result.result == "MATCH", result.reasons
    assert result.board_id == name
    assert result.confidence >= ID_SETTINGS.match_score


def test_defective_board_still_identified(golden, profiles):
    board = golden[0].copy()
    cv2.circle(board, (500, 400), 25, (20, 140, 20), -1)
    cv2.line(board, (900, 100), (960, 160), (10, 30, 10), 6)
    _, _, overview = sweep(board, golden[1])
    result = identify(overview.boundary, overview.stitch.px_per_mm, profiles, ID_SETTINGS)
    assert result.result == "MATCH" and result.board_id == "GOLDEN"


def test_unregistered_design_is_unknown(profiles):
    _, _, overview = sweep(generate_design(99, 40, 20), PPM)
    result = identify(overview.boundary, overview.stitch.px_per_mm, profiles, ID_SETTINGS)

    assert result.result == "UNKNOWN"
    assert result.board_id is None


def test_look_alike_designs_are_uncertain(designs, profiles):
    twin = DesignProfile.from_image("D1-REV-B", 40, 20, similar_design(designs["D1"], 1), ID_SETTINGS)
    _, _, overview = sweep(designs["D1"], PPM)
    result = identify(overview.boundary, overview.stitch.px_per_mm, profiles + [twin], ID_SETTINGS)

    assert result.result == "UNCERTAIN"
    assert result.board_id is None
    assert "look alike" in result.reasons[0]
    assert {c.board_id for c in result.candidates[:2]} == {"D1", "D1-REV-B"}


def test_rotated_board_is_uncertain(designs, profiles):
    _, _, overview = sweep(cv2.rotate(designs["D3"], cv2.ROTATE_180), PPM)
    result = identify(overview.boundary, overview.stitch.px_per_mm, profiles, ID_SETTINGS)
    assert result.result == "UNCERTAIN" and result.board_id is None
    assert "180" in result.reasons[0]


def test_size_inconsistent_with_registration_goes_to_operator(designs):
    # D3 registered (wrongly) as 28 x 15 mm.
    wrong = DesignProfile.from_image("D3", 28, 15, designs["D3"], ID_SETTINGS)
    _, _, overview = sweep(designs["D3"], PPM)
    result = identify(overview.boundary, overview.stitch.px_per_mm, [wrong], ID_SETTINGS)

    assert result.result == "UNCERTAIN" and result.board_id is None
    assert "size differs" in result.reasons[-1]


def test_nothing_to_compare_or_nothing_measured(designs, profiles):
    _, _, overview = sweep(designs["D1"], PPM)
    assert identify(overview.boundary, 20, [], ID_SETTINGS).result == "UNKNOWN"

    _, _, overview = sweep(generate_design(9, 30, 29), PPM)  # unsupported
    result = identify(overview.boundary, 20, profiles, ID_SETTINGS)
    assert result.result == "UNCERTAIN" and result.board_id is None


def test_identification_thresholds_validated():
    with pytest.raises(ValueError):
        IdentificationSettings.from_config({"identification": {"match_score": 0.3, "unknown_score": 0.5}})
