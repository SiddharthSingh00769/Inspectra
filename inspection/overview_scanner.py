"""
Preliminary overview sweep for unknown boards (identification stage A).

The detailed scan plan (inspection/scan_plan.py) needs the board's size.
An unknown board has none yet, so this sweep finds it first, with the
same camera and X axis:

1. Start at overview.start_x_mm (a little before the stopper, machine
   X = 0, so the board's leading edge is inside the first frame).
2. Capture, check where the board is in the frame (board_boundary.
   frame_extent), and move on by a safe step: camera.max_step_mm, the
   step the detailed plan also uses, which keeps camera.min_overlap
   even when two frames are each off by max_position_error_mm.
3. Stop as soon as a frame shows the board's far edge with background
   after it, or report why the sweep could not finish (no board, board
   starts before the first frame, gantry travel exhausted).

The number of frames follows from the board: nothing is hard-coded.
build_overview() then stitches the frames by their reported camera
positions (refined on image content) and measures the board.

Hardware boundary: the sweep only needs a capture(x_mm) function that
moves the camera, takes a frame and returns it with the position the
axis actually reached. The simulator provides one (sim/camera.py); on
the machine it is the Pi's motion + camera code, which this module does
not implement.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Callable, Optional

import numpy as np

from inspection.board_boundary import BoundaryEstimate, estimate_boundary, frame_extent
from inspection.scan_plan import CameraConfig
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
                     "scale_uncertainty"):
            if name in section:
                section[name] = float(section[name])
        if section.get("step_mm") is not None:
            section["step_mm"] = float(section["step_mm"])
        return cls(**section)


@dataclass(frozen=True)
class OverviewPlan:
    """Where the sweep may move: start, step and the gantry's limit."""

    start_x_mm: float
    step_mm: float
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
    """The sweep's limits from the camera calibration and gantry travel."""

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

    max_x = float(camera.x_travel_mm)
    if max_x < settings.start_x_mm:
        raise OverviewError("camera.x_travel_mm ends before overview.start_x_mm")

    frames = math.ceil((max_x - settings.start_x_mm) / step - 1e-9) + 1

    return OverviewPlan(
        start_x_mm=settings.start_x_mm,
        step_mm=step,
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
    # Position the axis reported (encoder), machine mm.
    camera_x_mm: float
    image: np.ndarray = field(repr=False)
    board_present: bool = False
    left_edge_visible: bool = False
    right_edge_visible: bool = False


@dataclass
class OverviewScan:
    """
    status: "complete"            the board's far edge was imaged;
            "no_board"            the whole travel showed no board;
            "starts_before_scan"  the board was already cut off at the
                                  first frame's left edge;
            "incomplete"          the gantry limit was reached before the
                                  board's far edge (board too long).
    """

    status: str
    reason: str
    frames: list[OverviewFrame]
    plan: OverviewPlan

    @property
    def complete(self) -> bool:
        return self.status == "complete"


# capture(target_x_mm) -> (frame, actual camera x in machine mm)
CaptureFn = Callable[[float], tuple[np.ndarray, float]]


class OverviewScanner:

    def __init__(self, camera: CameraConfig, settings: OverviewSettings):
        self.camera = camera
        self.settings = settings
        self.plan = plan_overview(camera, settings)

    def run(self, capture: CaptureFn) -> OverviewScan:
        """Sweeps until the board's far edge is seen or travel runs out."""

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
        self._x = self.plan.start_x_mm
        self.result: Optional[OverviewScan] = None
        return self._x

    def record(self, image: np.ndarray, actual_x: float) -> Optional[float]:

        plan, settings = self.plan, self.settings
        frames = self.frames
        x = self._x

        # A frame may come at another resolution than the sensor's
        # (e.g. downscaled for upload): it always spans the FOV.
        ppm = image.shape[1] / plan.fov_width_mm
        extent = frame_extent(
            image, ppm, settings.background_bgr,
            settings.board_colour_distance, settings.end_margin_mm,
        )
        frames.append(OverviewFrame(
            frame_no=len(frames) + 1,
            target_x_mm=round(x, 3),
            camera_x_mm=round(float(actual_x), 3),
            image=image,
            board_present=extent.board_present,
            left_edge_visible=extent.left_edge_visible,
            right_edge_visible=extent.right_edge_visible,
        ))

        def finish(status: str, reason: str) -> None:
            self.result = OverviewScan(status, reason, frames, plan)
            return None

        if extent.board_present:
            if not self._board_seen and len(frames) == 1 and not extent.left_edge_visible:
                return finish(
                    "starts_before_scan",
                    "The board is already cut off at the first frame's left "
                    f"edge (x = {actual_x:.2f} mm): it is not against the "
                    "stopper, or overview.start_x_mm is too far forward",
                )
            self._board_seen = True
            if extent.right_edge_visible:
                return finish("complete", f"Board's far edge found in frame {len(frames)}")
        elif self._board_seen:
            # The previous frame showed the board running on, this one
            # (which overlaps it) shows none: the frames disagree.
            return finish(
                "incomplete",
                f"Frame {len(frames)} shows no board although frame "
                f"{len(frames) - 1} showed it continuing: check overlap "
                "and lighting",
            )

        if x >= plan.max_x_mm - 1e-9:
            if not self._board_seen:
                return finish(
                    "no_board",
                    f"No board found between {plan.start_x_mm:g} and "
                    f"{plan.max_x_mm + plan.fov_width_mm:.1f} mm",
                )
            return finish(
                "incomplete",
                "Gantry travel ended before the board's far edge: the board is "
                f"longer than this machine supports ({plan.max_board_width_mm:.1f} mm)",
            )

        self._x = min(x + plan.step_mm, plan.max_x_mm)
        return self._x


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
