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
from inspection.board_boundary import frame_extent
from inspection.overview_scanner import (
    OverviewError,
    OverviewScanner,
    OverviewSettings,
    assess_sweep,
    build_overview,
    plan_overview,
    sweep_with_retry,
)
from inspection.scan_plan import (
    CameraConfig,
    CameraTravelError,
    camera_targets,
    load_camera_config,
    plan_scan,
)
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
    # The axis's range: x_min_mm .. x_min_mm + x_travel_mm (its length).
    assert plan.min_x_mm == CAMERA.x_min_mm
    assert plan.max_x_mm == pytest.approx(CAMERA.x_min_mm + CAMERA.x_travel_mm)
    assert plan.max_board_width_mm == pytest.approx(
        plan.max_x_mm + CAMERA.fov_width_mm - SETTINGS.end_margin_mm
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

    # Wider boards need at least as many frames (with a wide field of view
    # two sizes may share a count), and the widest more than the narrowest.
    assert counts["D4"] <= counts["D3"] <= counts["golden"]
    assert counts["D4"] < counts["golden"]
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


def too_tall_design():
    """A board 2 mm taller than the camera's field of view."""
    return generate_design(9, 30, CAMERA.fov_height_mm + 2)


def test_board_taller_than_the_view_is_unsupported():
    _, scan, overview = sweep(too_tall_design(), PPM)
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

    _, _, overview = sweep(too_tall_design(), PPM)  # unsupported
    result = identify(overview.boundary, 20, profiles, ID_SETTINGS)
    assert result.result == "UNCERTAIN" and result.board_id is None


def test_identification_thresholds_validated():
    with pytest.raises(ValueError):
        IdentificationSettings.from_config({"identification": {"match_score": 0.3, "unknown_score": 0.5}})


# ------------------------------------------------------------
# Far edge: dark parts, confirmation, the 300 mm regression
# ------------------------------------------------------------

# The camera of the audit (0.045 mm/px: 36 x 57.6 mm), whatever
# config/machine.yaml says, so these numbers stay fixed.
WIDE = CameraConfig(resolution_px=(800, 1280), mm_per_px=0.045)
GREEN, DARK, BELT = (33, 113, 14), (28, 28, 30), (40, 40, 40)


def frame_with_board(end_mm=None, dark_blocks=(), camera=WIDE, top_mm=10, bottom_mm=50):
    """A frame showing solder mask from the left border to end_mm (None:
    on past the right border), with dark parts (x0, x1, y0, y1 mm)."""
    ppm = camera.native_px_per_mm
    frame = np.full((camera.resolution_px[1], camera.resolution_px[0], 3), BELT, np.uint8)
    right = frame.shape[1] if end_mm is None else int(end_mm * ppm)
    frame[int(top_mm * ppm):int(bottom_mm * ppm), :right] = GREEN
    for x0, x1, y0, y1 in dark_blocks:
        frame[int(y0 * ppm):int(y1 * ppm), int(x0 * ppm):int(x1 * ppm)] = DARK
    return frame


def extent(frame, camera=WIDE):
    return frame_extent(frame, camera.native_px_per_mm, SETTINGS.background_bgr,
                        SETTINGS.board_colour_distance, SETTINGS.end_margin_mm)


def test_dark_parts_at_the_frame_border_do_not_end_the_board():
    # ICs against the right border, close to the belt's colour, covering
    # most of the board's height: the board still runs on.
    blocks = [(33, 36, 11, 24), (33.5, 36, 26, 38), (32, 36, 40, 49)]
    found = extent(frame_with_board(None, blocks))
    assert found.board_present and not found.right_edge_visible

    # Dark parts inside the board, away from the border, change nothing.
    inside = extent(frame_with_board(None, [(10, 20, 12, 48)]))
    assert not inside.right_edge_visible


def test_genuine_far_edge_is_visible():
    found = extent(frame_with_board(end_mm=28, dark_blocks=[(24, 28, 11, 30)]))
    assert found.right_edge_visible
    assert found.right_mm == pytest.approx(28, abs=0.2)
    assert found.background_right_mm == pytest.approx(8, abs=0.2)

    # Less background than end_margin_mm before the border: not seen.
    assert not extent(frame_with_board(end_mm=35.6)).right_edge_visible


@pytest.mark.parametrize("offset", [0.0, 3.0])
def test_300_mm_board_is_swept_to_its_far_edge(offset):
    # Regression (audit): at 0 mm overshoot the old sweep stopped after 4
    # frames (72.4 mm), dark ICs at frame 4's border taken for the end.
    board = generate_design(7, 300, 40)
    fixture = FixtureWorld(board, PPM, WIDE, offset_mm=offset, seed=1, noise=0)
    scan = OverviewScanner(WIDE, SETTINGS).run(fixture.capture)

    assert scan.complete, scan.reason
    last = scan.frames[-1]
    assert last.camera_x_mm + WIDE.fov_width_mm >= offset + 300 + SETTINGS.end_margin_mm
    assert len(scan.frames) >= 12

    overview = build_overview([f.image for f in scan.frames],
                              [f.camera_x_mm for f in scan.frames], WIDE, SETTINGS)
    assert overview.boundary.status == "ok"
    assert overview.boundary.width_mm == pytest.approx(300, abs=0.3)
    # The backend's replay of the same frames agrees.
    assert assess_sweep([f.image for f in scan.frames],
                        [f.camera_x_mm for f in scan.frames], WIDE, SETTINGS).complete


def test_short_margin_far_edge_is_confirmed():
    # 53 mm board at the stopper: frame 2 (20.8 mm) shows the edge with
    # only ~3.8 mm of belt after it; one more frame must agree.
    fixture = FixtureWorld(generate_design(7, 53, 40), PPM, WIDE, seed=1, noise=0)
    scan = OverviewScanner(WIDE, SETTINGS).run(fixture.capture)

    assert scan.complete and "confirmed by frame 3" in scan.reason
    assert [f.confirmation for f in scan.frames] == [False, False, True]
    # The confirmation frame keeps the overlap and moves forward.
    assert 0 < scan.frames[2].camera_x_mm - scan.frames[1].camera_x_mm <= SETTINGS_STEP()

    # Without confirmation (confirm_margin_mm = 0) the sweep ends at once.
    quick = OverviewScanner(WIDE, replace(SETTINGS, confirm_margin_mm=0)).run(fixture.capture)
    assert quick.complete and len(quick.frames) == 2
    # The backend, with confirmation on, does not accept the shorter set.
    replay = assess_sweep([f.image for f in quick.frames],
                          [f.camera_x_mm for f in quick.frames], WIDE, SETTINGS)
    assert replay.status == "incomplete" and "confirmed" in replay.reason


def SETTINGS_STEP():
    return plan_overview(WIDE, SETTINGS).step_mm


def test_false_far_edge_is_refuted_by_the_confirmation_frame():
    # A dark band across the board's whole height (a heatsink, a black
    # connector row) ending frame 1: it looks like the board's end with
    # 5 mm of "belt" after it; the confirmation frame shows it runs on.
    board = generate_design(3, 120, 30)
    board[:, int(26 * PPM):int(31 * PPM)] = DARK
    fixture = FixtureWorld(board, PPM, WIDE, seed=1, noise=0)
    scan = OverviewScanner(WIDE, SETTINGS).run(fixture.capture)

    assert scan.complete, scan.reason
    assert scan.frames[1].confirmation
    assert scan.frames[-1].camera_x_mm + WIDE.fov_width_mm >= 120 + SETTINGS.end_margin_mm


# ------------------------------------------------------------
# Positions: closed loop, deviation, overlap, travel
# ------------------------------------------------------------

def reporting(fixture, error_of_frame):
    """capture() whose reported position is off by error_of_frame(n) mm."""
    calls = []

    def capture(x_mm):
        calls.append(x_mm)
        frame, actual = fixture.capture(x_mm)
        return frame, actual + error_of_frame(len(calls))

    return capture


def test_next_target_follows_the_reported_position(designs):
    fixture = FixtureWorld(designs["D1"], PPM, CAMERA, seed=1)
    scan = OverviewScanner(CAMERA, SETTINGS).run(reporting(fixture, lambda n: 0.6))
    step = plan_overview(CAMERA, SETTINGS).step_mm
    first, second = scan.frames[0], scan.frames[1]
    # Recorded for stitching as reported, and stepped from there.
    assert first.camera_x_mm == pytest.approx(first.target_x_mm + 0.6, abs=1e-3)
    if not second.confirmation:
        assert second.target_x_mm == pytest.approx(first.camera_x_mm + step, abs=1e-3)


def test_position_deviation_stops_the_sweep(designs):
    fixture = FixtureWorld(designs["D1"], PPM, CAMERA, seed=1)
    scan = OverviewScanner(CAMERA, SETTINGS).run(
        reporting(fixture, lambda n: 1.5 if n == 2 else 0.0))
    assert scan.status == "position_error" and "frame 2" in scan.reason.lower()
    assert len(scan.frames) == 2


def test_insufficient_overlap_stops_the_sweep(designs):
    # The axis says it went 9 mm further than asked (deviation allowed
    # here): frames 1 and 2 then overlap by only a few per cent.
    settings = replace(SETTINGS, max_position_deviation_mm=20)
    fixture = FixtureWorld(designs["D1"], PPM, CAMERA, seed=1)
    scan = OverviewScanner(CAMERA, settings).run(
        reporting(fixture, lambda n: 9.0 if n == 2 else 0.0))
    assert scan.status == "insufficient_overlap", scan.reason
    assert "cannot be stitched" in scan.reason


def test_reported_position_outside_the_axis_stops_the_sweep(designs):
    # Live, a far-off report is a position_error first; a set of frames
    # replayed by the backend (targets unknown) is checked against the
    # axis's range itself.
    fixture = FixtureWorld(designs["D1"], PPM, CAMERA, seed=1)
    frame = fixture.capture(-5.0)[0]
    replay = assess_sweep([frame], [CAMERA.x_min_mm - 30], CAMERA, SETTINGS)
    assert replay.status == "out_of_travel" and "outside the X axis" in replay.reason
    live = OverviewScanner(CAMERA, SETTINGS).run(reporting(fixture, lambda n: -30.0))
    assert live.status == "position_error"


def test_travel_limits_in_planning():
    # The overview cannot start outside the axis.
    with pytest.raises(OverviewError, match="outside the X axis"):
        plan_overview(WIDE, replace(SETTINGS, start_x_mm=WIDE.x_min_mm - 1))
    with pytest.raises(OverviewError, match="outside the X axis"):
        plan_overview(replace(WIDE, x_min_mm=0.0), SETTINGS)  # start -5, axis from 0

    # Detailed plan: the last frame plus 3 mm overshoot must be on the axis.
    assert WIDE.x_max_mm == pytest.approx(295)
    plan_scan(328, 40, WIDE)
    with pytest.raises(CameraTravelError, match="beyond the X axis"):
        plan_scan(330, 40, WIDE)
    with pytest.raises(CameraTravelError, match="starts at"):
        plan_scan(50, 40, replace(WIDE, x_min_mm=2.0))
    # Targets stay inside: the outward margin is clipped at the limit.
    edge = plan_scan(100, 40, replace(WIDE, x_min_mm=0.0))
    assert min(camera_targets(edge, 0.0, 0.1)) == 0.0
    with pytest.raises(CameraTravelError):
        camera_targets(plan_scan(328, 40, WIDE), 10.0)  # 10 mm offset: off the end


def test_sweep_never_commands_beyond_the_axis():
    camera = replace(CAMERA, x_travel_mm=60)
    _, scan, _ = sweep(generate_design(8, 120, 20), PPM, camera=camera)
    assert scan.status == "incomplete"
    assert max(f.target_x_mm for f in scan.frames) <= camera.x_max_mm + 1e-9
    assert min(f.target_x_mm for f in scan.frames) >= camera.x_min_mm - 1e-9


def test_simulated_camera_refuses_moves_off_the_axis(tmp_path):
    from sim.camera import VirtualCamera
    from sim.design_generator import save_design

    path = save_design(generate_design(1, 30, 18), tmp_path / "b.png")
    camera = VirtualCamera(image_path=path, board_width_mm=30, board_height_mm=18, seed=1)
    camera.prepare_scan(overshoot_mm=0.0)
    camera.capture_at(camera.camera.x_max_mm)  # at the limit: allowed
    with pytest.raises(CameraTravelError):
        camera.capture_at(camera.camera.x_max_mm + 0.5)
    with pytest.raises(CameraTravelError):
        camera.capture_at(camera.camera.x_min_mm - 0.5)


# ------------------------------------------------------------
# Retry: once, never more
# ------------------------------------------------------------

def empty_frame(camera=CAMERA):
    return np.full((camera.resolution_px[1], camera.resolution_px[0], 3), BELT, np.uint8)


def test_one_retry_succeeds(designs):
    fixture = FixtureWorld(designs["D1"], PPM, CAMERA, seed=1)
    scanner = OverviewScanner(CAMERA, SETTINGS)

    def capture(x_mm):
        frame, actual = fixture.capture(x_mm)
        # The first sweep sees nothing (light off, lens covered...).
        return (empty_frame() if scanner.attempt == 1 else frame), actual

    sweeps = sweep_with_retry(scanner, capture)
    assert [s.status for s in sweeps.attempts] == ["no_board", "complete"]
    assert sweeps.complete and sweeps.retries == 1 and sweeps.scan.attempt == 2


def test_two_failed_sweeps_stop_without_a_third(designs):
    fixture = FixtureWorld(designs["D1"], PPM, CAMERA, seed=1)
    scanner = OverviewScanner(CAMERA, SETTINGS)
    sweeps = sweep_with_retry(scanner, lambda x: (empty_frame(), fixture.capture(x)[1]))
    assert len(sweeps.attempts) == SETTINGS.max_attempts == 2
    assert not sweeps.complete and sweeps.scan.status == "no_board"

    single = sweep_with_retry(OverviewScanner(CAMERA, replace(SETTINGS, max_attempts=1)),
                              lambda x: (empty_frame(), x))
    assert len(single.attempts) == 1
    with pytest.raises(ValueError):
        replace(SETTINGS, max_attempts=0)


def test_incomplete_frame_sets_are_not_complete(designs):
    # The backend's replay: the first frames of a sweep that had not
    # yet reached the far edge, or frames with no board, never pass.
    fixture = FixtureWorld(generate_design(7, 70, 20), PPM, CAMERA, seed=1)
    scan = OverviewScanner(CAMERA, SETTINGS).run(fixture.capture)
    assert scan.complete
    images = [f.image for f in scan.frames]
    xs = [f.camera_x_mm for f in scan.frames]
    assert assess_sweep(images[:2], xs[:2], CAMERA, SETTINGS).status == "incomplete"
    assert assess_sweep([empty_frame()], [-5.0], CAMERA, SETTINGS).status == "incomplete"
    assert assess_sweep(images, xs, CAMERA, SETTINGS).complete
