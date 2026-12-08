"""
Shared scan planner for Inspectra.

Used by the simulator (M1), the CV pipeline (M3) and the backend (M4),
so every module agrees on how many images a board needs and where the
camera stands for each one.

The camera moves along X only. For a board of W x H mm it takes N frames;
frame i shows the board window [x_i, x_i + window_width] x [0, H] (mm,
origin at the board's top-left corner). N and x_i come from the camera
calibration in config/machine.yaml:

    FOV_x    = sensor_width_px  * mm_per_px
    FOV_y    = sensor_height_px * mm_per_px
    max_step = FOV_x * (1 - o) - e
    N        = 1                                if W <= FOV_x
             = ceil((W - FOV_x) / max_step) + 1  otherwise
    step     = (W - FOV_x) / (N - 1)
    x_i      = i * step   (i = 0 .. N-1)

o is the minimum overlap and e the position tolerance (belt overshoot).
The overlap between neighbouring frames is what lets the region images
be stitched into one board image (inspection/stitch.py), so the plan
keeps at least o of overlap even when two neighbouring frames are off
by up to e from their planned positions. Spacing the frames evenly makes
the last frame end exactly at the board edge.

This module has no third-party dependencies except PyYAML (only for
load_camera_config).
"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Iterable, Optional

# Numbers within this distance (mm) count as equal.
EPSILON_MM = 1e-6

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG_PATH = PROJECT_ROOT / "config" / "machine.yaml"


class ScanPlanError(ValueError):
    """The board cannot be scanned with this camera set-up."""


class CameraTravelError(ScanPlanError):
    """A camera position outside the X axis's permitted range."""


# ------------------------------------------------------------
# Camera calibration
# ------------------------------------------------------------

@dataclass(frozen=True)
class CameraConfig:

    # Sensor size in pixels (width, height).
    resolution_px: tuple[int, int]

    # Millimetres per pixel at the working distance (measured with a
    # calibration target).
    mm_per_px: float

    # Minimum overlap between neighbouring frames (0.2 = 20 %).
    min_overlap: float = 0.2

    # How far the X axis can move the camera, in mm (the axis's length).
    x_travel_mm: float = 300.0

    # Resolution every image is resampled to before comparison.
    canonical_px_per_mm: float = 40.0

    # Images coarser than this are rejected.
    min_px_per_mm: float = 20.0

    # Largest accepted difference between the planned and the
    # reported camera position (belt overshoot etc.), in mm. The plan
    # adds this much extra overlap so stitching still works.
    max_position_error_mm: float = 3.0

    # Lowest permitted camera position (the frame's left edge), machine
    # mm, 0 = the stopper. The highest is x_min_mm + x_travel_mm. The
    # default matches config/machine.yaml; whether the physical axis
    # reaches 5 mm before the stopper is NOT verified on hardware.
    x_min_mm: float = -5.0

    def __post_init__(self):

        width, height = self.resolution_px

        if width <= 0 or height <= 0:
            raise ValueError("camera.resolution_px must be positive")

        if self.mm_per_px <= 0:
            raise ValueError("camera.mm_per_px must be positive")

        if not 0 <= self.min_overlap < 1:
            raise ValueError("camera.min_overlap must be in [0, 1)")

        if self.x_travel_mm < 0:
            raise ValueError("camera.x_travel_mm must be 0 or more")

        if not math.isfinite(self.x_min_mm):
            raise ValueError("camera.x_min_mm must be a number")

        if self.canonical_px_per_mm <= 0 or self.min_px_per_mm <= 0:
            raise ValueError("processing px_per_mm values must be positive")

        if self.max_position_error_mm < 0:
            raise ValueError("processing.max_position_error_mm must be 0 or more")

        if self.max_step_mm <= 0:
            raise ValueError(
                "camera.min_overlap and processing.max_position_error_mm leave "
                "no room to move the camera: the field of view is too small"
            )

    @property
    def native_px_per_mm(self) -> float:
        return 1 / self.mm_per_px

    @property
    def fov_width_mm(self) -> float:
        return self.resolution_px[0] * self.mm_per_px

    @property
    def fov_height_mm(self) -> float:
        return self.resolution_px[1] * self.mm_per_px

    @property
    def x_max_mm(self) -> float:
        """Highest permitted camera position, machine mm."""
        return self.x_min_mm + self.x_travel_mm

    def check_travel(self, x_mm: float, what: str = "camera position",
                     tolerance_mm: float = 0.0) -> None:
        """Raises CameraTravelError when x_mm is outside the axis's range
        (widened by tolerance_mm, e.g. for a reported position)."""
        if not (math.isfinite(x_mm)
                and self.x_min_mm - tolerance_mm - EPSILON_MM
                <= x_mm <= self.x_max_mm + tolerance_mm + EPSILON_MM):
            raise CameraTravelError(
                f"{what} {x_mm:g} mm is outside the X axis's range "
                f"{self.x_min_mm:g} to {self.x_max_mm:g} mm"
                + (f" (+/- {tolerance_mm:g} mm)" if tolerance_mm else "")
            )

    @property
    def max_step_mm(self) -> float:
        """Largest camera step that keeps min_overlap despite position errors."""
        return self.fov_width_mm * (1 - self.min_overlap) - self.max_position_error_mm

    @classmethod
    def from_config(cls, config: dict) -> "CameraConfig":
        """Builds the camera from the parsed machine.yaml."""

        camera = config.get("camera") or {}
        processing = config.get("processing") or {}

        # The calibration itself has no default: a guessed mm/px would
        # silently size every board wrongly.
        for key in ("resolution_px", "mm_per_px"):
            if key not in camera:
                raise ValueError(f"config camera.{key} is required (config/machine.yaml)")

        resolution = camera["resolution_px"]

        return cls(
            resolution_px=(int(resolution[0]), int(resolution[1])),
            mm_per_px=float(camera["mm_per_px"]),
            min_overlap=float(camera.get("min_overlap", 0.2)),
            x_travel_mm=float(camera.get("x_travel_mm", 300)),
            x_min_mm=float(camera.get("x_min_mm", -5.0)),
            canonical_px_per_mm=float(processing.get("px_per_mm", 40)),
            min_px_per_mm=float(processing.get("min_px_per_mm", 20)),
            max_position_error_mm=float(
                processing.get("max_position_error_mm", 3)
            ),
        )

    def to_dict(self) -> dict:

        return {
            "resolution_px": list(self.resolution_px),
            "mm_per_px": self.mm_per_px,
            "native_px_per_mm": round(self.native_px_per_mm, 3),
            "fov_width_mm": round(self.fov_width_mm, 3),
            "fov_height_mm": round(self.fov_height_mm, 3),
            "min_overlap": self.min_overlap,
            "x_travel_mm": self.x_travel_mm,
            "x_min_mm": self.x_min_mm,
            "x_max_mm": round(self.x_max_mm, 3),
            "canonical_px_per_mm": self.canonical_px_per_mm,
            "min_px_per_mm": self.min_px_per_mm,
            "max_position_error_mm": self.max_position_error_mm,
        }


def load_config(path: Optional[Path] = None) -> dict:

    import yaml

    path = Path(path or DEFAULT_CONFIG_PATH)

    if not path.exists():
        return {}

    with open(path, "r", encoding="utf-8") as config_file:
        return yaml.safe_load(config_file) or {}


def load_camera_config(path: Optional[Path] = None) -> CameraConfig:
    return CameraConfig.from_config(load_config(path))


# ------------------------------------------------------------
# Scan plan
# ------------------------------------------------------------

@dataclass(frozen=True)
class ScanRegion:

    region_no: int

    # Planned camera position = left edge of the window on the board.
    x_mm: float

    # Width of the board window this frame covers.
    width_mm: float

    # Overlap with the previous region (0 for region 1).
    overlap_with_previous: float

    # Smallest accepted image for this region.
    min_width_px: int
    min_height_px: int

    # Size after resampling to the canonical resolution.
    canonical_width_px: int
    canonical_height_px: int


@dataclass(frozen=True)
class ScanPlan:

    board_width_mm: float
    board_height_mm: float
    total_regions: int

    # Distance between neighbouring camera positions (0 for one frame).
    step_mm: float

    # Actual overlap between neighbours (0 for one frame).
    overlap: float

    camera: CameraConfig
    regions: tuple[ScanRegion, ...]

    def region(self, region_no: int) -> ScanRegion:

        if not 1 <= region_no <= self.total_regions:
            raise ScanPlanError(
                f"Region number must be between 1 and {self.total_regions}"
            )

        return self.regions[region_no - 1]

    def region_numbers(self) -> list[int]:
        return [region.region_no for region in self.regions]

    def to_dict(self) -> dict:

        return {
            "board_width_mm": self.board_width_mm,
            "board_height_mm": self.board_height_mm,
            "total_regions": self.total_regions,
            "step_mm": self.step_mm,
            "overlap": self.overlap,
            "camera": self.camera.to_dict(),
            "regions": [asdict(region) for region in self.regions],
        }


def plan_scan(
    width_mm: float,
    height_mm: float,
    camera: CameraConfig
) -> ScanPlan:
    """Works out how many frames a board needs and where to take them."""

    if not (width_mm > 0 and height_mm > 0):
        raise ScanPlanError("Board width and height must be greater than 0 mm")

    fov_w = camera.fov_width_mm
    fov_h = camera.fov_height_mm

    if height_mm > fov_h + EPSILON_MM:
        raise ScanPlanError(
            f"Board height {height_mm:g} mm exceeds the camera's field of "
            f"view ({fov_h:.2f} mm). The camera only moves along X, so "
            f"boards must be at most {fov_h:.2f} mm tall."
        )

    travel_needed = max(0.0, width_mm - fov_w)

    if travel_needed > camera.x_travel_mm + EPSILON_MM:
        raise ScanPlanError(
            f"Board width {width_mm:g} mm needs {travel_needed:.2f} mm of "
            f"camera travel, but the X axis only moves "
            f"{camera.x_travel_mm:g} mm."
        )

    # Every camera position must lie on the axis: region 1 at 0 (the
    # stopper), the last at width - FOV, plus up to max_position_error_mm
    # of belt overshoot when the camera aims relative to the board.
    if camera.x_min_mm > EPSILON_MM:
        raise CameraTravelError(
            f"The X axis starts at {camera.x_min_mm:g} mm, after the stopper "
            "(0 mm): the board's first frame cannot be taken"
        )
    last_position = travel_needed + camera.max_position_error_mm
    if last_position > camera.x_max_mm + EPSILON_MM:
        raise CameraTravelError(
            f"Board width {width_mm:g} mm needs the camera at up to "
            f"{last_position:.2f} mm (including {camera.max_position_error_mm:g} mm "
            f"of belt overshoot), beyond the X axis's end at {camera.x_max_mm:g} mm."
        )

    if width_mm <= fov_w + EPSILON_MM:

        count = 1
        step = 0.0
        overlap = 0.0
        window = width_mm
        positions = [0.0]

    else:

        count = math.ceil(
            (width_mm - fov_w) / camera.max_step_mm - 1e-9
        ) + 1

        step = (width_mm - fov_w) / (count - 1)
        overlap = 1 - step / fov_w
        window = fov_w
        positions = [i * step for i in range(count)]

    def px(mm: float, px_per_mm: float) -> int:
        return math.ceil(round(mm * px_per_mm, 6))

    regions = tuple(
        ScanRegion(
            region_no=index + 1,
            x_mm=round(x, 3),
            width_mm=round(window, 3),
            overlap_with_previous=round(overlap if index else 0.0, 4),
            min_width_px=px(window, camera.min_px_per_mm),
            min_height_px=px(height_mm, camera.min_px_per_mm),
            canonical_width_px=round(window * camera.canonical_px_per_mm),
            canonical_height_px=round(height_mm * camera.canonical_px_per_mm),
        )
        for index, x in enumerate(positions)
    )

    return ScanPlan(
        board_width_mm=width_mm,
        board_height_mm=height_mm,
        total_regions=count,
        step_mm=round(step, 3),
        overlap=round(overlap, 4),
        camera=camera,
        regions=regions,
    )


def camera_targets(
    plan: ScanPlan,
    board_offset_mm: float = 0.0,
    repeatability_mm: float = 0.0,
) -> list[float]:
    """
    Where to drive the X axis for each region, in machine mm (0 = the
    planned position of region 1 for a board stopped exactly on target).

    board_offset_mm: how far past its target the board stopped (belt
    overshoot, known from the belt stepper's steps after the IR
    trigger, or an encoder). Aiming relative to the board cancels it;
    aiming at the plan alone would leave the board's first
    board_offset_mm uninspected.

    repeatability_mm: the X axis's +/- error per move. The first and
    last frames are moved outwards by this much so the board's edges
    stay inside them; the plan's position tolerance absorbs it. A
    single-frame board's window is the board itself, so it is not moved.
    """

    camera = plan.camera
    margin = (
        min(repeatability_mm, camera.max_position_error_mm)
        if plan.total_regions > 1
        else 0.0
    )
    targets = []

    for region in plan.regions:
        x = region.x_mm + board_offset_mm
        # The outward margin is a nicety: kept inside the axis's range.
        if region.region_no == 1:
            x = max(x - margin, min(x, camera.x_min_mm))
        elif region.region_no == plan.total_regions:
            x = min(x + margin, max(x, camera.x_max_mm))
        camera.check_travel(x, f"Region {region.region_no}'s camera target")
        targets.append(round(x, 3))

    return targets


# ------------------------------------------------------------
# Coordinates
# ------------------------------------------------------------

def actual_overlap(
    previous_x_mm: float,
    next_x_mm: float,
    region_width_mm: float
) -> float:
    """Overlap fraction of two neighbouring frames at their actual positions."""

    return (previous_x_mm + region_width_mm - next_x_mm) / region_width_mm


def image_px_per_mm(width_px: int, region: ScanRegion) -> float:
    """
    Resolution of a region image, assuming it spans the region's
    window horizontally (true for camera frames when the board needs
    more than one frame, and for crops made by the reference builder).
    """

    return width_px / region.width_mm


def region_bbox_to_board_mm(
    bbox_px: Iterable[float],
    scan_x_mm: float,
    px_per_mm: float
) -> list[float]:
    """
    Converts [x1, y1, x2, y2] in a region image's pixels to board
    millimetres, using the camera position the image was taken at.
    """

    x1, y1, x2, y2 = bbox_px

    return [
        round(scan_x_mm + x1 / px_per_mm, 3),
        round(y1 / px_per_mm, 3),
        round(scan_x_mm + x2 / px_per_mm, 3),
        round(y2 / px_per_mm, 3),
    ]


def bbox_iou(a: Iterable[float], b: Iterable[float]) -> float:

    ax1, ay1, ax2, ay2 = a
    bx1, by1, bx2, by2 = b

    width = min(ax2, bx2) - max(ax1, bx1)
    height = min(ay2, by2) - max(ay1, by1)

    if width <= 0 or height <= 0:
        return 0.0

    intersection = width * height
    union = (
        (ax2 - ax1) * (ay2 - ay1)
        + (bx2 - bx1) * (by2 - by1)
        - intersection
    )

    return intersection / union if union > 0 else 0.0


def merge_overlapping_defects(
    defects: list[dict],
    iou_threshold: float = 0.5
) -> list[dict]:
    """
    Removes duplicates of the same defect seen in two overlapping
    regions. Defects need "class", "confidence" and "bbox_mm"; for two
    of the same class whose board boxes overlap by at least
    iou_threshold, only the more confident one is kept.
    """

    kept: list[dict] = []

    for defect in sorted(defects, key=lambda d: d["confidence"], reverse=True):

        duplicate = any(
            other["class"] == defect["class"]
            and bbox_iou(other["bbox_mm"], defect["bbox_mm"]) >= iou_threshold
            for other in kept
        )

        if not duplicate:
            kept.append(defect)

    return kept


if __name__ == "__main__":

    import argparse
    import json

    parser = argparse.ArgumentParser(description="Print a board's scan plan.")
    parser.add_argument("width_mm", type=float)
    parser.add_argument("height_mm", type=float)
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG_PATH)
    args = parser.parse_args()

    plan = plan_scan(args.width_mm, args.height_mm, load_camera_config(args.config))
    print(json.dumps(plan.to_dict(), indent=2))
