"""
Registering a PCB design from one whole-board golden image, of any
pixel size.

    analysis = analyse_golden(image, contents, camera, width_mm=..)
    references = region_references(analysis, plan, camera)

1. Find the board in the image: either the image is the board (cropped
   to it), or the board lies on a plain background, which is detected
   (inspection/board_boundary.py), and the board is cut out and
   straightened.
2. Find the board's size. Pixels alone have no physical size (the same
   board is 800 or 4000 px wide depending on the camera and distance),
   so the size comes from, in order: the width and/or height the user
   typed (the other side follows from the board's proportions); a
   scanner resolution of at least MIN_TRUSTED_DPI stored in the file;
   otherwise the machine itself: the overview camera is calibrated, so
   the first board of this design it identifies is measured, and
   machine_measured() then sizes the golden image from that measurement.
   Until then the board's proportions are known but its size is not
   (analysis.measured is False). 72 / 96 dpi are screen and camera
   defaults, not measurements, and are ignored.
3. Cut the per-region golden references the inspection compares with
   (one per camera position of the scan plan: the region's slice of the
   board, full board height), exactly what the machine's camera would
   capture, at the image's own resolution capped to the camera's. This
   needs the size, and at least camera.min_px_per_mm of detail.

Width is along the camera travel (the image's horizontal axis), as in
registration.
"""

import math
import struct
from dataclasses import dataclass, field
from typing import Optional

import cv2
import numpy as np

from inspection.board_boundary import estimate_boundary
from inspection.scan_plan import CameraConfig, ScanPlan

# Below this a file's dpi is a display default, not a scan resolution.
MIN_TRUSTED_DPI = 300
# Typed width and height must match the image's proportions this well.
ASPECT_TOLERANCE = 0.03
# Share of the image border that must look like the board for the image
# to count as already cropped to the board.
CROPPED_BORDER_SHARE = 0.25
COLOUR_DISTANCE = 30.0
# A found "board" that is mostly the border colour, or a middle of the
# image that is, means the border colour is the board's own.
BOARD_IS_BACKGROUND = 0.4
# Size given to a board of unknown scale until the machine measures it:
# its longer side, in mm. Only its proportions matter (identification
# compares both images at the design's size), so any value works.
PROVISIONAL_LONG_SIDE_MM = 100.0


class GoldenImageError(ValueError):
    """The image cannot be used; code says why (for the API)."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


@dataclass
class GoldenAnalysis:
    """A golden image, the board found in it, and its size."""

    # The board, cut out and straightened, at the image's resolution.
    board_image: np.ndarray = field(repr=False)
    board_px: tuple[int, int]
    image_px: tuple[int, int]
    # "cropped": the image is the board; "detected": found on a background.
    located_by: str
    angle_deg: float
    corners_px: list
    rectangularity: Optional[float]
    # mm, or None when the scale is unknown.
    width_mm: Optional[float]
    height_mm: Optional[float]
    px_per_mm_x: Optional[float]
    px_per_mm_y: Optional[float]
    # user_dimensions | user_width | user_height | file_dpi | machine | None
    scale_source: Optional[str]
    file_dpi: Optional[tuple[float, float]]
    warnings: list[str] = field(default_factory=list)

    @property
    def measured(self) -> bool:
        return self.width_mm is not None

    @property
    def px_per_mm(self) -> Optional[float]:
        if self.px_per_mm_x is None:
            return None
        return min(self.px_per_mm_x, self.px_per_mm_y)

    @property
    def aspect(self) -> float:
        """Width / height of the board."""
        if self.measured:
            return self.width_mm / self.height_mm
        return self.board_px[0] / self.board_px[1]

    def provisional_size(self) -> tuple[float, float]:
        """(width, height) in mm: the real size when measured, otherwise
        the board's proportions with PROVISIONAL_LONG_SIDE_MM."""
        if self.measured:
            return self.width_mm, self.height_mm
        width, height = self.board_px
        scale = PROVISIONAL_LONG_SIDE_MM / max(width, height)
        return width * scale, height * scale

    def max_inspectable_mm(self, camera: CameraConfig) -> tuple[float, float]:
        """The largest board this image has enough detail for: golden
        references need camera.min_px_per_mm."""
        return (self.board_px[0] / camera.min_px_per_mm,
                self.board_px[1] / camera.min_px_per_mm)

    def full_detail_mm(self, camera: CameraConfig) -> tuple[float, float]:
        """The largest board this image shows in full inspection detail
        (camera.canonical_px_per_mm, what boards are compared at)."""
        return (self.board_px[0] / camera.canonical_px_per_mm,
                self.board_px[1] / camera.canonical_px_per_mm)

    def to_dict(self) -> dict:
        def r(value, digits=2):
            return None if value is None else round(float(value), digits)

        return {
            "located_by": self.located_by,
            "image_px": list(self.image_px),
            "board_px": list(self.board_px),
            "angle_deg": r(self.angle_deg),
            "corners_px": self.corners_px,
            "rectangularity": r(self.rectangularity, 3),
            "width_mm": r(self.width_mm),
            "height_mm": r(self.height_mm),
            "px_per_mm": r(self.px_per_mm, 3),
            "scale_source": self.scale_source,
            "file_dpi": list(self.file_dpi) if self.file_dpi else None,
            "measured": self.measured,
            "aspect": r(self.aspect, 4),
            "warnings": self.warnings,
        }


# ------------------------------------------------------------ file dpi

def read_dpi(contents: bytes) -> Optional[tuple[float, float]]:
    """(x, y) dots per inch stored in a PNG (pHYs) or JPEG (JFIF), or None."""

    try:
        if contents[:8] == b"\x89PNG\r\n\x1a\n":
            index = 8
            while index + 8 <= len(contents):
                (length,) = struct.unpack(">I", contents[index:index + 4])
                kind = contents[index + 4:index + 8]
                if kind == b"pHYs" and length == 9:
                    x, y, unit = struct.unpack(">IIB", contents[index + 8:index + 17])
                    if unit == 1 and x and y:  # pixels per metre
                        return x * 0.0254, y * 0.0254
                    return None
                if kind in (b"IDAT", b"IEND"):
                    return None
                index += 12 + length
            return None

        if contents[:2] == b"\xff\xd8" and contents[6:11] == b"JFIF\x00":
            unit = contents[13]
            x, y = struct.unpack(">HH", contents[14:18])
            if not (x and y):
                return None
            if unit == 1:
                return float(x), float(y)
            if unit == 2:  # dots per cm
                return x * 2.54, y * 2.54
    except (struct.error, IndexError):
        return None

    return None


# -------------------------------------------------------- locate board

def _border_background(image: np.ndarray) -> tuple[list[int], float]:
    """Median border colour, and the share of border pixels unlike it."""

    height, width = image.shape[:2]
    ring = max(2, int(round(0.02 * min(height, width))))
    border = np.concatenate([
        image[:ring].reshape(-1, 3), image[-ring:].reshape(-1, 3),
        image[:, :ring].reshape(-1, 3), image[:, -ring:].reshape(-1, 3),
    ])
    background = np.median(border, axis=0)

    lab = cv2.cvtColor(border.reshape(-1, 1, 3), cv2.COLOR_BGR2LAB).reshape(-1, 3).astype(np.float32)
    reference = cv2.cvtColor(np.uint8([[background]]), cv2.COLOR_BGR2LAB)[0, 0].astype(np.float32)
    difference = lab - reference
    distance = np.sqrt((0.5 * difference[:, 0]) ** 2 + difference[:, 1] ** 2 + difference[:, 2] ** 2)

    return [int(v) for v in background], float((distance > COLOUR_DISTANCE).mean())


def _colour_share(image: np.ndarray, colour_bgr) -> float:
    """Share of pixels within COLOUR_DISTANCE of a colour (Lab)."""

    lab = cv2.cvtColor(image, cv2.COLOR_BGR2LAB).reshape(-1, 3).astype(np.float32)
    reference = cv2.cvtColor(np.uint8([[colour_bgr]]), cv2.COLOR_BGR2LAB)[0, 0].astype(np.float32)
    difference = lab - reference
    distance = np.sqrt((0.5 * difference[:, 0]) ** 2 + difference[:, 1] ** 2 + difference[:, 2] ** 2)
    return float((distance <= COLOUR_DISTANCE).mean())


def _cropped(image: np.ndarray) -> dict:
    height, width = image.shape[:2]
    return {
        "board_image": image.copy(), "located_by": "cropped", "angle_deg": 0.0,
        "corners_px": [[0, 0], [width, 0], [width, height], [0, height]],
        "rectangularity": None,
    }


def locate_board(image: np.ndarray, min_confidence: float = 0.8) -> dict:
    """
    The board in the image: cut out and straightened. Raises
    GoldenImageError when no whole, rectangular board can be found.

    The image is either cropped to the board, or shows it on a plain
    background. The border colour tells which: on a background, it is
    the background's, and the board found inside is mostly other
    colours; cropped, it is the board's own (solder mask) colour, which
    then covers much of the image, and what differs from it (parts,
    copper) is no clean rectangle.
    """

    height, width = image.shape[:2]
    background, unlike = _border_background(image)

    if unlike > CROPPED_BORDER_SHARE:
        # The border itself is mostly board.
        return _cropped(image)

    # estimate_boundary works in mm; give it a nominal scale so its
    # smoothing suits the image size, and convert back to pixels.
    nominal = max(4.0, min(height, width) / 40.0)
    boundary = estimate_boundary(
        image, nominal, (0.0, 0.0), background, COLOUR_DISTANCE,
        min_confidence=min_confidence, scale_uncertainty=0.0,
    )

    if boundary.status == "ok" and _colour_share(boundary.board_image, background) < BOARD_IS_BACKGROUND:

        found = boundary.board_image.shape[0] * boundary.board_image.shape[1]
        if found < 0.05 * height * width:
            raise GoldenImageError(
                "board_not_found",
                "Only a small object was found; the board should fill most of the image",
            )

        return {
            "board_image": boundary.board_image, "located_by": "detected",
            "angle_deg": boundary.angle_deg or 0.0,
            "corners_px": boundary.corners_px,
            "rectangularity": boundary.rectangularity,
        }

    if _colour_share(image, background) >= BOARD_IS_BACKGROUND:
        # No clean board outline inside, yet the border colour covers
        # much of the image: it is the board's own colour (the image is
        # cropped to the board). A board on a background would have
        # given a clean rectangle above.
        return _cropped(image)

    if boundary.status == "not_found":
        raise GoldenImageError(
            "board_not_found",
            "No board found: the image should show the whole board, either "
            "cropped to it or on a plain background that contrasts with it",
        )
    if boundary.status in ("incomplete", "unsupported"):
        raise GoldenImageError(
            "board_cut_off",
            "The board touches the edge of the image. Upload an image that "
            "shows the whole board, cropped to its outline or with a margin "
            "of background on every side",
        )
    raise GoldenImageError(
        "board_unclear",
        "The board's outline could not be found reliably ("
        + "; ".join(boundary.reasons or ["unclear outline"]) + "). Use a plain, "
        "contrasting background, or crop the image to the board",
    )


# --------------------------------------------------------------- scale

def resolve_scale(board_px, width_mm=None, height_mm=None, file_dpi=None) -> Optional[dict]:
    """
    Board size in mm and the image's px/mm along x and y, or None when
    nothing gives the image's scale (the machine measures it later).
    """

    width_px, height_px = board_px
    warnings = []

    for name, value in (("width_mm", width_mm), ("height_mm", height_mm)):
        if value is not None and not (math.isfinite(value) and value > 0):
            raise GoldenImageError("invalid_value", f"{name} must be greater than 0")

    if width_mm is not None and height_mm is not None:
        sx, sy = width_px / width_mm, height_px / height_mm
        if abs(sx / sy - 1) > ASPECT_TOLERANCE:
            raise GoldenImageError(
                "size_mismatch",
                f"The board in the image is {width_px} x {height_px} px "
                f"(proportions {width_px / height_px:.3f}), which does not match "
                f"{width_mm:g} x {height_mm:g} mm ({width_mm / height_mm:.3f}). "
                "Check the size, that width is the horizontal side of the image, "
                "and that the image is not distorted (taken at an angle). Or "
                "leave the size empty: the machine measures it",
            )
        return {"width_mm": width_mm, "height_mm": height_mm, "px_per_mm_x": sx,
                "px_per_mm_y": sy, "scale_source": "user_dimensions", "warnings": warnings}

    if width_mm is not None or height_mm is not None:
        if width_mm is not None:
            s = width_px / width_mm
            height_mm, source = height_px / s, "user_width"
        else:
            s = height_px / height_mm
            width_mm, source = width_px / s, "user_height"
        warnings.append(
            f"{'Height' if source == 'user_width' else 'Width'} measured from the "
            "image's proportions; check it, as a perspective-distorted photo "
            "changes it"
        )
        return {"width_mm": width_mm, "height_mm": height_mm, "px_per_mm_x": s,
                "px_per_mm_y": s, "scale_source": source, "warnings": warnings}

    if file_dpi and min(file_dpi) >= MIN_TRUSTED_DPI:
        sx, sy = file_dpi[0] / 25.4, file_dpi[1] / 25.4
        warnings.append(
            f"Size measured from the file's {file_dpi[0]:.0f} dpi (a scanner "
            "setting); check it against the real board"
        )
        return {"width_mm": width_px / sx, "height_mm": height_px / sy,
                "px_per_mm_x": sx, "px_per_mm_y": sy, "scale_source": "file_dpi",
                "warnings": warnings}

    return None


def check_resolution(analysis: "GoldenAnalysis", camera: CameraConfig) -> None:
    """
    Raises GoldenImageError("low_resolution") when the image has too
    little detail, at the board's size, for golden references; warns
    when it has less than the inspection compares at.
    """

    if analysis.px_per_mm >= camera.canonical_px_per_mm:
        return

    if analysis.px_per_mm >= camera.min_px_per_mm:
        analysis.warnings.append(
            f"The image has {analysis.px_per_mm:.1f} px/mm, less detail than the "
            f"{camera.canonical_px_per_mm:g} px/mm boards are compared at: fine "
            "features are softer than in the camera's images, so some good boards "
            "may go to REVIEW. For full detail the board should be at least "
            f"{math.ceil(analysis.width_mm * camera.canonical_px_per_mm)} x "
            f"{math.ceil(analysis.height_mm * camera.canonical_px_per_mm)} px in the image"
        )
        return

    raise GoldenImageError(
        "low_resolution",
        f"At the board's size of {analysis.width_mm:.1f} x {analysis.height_mm:.1f} mm "
        f"the image has {analysis.px_per_mm:.1f} px/mm; golden references need "
        f"at least {camera.min_px_per_mm:g} px/mm to show defects, so the board "
        f"should be at least {math.ceil(analysis.width_mm * camera.min_px_per_mm)} x "
        f"{math.ceil(analysis.height_mm * camera.min_px_per_mm)} px in the image",
    )


def analyse_golden(image: np.ndarray, contents: bytes, camera: CameraConfig,
                   width_mm=None, height_mm=None,
                   min_confidence: float = 0.8) -> GoldenAnalysis:
    """
    Locates the board and measures it when the size can be known from
    the image (typed side or scanner dpi). Otherwise the analysis is
    returned unmeasured: the board's proportions and features are known
    and its size is measured by the machine (machine_measured()).
    Problems with the image raise GoldenImageError.
    """

    if image is None or image.ndim != 3:
        raise GoldenImageError("invalid_image", "The file could not be read as a colour image")

    located = locate_board(image, min_confidence)
    board = located["board_image"]
    board_px = (board.shape[1], board.shape[0])
    dpi = read_dpi(contents)

    scale = resolve_scale(board_px, width_mm, height_mm, dpi)
    if scale is None:
        scale = {"width_mm": None, "height_mm": None, "px_per_mm_x": None,
                 "px_per_mm_y": None, "scale_source": None}
        warnings = []
    else:
        warnings = scale.pop("warnings")

    analysis = GoldenAnalysis(
        board_image=board, board_px=board_px,
        image_px=(image.shape[1], image.shape[0]),
        located_by=located["located_by"], angle_deg=located["angle_deg"],
        corners_px=located["corners_px"], rectangularity=located["rectangularity"],
        file_dpi=dpi, warnings=warnings, **scale,
    )

    if analysis.measured:
        check_resolution(analysis, camera)

    if abs(analysis.angle_deg) > 0.2:
        analysis.warnings.append(
            f"The board was rotated {analysis.angle_deg:.1f} degrees in the image "
            "and has been straightened"
        )

    return analysis


def machine_measured(board_image: np.ndarray, width_mm: float, height_mm: float,
                     camera: CameraConfig, located: Optional[dict] = None) -> GoldenAnalysis:
    """
    A golden board of unknown scale, sized by the machine's measurement
    of a board of this design (the overview camera is calibrated). The
    golden image is mapped onto the measured width and height (its own
    x and y scale), so a photo slightly off square still lines up.
    Raises GoldenImageError("low_resolution") when the image has too
    little detail for a board this size.
    """

    for name, value in (("width_mm", width_mm), ("height_mm", height_mm)):
        if not (value and math.isfinite(value) and value > 0):
            raise GoldenImageError("invalid_value", f"measured {name} must be greater than 0")

    located = located or {}
    board_px = (board_image.shape[1], board_image.shape[0])
    analysis = GoldenAnalysis(
        board_image=board_image, board_px=board_px,
        image_px=tuple(located.get("image_px") or board_px),
        located_by=located.get("located_by", "cropped"),
        angle_deg=located.get("angle_deg") or 0.0,
        corners_px=located.get("corners_px") or [],
        rectangularity=located.get("rectangularity"),
        width_mm=width_mm, height_mm=height_mm,
        px_per_mm_x=board_px[0] / width_mm, px_per_mm_y=board_px[1] / height_mm,
        scale_source="machine", file_dpi=None,
        warnings=[],
    )
    check_resolution(analysis, camera)
    return analysis


# ---------------------------------------------------------- references

def reference_px_per_mm(analysis: GoldenAnalysis, camera: CameraConfig) -> float:
    """The image's resolution, never above the camera's (no invented detail)."""

    return min(analysis.px_per_mm, camera.native_px_per_mm)


def board_at(analysis: GoldenAnalysis, px_per_mm: float) -> np.ndarray:
    """The board resampled to px_per_mm (square pixels)."""

    size = (max(1, int(round(analysis.width_mm * px_per_mm))),
            max(1, int(round(analysis.height_mm * px_per_mm))))
    shrinking = size[0] * size[1] < analysis.board_px[0] * analysis.board_px[1]
    return cv2.resize(analysis.board_image, size,
                      interpolation=cv2.INTER_AREA if shrinking else cv2.INTER_CUBIC)


def region_references(analysis: GoldenAnalysis, plan: ScanPlan,
                      camera: CameraConfig) -> list[tuple[int, float, np.ndarray]]:
    """
    (region_no, scan_x_mm, image) per region of the plan: the region's
    slice of the board at full board height, as the camera would take it
    at the planned position.
    """

    if not analysis.measured:
        raise GoldenImageError("needs_scale", "The board's size is not measured yet")

    ppm = reference_px_per_mm(analysis, camera)
    board = board_at(analysis, ppm)
    references = []

    for region in plan.regions:
        x0 = int(round(region.x_mm * ppm))
        x1 = min(board.shape[1], x0 + int(round(region.width_mm * ppm)))
        references.append((region.region_no, region.x_mm, np.ascontiguousarray(board[:, x0:x1])))

    return references
