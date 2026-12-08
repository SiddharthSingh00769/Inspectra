"""
Preliminary overview sweep for unknown boards (identification stage A).

The detailed scan plan (inspection/scan_plan.py) needs the board's size.
An unknown board has none yet, so this sweep finds it first, with the
same camera and X axis:

1. Start at overview.start_x_mm (a little before the stopper, machine
   X = 0, so the board's leading edge is inside the first frame). It
   must lie in the axis's range camera.x_min_mm .. x_min_mm +
   x_travel_mm.
2. Capture, check where the board is in the frame (board_boundary.
   frame_extent, judged over the board's whole height), and move on by
   a safe step from the position the axis REPORTED (closed loop):
   overview.step_mm, at most camera.max_step_mm, which keeps
   camera.min_overlap even when two frames are each off by
   max_position_error_mm. Every frame is checked: reported position
   within overview.max_position_deviation_mm of the target, inside the
   axis's range, and overlapping the previous frame by at least
   camera.min_overlap; otherwise the sweep stops with that reason.
3. Stop when a frame shows the board's far edge with background after
   it over the board's whole height. When that background is shorter
   than overview.confirm_margin_mm, one more frame, with the claimed
   edge well inside it, must show the edge at the same place first.
   Otherwise report why the sweep could not finish.

The number of frames follows from the board: nothing is hard-coded.
build_overview() then stitches the frames by their reported camera
positions (refined on image content) and measures the board.

sweep_with_retry() runs a failed sweep once more (overview.max_attempts
= 2): a board that still fails is for the operator, never identified.
assess_sweep() replays the same rules over frames received by the
backend, so the backend does not rely on the machine's own verdict.

Hardware boundary: the sweep only needs a capture(x_mm) function that
moves the camera, takes a frame and returns it with the position the
axis reports. The simulator's position is simulated (sim/camera.py:
target +/- camera.x_repeatability_mm); on the machine it must be the
axis's encoder (or step count) reading, from the Pi's motion + camera
code, which this module does not implement.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Callable, Optional, Sequence

import numpy as np

from inspection.board_boundary import BoundaryEstimate, estimate_boundary, frame_extent
from inspection.scan_plan import CameraConfig, CameraTravelError
from inspection.stitch import StitchResult, stitch_regions


class OverviewError(ValueError):
    """The overview sweep cannot be planned with this configuration."""


@dataclass(frozen=True)
class OverviewSettings:
    start_x_mm: float = -5.0
    # None: camera.max_step_mm.
    step_mm: Optional[float] = None
    end_margin_mm: float = 1.0
    px_per_mm: float = 20.0
    background_bgr: tuple[int, int, int] = (40, 40, 40)
    board_colour_distance: float = 30.0
    min_boundary_confidence: float = 0.8
    scale_uncertainty: float = 0.005
    # A far edge with less background than this after it in its frame
    # is confirmed by one more frame (0 = never).
    confirm_margin_mm: float = 10.0
    # Largest accepted difference between a frame's target and the
    # position the axis reported for it.
    max_position_deviation_mm: float = 1.0
    # Sweeps per board: 2 = one automatic retry.
    max_attempts: int = 2

    def __post_init__(self):
        if self.max_attempts < 1:
            raise ValueError("overview.max_attempts must be at least 1")
        if self.max_position_deviation_mm <= 0:
            raise ValueError("overview.max_position_deviation_mm must be positive")
        if self.confirm_margin_mm < 0:
            raise ValueError("overview.confirm_margin_mm must be 0 or more")

    @classmethod
    def from_config(cls, config: dict) -> "OverviewSettings":
        section = dict(config.get("overview") or {})
        unknown = set(section) - set(cls.__dataclass_fields__)
        if unknown:
            raise ValueError(f"Unknown overview setting(s): {', '.join(sorted(unknown))}")
        if "background_bgr" in section:
            section["background_bgr"] = tuple(int(v) for v in section["background_bgr"])
        for name in ("start_x_mm", "end_margin_mm", "px_per_mm",
                     "board_colour_distance", "min_boundary_confidence",
                     "scale_uncertainty", "confirm_margin_mm",
                     "max_position_deviation_mm"):
            if name in section:
                section[name] = float(section[name])
        if "max_attempts" in section:
            section["max_attempts"] = int(section["max_attempts"])
        if section.get("step_mm") is not None:
            section["step_mm"] = float(section["step_mm"])
        return cls(**section)


@dataclass(frozen=True)
class OverviewPlan:
    """Where the sweep may move: start, step and the axis's range."""

    start_x_mm: float
    step_mm: float
    min_x_mm: float
    max_x_mm: float
    # Upper bound on frames (the sweep normally stops much earlier).
    max_frames: int
    fov_width_mm: float
    fov_height_mm: float
    # Longest board this sweep can measure (its far edge plus the end
    # margin must be in a frame at max_x_mm).
    max_board_width_mm: float

    def to_dict(self) -> dict:
        return {k: round(v, 3) if isinstance(v, float) else v
                for k, v in self.__dict__.items()}


def plan_overview(camera: CameraConfig, settings: OverviewSettings) -> OverviewPlan:
    """The sweep's limits from the camera calibration and the axis's range."""

    step = camera.max_step_mm if settings.step_mm is None else settings.step_mm

    if step <= 0:
        raise OverviewError("overview.step_mm must be positive")

    if step > camera.max_step_mm + 1e-9:
        raise OverviewError(
            f"overview.step_mm {step:g} mm is larger than the safe step "
            f"{camera.max_step_mm:.2f} mm (FOV {camera.fov_width_mm:.2f} mm x "
            f"(1 - {camera.min_overlap:g}) - {camera.max_position_error_mm:g} mm "
            "position error): neighbouring frames could fail to overlap"
        )

    try:
        camera.check_travel(settings.start_x_mm, "overview.start_x_mm")
    except CameraTravelError as exc:
        raise OverviewError(str(exc)) from exc

    max_x = float(camera.x_max_mm)
    # Confirmation frames add at most one frame per claimed edge; the
    # bound is generous so a frame number never runs out mid-sweep.
    frames = 2 * (math.ceil((max_x - settings.start_x_mm) / step - 1e-9) + 1)

    return OverviewPlan(
        start_x_mm=settings.start_x_mm,
        step_mm=step,
        min_x_mm=float(camera.x_min_mm),
        max_x_mm=max_x,
        max_frames=frames,
        fov_width_mm=camera.fov_width_mm,
        fov_height_mm=camera.fov_height_mm,
        max_board_width_mm=max_x + camera.fov_width_mm - settings.end_margin_mm,
    )


@dataclass
class OverviewFrame:
    frame_no: int
    target_x_mm: float
    # Position the axis reported, machine mm: simulated in the
    # simulator, the encoder's reading on the machine.
    camera_x_mm: float
    image: np.ndarray = field(repr=False)
    board_present: bool = False
    left_edge_visible: bool = False
    right_edge_visible: bool = False
    # Taken to confirm a far edge seen in the previous frame.
    confirmation: bool = False


# Every status but "complete" is a failed sweep: never identified.
SWEEP_STATUSES = (
    "complete", "no_board", "starts_before_scan", "incomplete",
    "insufficient_overlap", "position_error", "out_of_travel",
)


@dataclass
class OverviewScan:
    """
    status: "complete"             the board's far edge was imaged (and
                                   confirmed when its margin was short);
            "no_board"             the whole travel showed no board;
            "starts_before_scan"   the board was already cut off at the
                                   first frame's left edge;
            "incomplete"           the axis's end was reached before the
                                   board's far edge (board too long), the
                                   frames disagree, or the frames end
                                   before the far edge (assess_sweep);
            "insufficient_overlap" a frame overlaps the previous one by
                                   less than camera.min_overlap;
            "position_error"       the axis reported a position too far
                                   from its target;
            "out_of_travel"        a reported position is outside the
                                   axis's range.
    """

    status: str
    reason: str
    frames: list[OverviewFrame]
    plan: OverviewPlan
    attempt: int = 1

    @property
    def complete(self) -> bool:
        return self.status == "complete"


# capture(target_x_mm) -> (frame, reported camera x in machine mm)
CaptureFn = Callable[[float], tuple[np.ndarray, float]]


class OverviewScanner:

    def __init__(self, camera: CameraConfig, settings: OverviewSettings):
        self.camera = camera
        self.settings = settings
        self.plan = plan_overview(camera, settings)
        self.attempt = 1

    def run(self, capture: CaptureFn) -> OverviewScan:
        """One sweep, until the board's far edge is seen or it fails."""

        x = self.begin()
        while x is not None:
            image, actual_x = capture(x)
            x = self.record(image, actual_x)
        return self.result

    # Step by step, for a controller that animates the moves (the
    # simulator) or captures asynchronously: begin() gives the first
    # target; record() takes the frame taken there and gives the next
    # target, or None when the sweep is over (see result).

    def begin(self) -> float:
        self.frames: list[OverviewFrame] = []
        self._board_seen = False
        # Machine x of a far edge awaiting its confirmation frame.
        self._claimed_edge: Optional[float] = None
        self._x = self.plan.start_x_mm
        self.result: Optional[OverviewScan] = None
        return self._x

    def record(self, image: np.ndarray, actual_x: float,
               check_target: bool = True) -> Optional[float]:
        """
        Takes the frame captured for the current target and the position
        the axis reported; returns the next target, or None when the
        sweep is over. check_target=False (assess_sweep) skips the
        target deviation check, for frames whose targets are unknown.
        """

        plan, settings, camera = self.plan, self.settings, self.camera
        frames = self.frames
        target = self._x
        actual_x = float(actual_x)
        confirming = self._claimed_edge is not None

        # A frame may come at another resolution than the sensor's
        # (e.g. downscaled for upload): it always spans the FOV.
        ppm = image.shape[1] / plan.fov_width_mm
        extent = frame_extent(
            image, ppm, settings.background_bgr,
            settings.board_colour_distance, settings.end_margin_mm,
        )
        frames.append(OverviewFrame(
            frame_no=len(frames) + 1,
            target_x_mm=round(target, 3),
            camera_x_mm=round(actual_x, 3),
            image=image,
            board_present=extent.board_present,
            left_edge_visible=extent.left_edge_visible,
            right_edge_visible=extent.right_edge_visible,
            confirmation=confirming,
        ))
        n = len(frames)

        def finish(status: str, reason: str) -> None:
            self.result = OverviewScan(status, reason, frames, plan, self.attempt)
            return None

        # The frame is only usable where the axis says it was taken.
        if check_target and abs(actual_x - target) > settings.max_position_deviation_mm:
            return finish(
                "position_error",
                f"Frame {n}: the axis reported {actual_x:.3f} mm for a target of "
                f"{target:.3f} mm ({abs(actual_x - target):.2f} mm off, at most "
                f"{settings.max_position_deviation_mm:g} mm allowed)",
            )
        try:
            camera.check_travel(actual_x, f"Frame {n}'s reported position",
                                tolerance_mm=settings.max_position_deviation_mm)
        except CameraTravelError as exc:
            return finish("out_of_travel", str(exc))
        if n > 1:
            previous = frames[-2].camera_x_mm
            overlap = (previous + plan.fov_width_mm - actual_x) / plan.fov_width_mm
            if overlap < camera.min_overlap - 1e-9:
                return finish(
                    "insufficient_overlap",
                    f"Frames {n - 1} and {n} (at {previous:.3f} and {actual_x:.3f} mm) "
                    f"overlap by {max(overlap, 0):.0%}, less than "
                    f"{camera.min_overlap:.0%}: they cannot be stitched",
                )

        if extent.board_present:
            if not self._board_seen and n == 1 and not extent.left_edge_visible:
                return finish(
                    "starts_before_scan",
                    "The board is already cut off at the first frame's left "
                    f"edge (x = {actual_x:.2f} mm): it is not against the "
                    "stopper, or overview.start_x_mm is too far forward",
                )
            self._board_seen = True

            if extent.right_edge_visible:
                edge = actual_x + extent.right_mm
                tolerance = settings.end_margin_mm + settings.max_position_deviation_mm
                if confirming and abs(edge - self._claimed_edge) <= tolerance:
                    return finish(
                        "complete",
                        f"Board's far edge found in frame {n - 1} at {edge:.2f} mm "
                        f"and confirmed by frame {n}",
                    )
                short = extent.background_right_mm < settings.confirm_margin_mm
                at_end = target >= plan.max_x_mm - 1e-9
                if not short or at_end:
                    note = " (not confirmed: end of travel)" if short else ""
                    return finish(
                        "complete",
                        f"Board's far edge found in frame {n} at {edge:.2f} mm{note}",
                    )
                # Short background after the edge: one more frame with
                # the claimed edge well inside it (30 % of the frame
                # before it), never beyond one safe step.
                self._claimed_edge = edge
                self._x = min(
                    max(edge - 0.3 * plan.fov_width_mm, actual_x + 0.25 * plan.step_mm),
                    actual_x + plan.step_mm,
                    plan.max_x_mm,
                )
                return self._x

            # The board runs on past this frame: any claimed edge was
            # false (dark parts at a frame border, a gap in the board).
            self._claimed_edge = None

        elif self._board_seen:
            # The previous frame showed the board running on (or ending
            # inside this frame), this one (which overlaps it) shows none.
            return finish(
                "incomplete",
                f"Frame {n} shows no board although frame {n - 1} showed it: "
                "check overlap and lighting",
            )

        if target >= plan.max_x_mm - 1e-9:
            if not self._board_seen:
                return finish(
                    "no_board",
                    f"No board found between {plan.start_x_mm:g} and "
                    f"{plan.max_x_mm + plan.fov_width_mm:.1f} mm",
                )
            return finish(
                "incomplete",
                "The axis's end was reached before the board's far edge: the board is "
                f"longer than this machine supports ({plan.max_board_width_mm:.1f} mm)",
            )

        # Closed loop: from where the axis says it is, not where it was told.
        self._x = min(max(actual_x + plan.step_mm, plan.min_x_mm), plan.max_x_mm)
        return self._x


@dataclass
class SweepAttempts:
    """Every sweep of one board; the last is the one that counts."""

    attempts: list[OverviewScan]

    @property
    def scan(self) -> OverviewScan:
        return self.attempts[-1]

    @property
    def complete(self) -> bool:
        return self.scan.complete

    @property
    def retries(self) -> int:
        return len(self.attempts) - 1


def sweep_with_retry(scanner: OverviewScanner, capture: CaptureFn) -> SweepAttempts:
    """
    Sweeps; a failed sweep is repeated until it completes or
    overview.max_attempts sweeps were made (2: one retry). A board whose
    last sweep failed is for the operator; it must not be identified.
    """

    attempts = []
    for attempt in range(1, scanner.settings.max_attempts + 1):
        scanner.attempt = attempt
        scan = scanner.run(capture)
        attempts.append(scan)
        if scan.complete:
            break
    return SweepAttempts(attempts)


def assess_sweep(images: Sequence[np.ndarray], camera_x_mm: Sequence[float],
                 camera: CameraConfig, settings: OverviewSettings) -> OverviewScan:
    """
    Replays the sweep rules over frames received from a machine, in the
    order they were taken (their targets are not known, so the target
    deviation check is skipped): "complete" only when they show the
    board from its leading edge to a confirmed far edge, every
    neighbour overlapping enough and every position on the axis.
    """

    scanner = OverviewScanner(camera, settings)
    scanner.begin()
    for image, x in zip(images, camera_x_mm):
        scanner._x = float(x)
        if scanner.record(image, x, check_target=False) is None:
            return scanner.result
    if scanner.frames and scanner._claimed_edge is not None:
        reason = ("The frames end before the far edge seen in the last frame "
                  "was confirmed by another frame")
    else:
        reason = "The frames end before the board's far edge"
    return OverviewScan("incomplete", reason, scanner.frames, scanner.plan)


@dataclass
class Overview:
    """Stitched overview of the sweep, and the board measured in it."""

    stitch: Optional[StitchResult]
    boundary: BoundaryEstimate

    def to_dict(self) -> dict:
        return {
            "boundary": self.boundary.to_dict(),
            "stitching": None if self.stitch is None else {
                **self.stitch.quality(),
                "origin_mm": [round(v, 3) for v in self.stitch.origin_mm],
                "px_per_mm": self.stitch.px_per_mm,
                "size_px": list(self.stitch.image.shape[1::-1]),
            },
        }


def build_overview(
    images: list[np.ndarray],
    camera_x_mm: list[float],
    camera: CameraConfig,
    settings: OverviewSettings,
    position_uncertainty_mm: float = 0.1,
) -> Overview:
    """
    Stitches overview frames (each spanning the camera's full field of
    view) at their reported positions, refined on image content, and
    measures the board. y = 0 is the frames' top edge.
    """

    if not images:
        return Overview(None, BoundaryEstimate("not_found", ["No overview frames"]))

    order = np.argsort(camera_x_mm)
    images = [images[i] for i in order]
    positions = [float(camera_x_mm[i]) for i in order]

    stitched = stitch_regions(
        images=images,
        scan_x_mm=positions,
        px_per_mm=[image.shape[1] / camera.fov_width_mm for image in images],
        canonical_px_per_mm=settings.px_per_mm,
        max_correction_mm=camera.max_position_error_mm,
        refine=True,
        min_overlap=camera.min_overlap,
    )

    boundary = estimate_boundary(
        stitched.image,
        stitched.px_per_mm,
        stitched.origin_mm,
        settings.background_bgr,
        settings.board_colour_distance,
        settings.min_boundary_confidence,
        settings.scale_uncertainty,
        position_uncertainty_mm=position_uncertainty_mm,
        coverage=stitched.coverage,
        stitch_status=stitched.status,
    )

    if boundary.status in ("incomplete", "not_found"):
        boundary.reasons.append(
            "If the sweep did reach the board's edges, the board may not "
            "contrast enough with the fixture (lighting, shadows, board colour)"
        )

    if stitched.status == "failed":
        boundary.status = "low_confidence" if boundary.measured else boundary.status
        boundary.reasons.append(
            "Neighbouring overview frames do not overlap enough "
            f"(minimum {camera.min_overlap:.0%}): retake the sweep"
        )
        boundary.confidence = 0.0

    return Overview(stitched, boundary)
