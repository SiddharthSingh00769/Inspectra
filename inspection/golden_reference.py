"""
Registering a PCB design from one whole-board golden image, of any
pixel size, and the operator's width and height in mm.

    analysis = analyse_golden(image, camera, width_mm=.., height_mm=..)
    board = board_at(analysis, canonical_px_per_mm)

1. Find the board in the image (locate_board): its outline against the
   background (inspection/board_boundary.py); else, when the outline is
   broken, straight edges or the board's solder-mask colour; else, for an image cropped to
   the board, the whole image, with a warning to check the preview. The
   board is cut out and straightened.
2. Check it against the typed size (resolve_scale). Pixels have no
   physical size (the same board is 800 or 4000 px wide depending on
   the camera and distance), so the size is always the operator's. The
   board's proportions in the image must match it within
   ASPECT_TOLERANCE. Pixel density is measured for scaling only.
3. Prepare the complete board at the canonical comparison resolution.
   Upscaling an image does not add detail to the original capture.

A photo for inspection goes through the same steps, possibly without a
size: it then has only proportions (analysis.measured is False) until
it is identified and mapped onto its design's registered size.

Width is horizontal in the registered reference. The camera may see
either side of the board along its horizontal axis.
"""

import math
from dataclasses import dataclass, field
from itertools import product
from typing import NamedTuple, Optional

import cv2
import numpy as np

from inspection.board_boundary import estimate_boundary, straighten
from inspection.calibration import CameraCalibration, undistort
from inspection.scan_plan import CameraConfig

# The typed width and height must match the board's proportions in the
# image this well: |image_ratio - pcb_ratio| / pcb_ratio <= 3 %.
ASPECT_TOLERANCE = 0.03
# Share of the image border that must look like the board for the image
# to count as already cropped to the board.
CROPPED_BORDER_SHARE = 0.25
COLOUR_DISTANCE = 30.0
# A found "board" that is mostly the border colour, or a middle of the
# image that is, means the border colour is the board's own.
BOARD_IS_BACKGROUND = 0.4
# Finding a board by its own (solder-mask) colour, for photos where the
# outline is broken (dark parts on a dark background, connectors
# overhanging the edge): the board's colour must cover this share of the
# box found, rows / columns count as board when they hold this share of
# the fullest one's board colour, and the board may be turned this far.
BOARD_COLOUR_FILL = 0.38
EDGE_SHARE = 0.15
MAX_ANGLE_DEG = 8.0
# Size given to a photo of unknown scale for identification: its longer
# side, in mm. Only its proportions matter (identification compares both
# images at the design's size), so any value works.
PROVISIONAL_LONG_SIDE_MM = 100.0


@dataclass(frozen=True)
class CameraROI:
    """The conveyor's inspection area in a raw ESP32-CAM capture
    (inspection_roi in config/machine.yaml), as shares of the frame.
    Board detection runs inside it; it is never the board itself."""

    x_min: float
    x_max: float
    y_min: float
    y_max: float
    # The framing the shares were measured on. A frame with other
    # proportions may see another field of view, so the ROI is skipped.
    reference_px: tuple[int, int] = (1600, 1200)

    @classmethod
    def from_config(cls, config: Optional[dict]) -> Optional["CameraROI"]:
        """None when the section is missing, disabled or invalid."""
        if not config or config.get("enabled") is not True:
            return None
        try:
            roi = cls(*(float(config[key]) for key in ("x_min", "x_max", "y_min", "y_max")),
                      tuple(int(v) for v in config.get("reference_px", (1600, 1200))))
        except (KeyError, TypeError, ValueError):
            return None
        valid = (all(math.isfinite(v) for v in (roi.x_min, roi.x_max, roi.y_min, roi.y_max))
                 and 0 <= roi.x_min < roi.x_max <= 1 and 0 <= roi.y_min < roi.y_max <= 1
                 and len(roi.reference_px) == 2 and min(roi.reference_px) > 0)
        return roi if valid else None

    def box(self, shape) -> Optional[tuple[int, int, int, int]]:
        """(x0, y0, x1, y1) px for a frame, or None when its proportions
        differ from reference_px or the box would be under 2 px."""
        height, width = shape[:2]
        ref_w, ref_h = self.reference_px
        if abs(width * ref_h - height * ref_w) > 0.005 * width * ref_h:
            return None
        x0, x1 = round(self.x_min * width), round(self.x_max * width)
        y0, y1 = round(self.y_min * height), round(self.y_max * height)
        if x1 - x0 < 2 or y1 - y0 < 2:
            return None
        return x0, y0, x1, y1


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
    # mm, or None when the scale is unknown (a photo inspected without
    # a typed size: only its proportions are known).
    width_mm: Optional[float]
    height_mm: Optional[float]
    px_per_mm_x: Optional[float]
    px_per_mm_y: Optional[float]
    # user_dimensions (a golden image: always) | user_width | user_height
    # (a photo with one side typed) | design (a photo mapped onto its
    # design's registered size) | None
    scale_source: Optional[str]
    warnings: list[str] = field(default_factory=list)
    # Capture details used after lossless storage of the rectified crop.
    background_hint: Optional[list] = None
    source_jpeg: bool = False

    @property
    def measured(self) -> bool:
        return self.width_mm is not None

    @property
    def px_per_mm(self) -> Optional[float]:
        if self.px_per_mm_x is None:
            return None
        return min(self.px_per_mm_x, self.px_per_mm_y)

    @property
    def aspect_error(self) -> Optional[float]:
        """|image_ratio - pcb_ratio| / pcb_ratio for typed width and
        height (image_ratio = board_px width / height, pcb_ratio = width_mm
        / height_mm); None without both."""
        if self.scale_source != "user_dimensions":
            return None
        image_ratio = self.board_px[0] / self.board_px[1]
        pcb_ratio = self.width_mm / self.height_mm
        return abs(image_ratio - pcb_ratio) / pcb_ratio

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
        """Legacy size estimate at the scan resolution, never a photo limit."""
        return (self.board_px[0] / camera.min_px_per_mm,
                self.board_px[1] / camera.min_px_per_mm)

    def full_detail_mm(self, camera: CameraConfig) -> tuple[float, float]:
        """The largest board this image shows in full inspection detail
        (full_detail_px_per_mm: as sharp as the camera's own frames)."""
        return (self.board_px[0] / full_detail_px_per_mm(camera),
                self.board_px[1] / full_detail_px_per_mm(camera))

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
            # Lower of the two: the image's detail.
            "px_per_mm": r(self.px_per_mm, 3),
            "px_per_mm_x": r(self.px_per_mm_x, 3),
            "px_per_mm_y": r(self.px_per_mm_y, 3),
            "image_ratio": r(self.board_px[0] / self.board_px[1], 4),
            "aspect_error_percent": (
                None if self.aspect_error is None else r(100 * self.aspect_error, 2)
            ),
            "aspect_tolerance_percent": r(100 * ASPECT_TOLERANCE, 2),
            "scale_source": self.scale_source,
            "measured": self.measured,
            "aspect": r(self.aspect, 4),
            "warnings": self.warnings,
        }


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


def _cropped(image: np.ndarray, warnings: Optional[list] = None) -> dict:
    height, width = image.shape[:2]
    return {
        "board_image": image.copy(), "located_by": "cropped", "angle_deg": 0.0,
        "corners_px": [[0, 0], [width, 0], [width, height], [0, height]],
        "rectangularity": None, "warnings": warnings or [],
    }


def _lab(image: np.ndarray) -> np.ndarray:
    return cv2.cvtColor(image, cv2.COLOR_BGR2LAB).astype(np.float32)


def _distance(lab: np.ndarray, reference: np.ndarray) -> np.ndarray:
    """Lab distance with lightness weighted 0.5, as elsewhere here."""
    difference = lab - reference
    return np.sqrt((0.5 * difference[..., 0]) ** 2 + difference[..., 1] ** 2
                   + difference[..., 2] ** 2)


def _extent(profile: np.ndarray) -> tuple[int, int]:
    """
    First and last index (exclusive) holding EDGE_SHARE of the peak. A
    thin run (under 1% of the length) far from the board's body (a glint
    on an overhanging connector) is left out; one close to it (a strip of
    solder mask past a row of headers) is the board's edge and is kept.
    """
    index = np.flatnonzero(profile >= EDGE_SHARE * profile.max())
    if len(index) == 0:
        return 0, len(profile)

    breaks = np.flatnonzero(np.diff(index) > 1)
    starts = np.concatenate(([index[0]], index[breaks + 1]))
    ends = np.concatenate((index[breaks], [index[-1]])) + 1
    wide = np.flatnonzero((ends - starts) >= max(2, len(profile) // 100))
    if len(wide) == 0:
        return int(index[0]), int(index[-1]) + 1

    first, last = int(wide[0]), int(wide[-1])
    reach = 0.08 * (ends[last] - starts[first])
    while first > 0 and starts[first] - ends[first - 1] <= reach:
        first -= 1
    while last < len(starts) - 1 and starts[last + 1] - ends[last] <= reach:
        last += 1
    return int(starts[first]), int(ends[last])


def _edge_sharpness(mask: np.ndarray) -> float:
    return float(np.abs(np.diff(mask.mean(axis=1))).max()
                 + np.abs(np.diff(mask.mean(axis=0))).max())


def _box_for_colour(image, lab, to_background, board_colour, own):
    """
    (score, angle, rotation, box) of the upright box holding the pixels of
    board_colour, at the angle that gives the sharpest edges; None when
    it runs off the image, is small or is not mostly that colour.
    """

    height, width = image.shape[:2]
    to_board = _distance(lab, board_colour)
    mask = ((to_board < 1.5 * COLOUR_DISTANCE) & (to_board < to_background)).astype(np.uint8)
    # Specks of a background near the board's colour are wiped out;
    # areas of solder mask, even thin strips at the edge, stay.
    mask = cv2.medianBlur(mask, max(3, int(0.006 * min(height, width)) | 1)).astype(np.float32)

    scale = min(1.0, 500 / max(height, width))
    small = cv2.resize(mask, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    centre = (small.shape[1] / 2, small.shape[0] / 2)
    angle = max(
        np.arange(-MAX_ANGLE_DEG, MAX_ANGLE_DEG + 1e-9, 0.25),
        key=lambda a: _edge_sharpness(cv2.warpAffine(
            small, cv2.getRotationMatrix2D(centre, float(a), 1.0), small.shape[::-1])),
    )

    rotation = cv2.getRotationMatrix2D((width / 2, height / 2), float(angle), 1.0)
    straight = cv2.warpAffine(mask, rotation, (width, height))

    y0, y1 = _extent(straight.mean(axis=1))
    x0, x1 = _extent(straight.mean(axis=0))

    if x0 <= 0 or y0 <= 0 or x1 >= width or y1 >= height:
        return None  # runs off the image (or is the whole image)
    if (x1 - x0) * (y1 - y0) < 0.05 * height * width:
        return None
    fill = float(straight[y0:y1, x0:x1].mean())
    if fill < BOARD_COLOUR_FILL:
        return None

    # Scored by the pixels nearest to this colour (own): the board's
    # colour fills its box and stops at the edge, a colour of the backdrop
    # or of parts does neither. Inside the box less a band around it.
    own = cv2.warpAffine(own, rotation, (width, height))
    inside = float(own[y0:y1, x0:x1].mean())
    band = max(2, int(0.05 * max(x1 - x0, y1 - y0)))
    around = own[max(0, y0 - band):y1 + band, max(0, x0 - band):x1 + band]
    area = (x1 - x0) * (y1 - y0)
    outside = (float(around.sum()) - inside * area) / max(1, around.size - area)
    return inside - outside, angle, rotation, (x0, y0, x1, y1)


def _inside(box, outer) -> bool:
    """Whether box (x0, y0, x1, y1) lies within outer, give or take 3%."""
    slack = 0.03 * max(outer[2] - outer[0], outer[3] - outer[1])
    return (box[0] >= outer[0] - slack and box[1] >= outer[1] - slack
            and box[2] <= outer[2] + slack and box[3] <= outer[3] + slack)


def _locate_by_colour(image: np.ndarray, background) -> Optional[dict]:
    """
    The board found by its own colour: the commonest colour unlike the
    background (the solder mask), its extent along the rows and columns
    at the angle that gives the sharpest edges. Connectors overhanging
    the edge and dark parts that blend with a dark background do not
    move the outline. None when no clear board is found.
    """

    height, width = image.shape[:2]
    lab = _lab(image)
    reference = cv2.cvtColor(np.uint8([[background]]), cv2.COLOR_BGR2LAB)[0, 0].astype(np.float32)
    to_background = _distance(lab, reference)

    unlike = lab[to_background > COLOUR_DISTANCE]
    if len(unlike) < 0.05 * height * width:
        return None

    sample = unlike[np.random.default_rng(0).choice(len(unlike), min(20000, len(unlike)), replace=False)]
    cv2.setRNGSeed(0)  # the same photo gives the same clusters every time
    _, labels, centres = cv2.kmeans(
        sample, 4, None, (cv2.TERM_CRITERIA_EPS + cv2.TERM_CRITERIA_MAX_ITER, 20, 1.0),
        3, cv2.KMEANS_PP_CENTERS,
    )
    counts = np.bincount(labels.ravel(), minlength=4)
    nearest = np.argmin(np.stack([to_background] + [_distance(lab, c) for c in centres]), axis=0) - 1

    # The solder mask is usually the commonest colour, but a grey of
    # parts or of the backdrop can be as common: try every large cluster
    # and keep the box that its colour fills best and least beyond. A
    # backdrop's colour gives a box around the board's, so a box nearly as
    # good lying inside the best one is the board.
    found = []
    for index in np.argsort(-counts):
        if counts[index] < 0.15 * len(sample):
            break
        own = (nearest == index).astype(np.float32)
        box = _box_for_colour(image, lab, to_background, centres[index], own)
        if box is not None:
            found.append(box)
    if not found:
        return None
    best = max(found, key=lambda box: box[0])
    inner = [box for box in found
             if box[0] >= 0.75 * best[0] and _inside(box[3], best[3])]
    best = min(inner, key=lambda box: (box[3][2] - box[3][0]) * (box[3][3] - box[3][1]))
    _, angle, rotation, (x0, y0, x1, y1) = best

    board = cv2.warpAffine(image, rotation, (width, height), flags=cv2.INTER_LINEAR,
                           borderMode=cv2.BORDER_REPLICATE)[y0:y1, x0:x1]
    back = cv2.invertAffineTransform(rotation)
    corners = cv2.transform(np.float32([[[x0, y0], [x1, y0], [x1, y1], [x0, y1]]]), back)[0]

    return {
        "board_image": np.ascontiguousarray(board), "located_by": "detected",
        "angle_deg": -float(angle),
        "corners_px": [[round(float(x), 1), round(float(y), 1)] for x, y in corners],
        "rectangularity": None, "warnings": [],
    }


def _locate_by_edges(image: np.ndarray) -> Optional[dict]:
    """Recover a rectangular assembly when shadows or texture break the colour mask."""
    height, width = image.shape[:2]
    if min(height, width) < 32:
        return None
    # Work at a consistent scale for line detection only. Always crop the
    # original so resolution checks still use the native pixel count.
    scale = min(1.5, 1024 / max(height, width))
    small = cv2.resize(image, None, fx=scale, fy=scale,
                       interpolation=cv2.INTER_AREA if scale <= 1 else cv2.INTER_CUBIC)
    gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
    lines = cv2.createLineSegmentDetector().detect(gray)[0]
    if lines is None:
        return None

    # Discard short texture edges. Join nearby segments for grouping only,
    # then measure the original segments so the crop doesn't grow.
    length = max(10, round(max(gray.shape) * 0.022))
    edges = np.zeros_like(gray)
    for x, y, u, v in lines.reshape(-1, 4):
        if math.hypot(x - u, y - v) >= length:
            cv2.line(edges, (round(x), round(y)), (round(u), round(v)), 255)
    gap = round(max(gray.shape) * 0.04) | 1
    groups = cv2.dilate(edges, np.ones((gap, gap), np.uint8))
    _, labels, stats, _ = cv2.connectedComponentsWithStats(groups)
    candidates = []
    for label in range(1, len(stats)):
        if stats[label, cv2.CC_STAT_AREA] < 0.02 * gray.size:
            continue
        points = cv2.findNonZero((labels == label).astype(np.uint8) & edges)
        centre, (w, h), angle = cv2.minAreaRect(points)
        if w * h < 0.05 * gray.size or cv2.contourArea(cv2.convexHull(points)) < 0.90 * w * h:
            continue
        if abs(angle) > 45:
            angle -= math.copysign(90, angle)
            w, h = h, w
        rotation = cv2.getRotationMatrix2D(centre, angle, 1)[:, :2]
        offsets = np.array([[-1, -1], [1, -1], [1, 1], [-1, 1]]) * (w / 2, h / 2)
        corners = offsets @ rotation + centre
        if np.any(corners < 2) or np.any(corners >= np.array(gray.shape[::-1]) - 2):
            continue

        # Require actual line coverage on each side, even where a connector
        # interrupts the outline. A hull alone can bridge an entire missing side.
        xy = (points.reshape(-1, 2) - centre) @ rotation.T
        band = 0.065 * min(w, h)

        def supported(axis, side, span):
            along = xy[np.abs(xy[:, axis] - side) <= band, 1 - axis]
            return np.unique(np.rint(along)).size >= 0.20 * span

        if not all(supported(axis, sign * size / 2, span)
                   for axis, size, span in ((0, w, h), (1, h, w)) for sign in (-1, 1)):
            continue
        # A component inside an already cropped board can also have four
        # straight sides. Require a change in brightness or surface texture
        # between the candidate and its immediate surroundings.
        mask = np.zeros_like(gray)
        cv2.fillConvexPoly(mask, np.rint(corners).astype(np.int32), 255)
        ring = cv2.dilate(mask, np.ones((gap, gap), np.uint8)) > mask
        inside = mask > 0
        if abs(np.median(gray[inside]) - np.median(gray[ring])) < 25:
            texture = cv2.absdiff(gray, cv2.GaussianBlur(gray, (7, 7), 1.5))
            if np.median(texture[ring]) < 2 * max(2, np.median(texture[inside])):
                continue
        candidates.append((centre, (w, h), angle, corners))

    if len(candidates) != 1:
        return None
    centre, size, angle, corners = candidates[0]
    return {
        "board_image": straighten(image, tuple(v / scale for v in centre),
                                  tuple(v / scale for v in size), angle),
        "located_by": "detected", "angle_deg": angle,
        "corners_px": np.round(corners.astype(float) / scale, 1).tolist(),
        "rectangularity": None, "warnings": [],
    }


def _texture_outline(image, min_confidence):
    """Separate a smooth PCB from a similarly coloured woven belt by local texture."""
    h, w = image.shape[:2]
    scale = min(1.0, 1100 / max(h, w))
    gray = cv2.cvtColor(cv2.resize(image, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA),
                        cv2.COLOR_BGR2GRAY)
    detail = cv2.absdiff(gray, cv2.GaussianBlur(gray, (7, 7), 1.4))
    texture = cv2.blur(detail.astype(np.float32), (11, 11))
    rim = max(5, min(gray.shape) // 30)
    sides = (texture[:rim], texture[-rim:], texture[:, :rim], texture[:, -rim:])
    floor = min(np.percentile(side, 20) for side in sides)
    if floor < 4:
        return None
    smooth = (texture < 0.60 * floor).astype(np.uint8) * 255
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (19, 19))
    smooth = cv2.morphologyEx(smooth, cv2.MORPH_CLOSE, kernel)
    contours, _ = cv2.findContours(smooth, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    if sum(cv2.contourArea(c) > 0.05 * gray.size for c in contours) != 1:
        return None
    return _mask_outline(image, smooth, scale, min_confidence)


def _adaptive_outline(image, min_confidence):
    """Model a gradual backdrop colour change from samples along all four borders."""
    h, w = image.shape[:2]
    scale = min(1.0, 960 / max(h, w))
    small = cv2.resize(image, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    lab = _lab(cv2.GaussianBlur(small, (7, 7), 1.5))
    rows, cols = lab.shape[:2]
    rim = max(2, min(rows, cols) // 50)
    border = np.ones((rows, cols), bool)
    border[rim:-rim, rim:-rim] = False
    y, x = np.nonzero(border)
    samples = lab[border]
    coords = np.column_stack((x / cols, y / rows, np.ones(len(y))))
    fit = np.linalg.lstsq(coords, samples, rcond=None)[0]
    error = np.linalg.norm(samples - coords @ fit, axis=1)
    keep = error <= np.percentile(error, 80)
    fit = np.linalg.lstsq(coords[keep], samples[keep], rcond=None)[0].astype(np.float32)
    predicted = (fit[2] + (np.arange(cols, dtype=np.float32)[:, None] / cols) * fit[0]
                 + (np.arange(rows, dtype=np.float32)[:, None, None] / rows) * fit[1])
    distance = _distance(lab, predicted)
    # Limit the effect of shadows, dust and texture on the cutoff.
    cutoff = np.clip(np.percentile(distance[border], 95) + 6, 14, 45)
    mask = (distance > cutoff).astype(np.uint8) * 255
    return _mask_outline(image, mask, scale, min_confidence)


def _mask_outline(image, mask, scale, min_confidence):
    h, w = image.shape[:2]
    rows, cols = mask.shape
    boundary = estimate_boundary(
        cv2.cvtColor(mask, cv2.COLOR_GRAY2BGR), max(4, min(rows, cols) / 40),
        (0, 0), [0, 0, 0], COLOUR_DISTANCE, min_confidence, 0.0,
    )
    if boundary.status != "ok":
        return None
    corners = np.float32(boundary.corners_px) / scale
    if cv2.contourArea(corners) < 0.05 * h * w or np.any(corners < 1) or np.any(corners >= (w-1, h-1)):
        return None
    return _rectify(image, corners, boundary.angle_deg, boundary.rectangularity)


def _rectify(image, corners, angle, rectangularity, *, edge_coordinates=False):
    """Map the four observed corners to a rectangle without imposing a design's size."""
    corners = np.float32(corners)
    sides = np.linalg.norm(np.roll(corners, -1, axis=0) - corners, axis=1)
    w, h = np.rint((sides[:2] + sides[2:]) / 2).astype(int)
    if min(w, h) < 2 or not cv2.isContourConvex(corners) or np.any(
        np.minimum(sides[:2], sides[2:]) < 0.75 * np.maximum(sides[:2], sides[2:])
    ):
        raise GoldenImageError("board_unclear", "Excessive perspective. Photograph the PCB from directly above.")
    target = np.float32([[0, 0], [w-1, 0], [w-1, h-1], [0, h-1]])
    if edge_coordinates:
        target += np.float32([[-.5, -.5], [.5, -.5], [.5, .5], [-.5, .5]])
    transform = cv2.getPerspectiveTransform(corners, target)
    return {
        "board_image": cv2.warpPerspective(image, transform, (int(w), int(h))),
        "located_by": "detected", "angle_deg": angle,
        "corners_px": corners.astype(float).round(1).tolist(),
        "rectangularity": rectangularity, "warnings": [],
    }


def _mask_side(image, start, end, radius, band):
    """Fit the first solder-mask transition along native pixel rows or columns."""
    dx, dy = end - start
    horizontal = abs(dx) > abs(dy)
    if horizontal:
        a, b, sign = start, end, np.sign(dx)
    else:
        a, b, sign = start[::-1], end[::-1], -np.sign(dy)
    lo, hi = sorted((a[0], b[0]))
    margin = .06 * (hi - lo)
    x = np.arange(math.ceil(lo + margin), math.floor(hi - margin) + 1, dtype=np.float32)
    if len(x) < 8:
        return None
    predicted = a[1] + (x - a[0]) * (b[1] - a[1]) / (b[0] - a[0])
    y = np.rint(predicted[:, None]) + sign * np.arange(-radius, radius + 1, dtype=np.float32)
    x_grid = np.broadcast_to(x[:, None], y.shape)
    u, v = (x_grid, y) if horizontal else (y, x_grid)
    samples = cv2.remap(image, u, v, cv2.INTER_NEAREST)
    hue, sat, value = cv2.split(cv2.cvtColor(samples, cv2.COLOR_BGR2HSV))
    # JPEG subsamples colour. Measure the midpoint of the chroma transition
    # rather than taking the first faintly tinted pixel on the belt.
    chroma = np.where(band[hue] & (value >= 35), sat.astype(np.float32) * value / 255, 0)
    level = .5 * np.median(chroma.max(axis=1))
    if level < 5:
        return None
    hit = (chroma >= level).argmax(axis=1)
    idx = np.arange(len(x))
    before, after = chroma[idx, hit - 1], chroma[idx, hit]
    edge = y[idx, hit] - sign * (after - level) / np.maximum(after - before, 1)
    good = hit > 0
    # Reject local interruptions from fittings and traces, keeping support
    # across the length of the edge as the fit tightens.
    for tolerance in (max(2., radius * .5), max(1.5, radius * .12)):
        if good.mean() < .5 or np.ptp(x[good]) < .65 * (hi - lo):
            return None
        slope, offset = np.polyfit(x[good], edge[good], 1)
        good = (hit > 0) & (abs(edge - (slope * x + offset)) <= tolerance)
    if good.mean() < .5 or np.ptp(x[good]) < .65 * (hi - lo):
        return None
    slope, offset = np.polyfit(x[good], edge[good], 1)
    return np.array([slope, -1, offset] if horizontal else [-1, slope, offset])


def _conveyor_outline(image, expected_aspect, min_confidence, *, multiple_only=False):
    """Find separate solder-mask regions even when the belt crosses the frame."""
    h, w = image.shape[:2]
    scale = min(1., 960 / max(h, w))
    small = cv2.resize(image, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    hue, sat, value = cv2.split(cv2.cvtColor(small, cv2.COLOR_BGR2HSV))
    rows, cols = hue.shape
    cutoff, _ = cv2.threshold(sat, 0, 255, cv2.THRESH_BINARY | cv2.THRESH_OTSU)
    cutoff = np.clip(cutoff, 35, 95)
    coloured = (sat >= cutoff) & (value >= 35)
    # Learn the dominant hues from this capture. Hue wraps around at red.
    hist = np.bincount(hue[coloured], minlength=180)
    bins = np.arange(180)
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5))
    candidates = []
    for _ in range(4):
        peak = np.convolve(np.pad(hist, 5, mode="wrap"), np.ones(11), "valid").argmax()
        delta = abs((bins - peak + 90) % 180 - 90)
        band = delta <= 12
        if hist[band].sum() < .015 * hue.size:
            break
        hist[band] = 0
        mask = np.uint8(coloured & band[hue]) * 255
        # Break thin wires first, then bridge holes in the PCB markings.
        clean = cv2.morphologyEx(mask, cv2.MORPH_OPEN, kernel)
        clean = cv2.morphologyEx(clean, cv2.MORPH_CLOSE, kernel, iterations=2)
        contours, _ = cv2.findContours(clean, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        for contour in contours:
            area = cv2.contourArea(contour)
            if area < .04 * hue.size:
                continue
            x, y, cw, ch = cv2.boundingRect(contour)
            if min(x, y, cols-x-cw, rows-y-ch) < 1:
                continue  # A partial board or a fixture cut off by the frame.
            rect = cv2.minAreaRect(contour)
            rectangularity = area / np.prod(rect[1])
            if rectangularity < max(.8, min_confidence):
                continue
            hull = cv2.convexHull(contour, clockwise=False)
            quad = cv2.approxPolyDP(hull, .018 * cv2.arcLength(hull, True), True)
            points = quad.reshape(4, 2) if len(quad) == 4 else cv2.boxPoints(rect)
            # Start with the edge pointing most nearly to the right.
            edges = np.roll(points, -1, axis=0) - points
            lengths = np.linalg.norm(edges, axis=1)
            first = np.argmax(edges[:, 0] / lengths)
            points = np.roll(points, -first, axis=0)
            lengths = np.roll(lengths, -first)
            if np.any(np.minimum(lengths[:2], lengths[2:]) < .75 * np.maximum(lengths[:2], lengths[2:])):
                continue
            bw, bh = (lengths[:2] + lengths[2:]) / 2
            centre = points.mean(axis=0) / (cols, rows)
            score = rectangularity + np.sqrt(area / hue.size) - np.linalg.norm(centre - .5)
            if expected_aspect and expected_aspect > 0:
                # Proportions are evidence for choosing an object, never a
                # substitute for measuring the four edges at full resolution.
                error = abs(abs(math.log(bw / bh)) - abs(math.log(expected_aspect)))
                score -= min(error, .5)
            candidates.append((score, points, rectangularity, band))
    if not candidates or (multiple_only and len(candidates) < 2):
        return None
    _, points, rectangularity, band = max(candidates, key=lambda item: item[0])
    corners = np.float32((points + .5) * (w / cols, h / rows) - .5)
    # Follow the first transition into solder mask, even when a white
    # legend or an inner copper trace has a stronger gradient than the edge.
    lengths = np.linalg.norm(np.roll(corners, -1, axis=0) - corners, axis=1)
    radius = int(np.clip(.06 * min(lengths), 5, 72))
    # Re-sample from the fitted sides once. Rounded contour corners can
    # otherwise change the sampled rows after a quarter turn on small frames.
    initial = corners
    for _ in range(2):
        lines = [_mask_side(image, a, b, radius, band)
                 for a, b in zip(corners, np.roll(corners, -1, axis=0))]
        if any(line is None for line in lines):
            break
        refined = _outline(lines, initial, 1.3 * radius, (w, h))
        if refined is None:
            break
        corners = np.float32(refined)
    dx, dy = corners[1] - corners[0]
    found = _rectify(image, corners, math.degrees(math.atan2(dy, dx)), float(rectangularity),
                     edge_coordinates=True)
    found["mask_edges"] = corners is not initial
    return found


def _check_crop(image):
    # Long belt edges alone can pass the layout test. A tight crop should
    # have a common substrate colour on all four sides and in the interior.
    view = cv2.resize(image, (160, 160), interpolation=cv2.INTER_AREA)
    centre = view[60:100, 60:100]
    substrate = np.median(centre, axis=(0, 1))
    background, _ = _border_background(view)
    sides = (view[:8], view[-8:], view[:, :8], view[:, -8:])
    if not any(_colour_share(centre, colour) >= .15 and
               all(_colour_share(side, colour) >= .15 for side in sides)
               for colour in (substrate, background)):
        raise GoldenImageError("board_unclear", "Could not isolate a complete PCB. "
                               "Centre the board with all four edges visible or upload a tight crop.")
    _require_layout(image)


def _coarse_board(image: np.ndarray, min_confidence: float, expected_aspect=None,
                  raw_capture=False) -> dict:
    """
    The board in the image: cut out and straightened. Raises
    GoldenImageError when no whole, rectangular board can be found.

    A mixed border can indicate a conveyor scene or a pre-cropped board.
    A uniform border usually permits direct background subtraction.
    A raw camera capture (raw_capture) is never taken as already cropped:
    the whole image is not returned as the board.
    """

    height, width = image.shape[:2]
    background, unlike = _border_background(image)

    if unlike > CROPPED_BORDER_SHARE:
        candidate = (_conveyor_outline(image, expected_aspect, min_confidence)
                     or _adaptive_outline(image, min_confidence) or _texture_outline(image, min_confidence))
        if candidate is not None:
            return candidate
        if not raw_capture:
            _check_crop(image)
            return _cropped(image)
        # On the conveyor a mixed border is the belt, platform, pads and
        # fixtures, not the board: continue with the boundary detection below.

    # estimate_boundary works in mm; give it a nominal scale so its
    # smoothing suits the image size, and convert back to pixels.
    nominal = max(4.0, min(height, width) / 40.0)
    boundary = estimate_boundary(
        image, nominal, (0.0, 0.0), background, COLOUR_DISTANCE,
        min_confidence=min_confidence, scale_uncertainty=0.0,
    )

    # Background subtraction keeps only the largest object. When it is
    # small enough for other boards to fit, compare separate candidates.
    simple = boundary.status == "ok" and _colour_share(boundary.board_image, background) < BOARD_IS_BACKGROUND
    if not simple or boundary.board_image.size < .5 * image.size:
        candidate = _conveyor_outline(image, expected_aspect, min_confidence, multiple_only=simple)
        if candidate is not None:
            return candidate

    if simple:

        found = boundary.board_image.shape[0] * boundary.board_image.shape[1]
        if found < 0.05 * height * width:
            raise GoldenImageError(
                "board_not_found",
                "Only a small object was found; the board should fill most of the image",
            )

        # Preserve the original resampling for square-on photographs.
        corners = np.float32(boundary.corners_px)
        edges = np.roll(corners, -1, axis=0) - corners
        unit = edges / np.linalg.norm(edges, axis=1, keepdims=True)
        if np.max(np.abs((unit * np.roll(unit, -1, axis=0)).sum(axis=1))) > 0.01:
            return _rectify(image, corners, boundary.angle_deg, boundary.rectangularity)
        return {
            "board_image": boundary.board_image, "located_by": "detected",
            "angle_deg": boundary.angle_deg or 0.0,
            "corners_px": boundary.corners_px,
            "rectangularity": boundary.rectangularity, "warnings": [],
        }

    if boundary.status in ("low_confidence", "not_found"):
        by_edges = _locate_by_edges(image)
        adaptive = _adaptive_outline(image, min_confidence)
        if adaptive is not None:
            # A colour contour around one component must not displace a
            # larger assembly supported by straight edges on all four sides.
            if by_edges is None or (adaptive["rectangularity"] > 0.98 and
                    adaptive["board_image"].size >= 0.9 * by_edges["board_image"].size):
                return adaptive
        if by_edges is not None:
            return by_edges

    textured = _texture_outline(image, min_confidence)
    if textured is not None:
        return textured

    # The outline is broken (dark parts on a dark background, connectors
    # overhanging the edge): find the board by its own colour.
    by_colour = _locate_by_colour(image, background)
    if by_colour is not None:
        return by_colour

    share = _colour_share(image, background)
    if share > 0.8 and boundary.status in ("incomplete", "unsupported"):
        raise GoldenImageError("board_cut_off", "Only part of the board is visible. Leave a margin around all four sides.")
    if share >= BOARD_IS_BACKGROUND and not raw_capture:
        # Sparse scratches and fabric can have high sharpness even in
        # an empty frame. Require some long structural edges in this case.
        _check_crop(image)
        # No board outline inside, yet the border colour covers much of
        # the image: most likely the board's own colour (the image is
        # cropped to the board). Said, so a wrong guess is seen.
        return _cropped(image, [
            "No board outline was found, so the whole image is taken as the "
            "board. Check the preview: if it shows background around the "
            "board, crop the image to the board's outline and upload it again"
        ])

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


def _require_layout(image):
    scale = min(1.0, 800 / max(image.shape))
    view = cv2.resize(image, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    lines = cv2.createLineSegmentDetector().detect(cv2.cvtColor(view, cv2.COLOR_BGR2GRAY))[0]
    if lines is None or np.count_nonzero(
        np.linalg.norm(np.diff(lines.reshape(-1, 2, 2), axis=1), axis=2) > 0.05 * max(view.shape)
    ) < 3:
        raise GoldenImageError("board_not_found", "No clear PCB outline or layout found. Check the framing and focus.")


def _side_line(image, start, end, radius):
    """Measure the dominant edge along one side, ignoring short protrusions."""
    direction = (end - start) / np.linalg.norm(end - start)
    normal = np.array([-direction[1], direction[0]])
    along = np.linspace(.06, .94, 112, dtype=np.float32)
    origins = start + along[:, None] * (end - start)
    offsets = np.arange(-radius-2, radius+3, dtype=np.float32)
    points = origins[:, None] + offsets[:, None] * normal
    samples = cv2.remap(image, points, None, cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
    smooth = cv2.GaussianBlur(samples.astype(np.float32), (5, 1), 1)
    gradient = np.linalg.norm(smooth[:, 2:] - smooth[:, :-2], axis=2)
    i = np.arange(len(along))
    j = 1 + gradient[:, 1:-1].argmax(axis=1)
    left, peak, right = (gradient[i, j + step] for step in (-1, 0, 1))
    # Interpolate the peak of each normal profile between pixel centres.
    shift = .5 * (right-left) / np.maximum(2*peak-left-right, 1e-4)
    distance = offsets[j+1] + shift
    usable = peak >= 12
    if usable.sum() < 55:
        return None
    # A connector can be the strongest edge locally. Only accept a straight
    # line supported along the majority of the board, including both ends.
    samples = origins + distance[:, None] * normal
    vx, vy, x, y = cv2.fitLine(samples[usable], cv2.DIST_WELSCH, 0, .01, .001).ravel()
    n = np.array([-vy, vx])
    good = usable & (np.abs((samples - [x, y]) @ n) <= 1.75)
    if good.sum() < 55 or np.ptp(along[good]) < .65 or abs(n @ direction) > .065:
        return None
    vx, vy, x, y = cv2.fitLine(samples[good], cv2.DIST_L2, 0, .01, .001).ravel()
    return np.array([-vy, vx, vy*x - vx*y])


class _SideFit(NamedTuple):
    offset: float
    slope: float
    inliers: np.ndarray
    line: np.ndarray


def _substrate_lines(image, start, end, radius):
    """Recover an interrupted side from exposed sections near either corner.

    Return lines in preference order. A raised header can occupy more than
    half the side, leaving only a shorter parallel section of substrate.
    """
    length = np.linalg.norm(end - start)
    direction = (end - start) / length
    normal = np.array([-direction[1], direction[0]])  # inward, clockwise corners
    along = np.linspace(.06, .94, 192, dtype=np.float32)
    origins = start + along[:, None] * (end - start)
    offsets = np.arange(-radius-5, radius+6, dtype=np.float32)
    samples = cv2.remap(image, origins[:, None] + offsets[:, None] * normal,
                        None, cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
    smooth = cv2.GaussianBlur(samples.astype(np.float32), (0, 0),
                              max(1, radius * .04), sigmaY=2.5)
    step = max(1, round(radius * .05))
    gradient = np.linalg.norm(smooth[:, 2*step:] - smooth[:, :-2*step], axis=2)
    positions = offsets[step:-step]
    # Prefer the outer transition when a bright rim gives two similar peaks.
    peaks = ((gradient == cv2.dilate(gradient, np.ones((1, 5), np.uint8)))
             & (positions >= -.4 * radius) & (positions <= radius))
    cutoff = np.maximum(26, .9 * (gradient * peaks).max(axis=1, keepdims=True))
    j = (peaks & (gradient >= cutoff)).argmax(axis=1)
    usable = j > 0
    i = np.arange(len(j))
    j = np.clip(j, 1, gradient.shape[1]-2)
    left, peak, right = (gradient[i, j+k] for k in (-1, 0, 1))
    distance = positions[j] + .5 * (right-left) / np.maximum(2*peak-left-right, 1e-4)
    x = along - .5
    tolerance = max(1.6, radius * .06)

    def fit(region, separation):
        # Median pairwise slope resists outliers. Refit on inliers across
        # the entire side, including separated sections of the same edge.
        u, v = x[usable & region], distance[usable & region]
        dx = u[:, None] - u
        pairs = dx > separation
        if not pairs.any():
            return None
        slope = np.median((v[:, None] - v)[pairs] / dx[pairs])
        mid = np.median(v - slope*u)
        for _ in range(3):
            good = usable & (np.abs(distance - mid - slope*x) < tolerance)
            if good.mean() < .18:
                return None
            slope, mid = np.polyfit(x[good], distance[good], 1)
        if abs(slope) > .055 * length or abs(mid) + .5*abs(slope) > 1.3 * radius:
            return None
        n = normal - direction * (slope / length)
        line = np.append(n, -n @ ((start + end) / 2) - mid)
        return _SideFit(mid, slope, good, line)

    def stepped(outer, inner):
        return (inner.offset - outer.offset > 4 * tolerance
                and abs(outer.offset) < .5 * radius
                and abs(outer.slope - inner.slope) < .035 * length
                and (outer.inliers | inner.inliers).mean() > .65)

    first, last = fit(x < -.12, .12), fit(x > .12, .12)
    if first is not None and last is not None:
        outer, inner = sorted((first, last), key=lambda item: item.offset)
        if (stepped(outer, inner)
                and (first.inliers & (x < -.12)).mean() > .20
                and (last.inliers & (x > .12)).mean() > .20):
            return [inner.line, outer.line]

    # A central connector leaves two short strips of exposed substrate.
    ends = fit(np.abs(x) > .32, .6)
    if (ends is not None and (ends.inliers & (x < -.2)).mean() > .09
            and (ends.inliers & (x > .2)).mean() > .09):
        centre = fit(np.abs(x) < .15, .10)
        if centre is not None and stepped(centre, ends):
            return [ends.line, centre.line]

    # A single line must have support at both ends. Avoid fitting a diagonal
    # across two different levels of a stepped edge.
    full = fit((np.abs(x) > .15) & (np.abs(distance) < .75 * radius), .45)
    if full is not None and full.inliers.mean() > .45 and np.ptp(x[full.inliers]) > .65:
        return [full.line]
    return []


def _outline(lines, corners, limit, image_size):
    intersections = np.array([np.cross(lines[i-1], line) for i, line in enumerate(lines)])
    if np.any(np.abs(intersections[:, 2]) < 1e-5):
        return None
    refined = intersections[:, :2] / intersections[:, 2:]
    if (np.any(refined < 0) or np.any(refined >= image_size)
            or np.max(np.abs(refined - corners)) > limit
            or not cv2.isContourConvex(np.float32(refined))):
        return None
    return refined


def locate_board(image: np.ndarray, min_confidence: float = 0.8, *,
                 expected_aspect=None, allow_turns=False, raw_capture=False) -> dict:
    """Refine the selected outline on the original photo at native resolution."""
    found = _coarse_board(image, min_confidence, expected_aspect, raw_capture)
    if found["located_by"] == "cropped" or found.pop("mask_edges", False):
        return found
    corners = np.float32(found["corners_px"])
    radius = int(np.clip(min(found["board_image"].shape[:2]) * .058, 4, 72))
    options = []
    for a, b in zip(corners, np.roll(corners, -1, axis=0)):
        line = _side_line(image, a, b, radius)
        choices = _substrate_lines(image, a, b, radius)
        if line is not None and len(choices) < 2:
            choices = [line]
        options.append(choices or [np.cross(np.append(a, 1), np.append(b, 1))])

    # Dimensions can disambiguate observed edges only. Never manufacture
    # a missing side from the entered size or stretch a crop to that size.
    candidates = []
    for lines in product(*options):
        outline = _outline(lines, corners, 1.3 * radius, image.shape[1::-1])
        if outline is not None:
            candidates.append(outline)
    if not candidates:
        return found
    refined = candidates[0]
    if expected_aspect and math.isfinite(expected_aspect) and len(candidates) > 1:
        def mismatch(points):
            lengths = np.linalg.norm(np.roll(points, -1, axis=0) - points, axis=1)
            w, h = np.rint((lengths[:2] + lengths[2:]) / 2)
            ratio = w / h
            error = abs(ratio / expected_aspect - 1)
            return min(error, abs(ratio * expected_aspect - 1)) if allow_turns else error

        if mismatch(refined) > ASPECT_TOLERANCE:
            best = min(candidates, key=mismatch)
            if mismatch(best) <= ASPECT_TOLERANCE:
                refined = best
    if np.max(np.abs(refined - corners)) < .15:
        return found
    # Edge locations describe pixel boundaries. Warp the first and last
    # pixel centres, otherwise even an exact rectangle is stretched by 1 px.
    sides = np.roll(refined, -1, axis=0) - refined
    angle = math.degrees(math.atan2(*((sides[0] - sides[2])[::-1])))
    result = _rectify(image, refined, angle, found["rectangularity"], edge_coordinates=True)
    if refined is not candidates[0]:
        result["warnings"].append(
            "Several edges were visible. The selected outline matches the supplied proportions. "
            "Check the preview for protruding connectors."
        )
    return result


# --------------------------------------------------------------- scale

def resolve_scale(board_px, width_mm=None, height_mm=None) -> Optional[dict]:
    """
    Board size in mm and the image's px/mm along x and y, from the typed
    size; None when no side is typed. An image's pixels have no physical
    size, so the scale is never guessed from pixels or a file's dpi.

    Both sides (every golden image): the board's proportions in the image
    must match them within ASPECT_TOLERANCE, else GoldenImageError
    ("size_mismatch"); the image is never stretched to fit. One side (a
    photo for inspection): the other follows from the image, with a
    warning.
    """

    width_px, height_px = board_px
    warnings = []

    for name, value in (("width_mm", width_mm), ("height_mm", height_mm)):
        if value is not None and not (math.isfinite(value) and value > 0):
            raise GoldenImageError("invalid_value", f"{name} must be greater than 0")

    if width_mm is not None and height_mm is not None:
        sx, sy = width_px / width_mm, height_px / height_mm
        image_ratio, pcb_ratio = width_px / height_px, width_mm / height_mm
        error = abs(image_ratio - pcb_ratio) / pcb_ratio
        if error > ASPECT_TOLERANCE:
            raise GoldenImageError(
                "size_mismatch",
                f"The board in the image is {width_px} x {height_px} px "
                f"(proportions {image_ratio:.3f}), which does not match "
                f"{width_mm:g} x {height_mm:g} mm ({pcb_ratio:.3f}): "
                f"{100 * error:.1f}% off, more than the "
                f"{100 * ASPECT_TOLERANCE:g}% allowed. Check the dimensions and "
                "photograph the whole PCB from directly above.",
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

    return None


def full_detail_px_per_mm(camera: CameraConfig) -> float:
    """Detail at which a golden image is as sharp as what it is compared
    with: the camera's own frames, or the comparison resolution if that
    is lower."""

    return min(camera.native_px_per_mm, camera.canonical_px_per_mm)


def analyse_golden(image: np.ndarray, camera: CameraConfig,
                   width_mm=None, height_mm=None,
                   min_confidence: float = 0.8, allow_turns: bool = False,
                   calibration: Optional[CameraCalibration] = None,
                   design_aspect: Optional[float] = None,
                   raw_capture: bool = False,
                   camera_roi: Optional[CameraROI] = None) -> GoldenAnalysis:
    """
    Locates the board (locate_board), checks its proportions against the
    typed size and measures the native pixel density for resampling.
    A golden image always comes with its width and
    height (the backend requires them). A photo for inspection may come
    without: it is then returned unmeasured, its proportions known, and
    is mapped onto its design's registered size once identified.
    Problems with the image raise GoldenImageError.

    raw_capture: a raw ESP32-CAM frame. The board is searched only inside
    camera_roi (when set) and the whole frame is never taken as the board.
    corners_px and image_px stay in the full frame's coordinates.
    """

    if image is None or image.ndim != 3 or image.shape[2] != 3 or min(image.shape[:2]) < 2:
        raise GoldenImageError("invalid_image", "The file could not be read as a colour image")

    corrected = calibration is not None and calibration.image_size == image.shape[1::-1]
    if corrected:
        image = undistort(image, calibration)
    if width_mm and height_mm and width_mm > 0 and height_mm > 0:
        design_aspect = width_mm / height_mm
    # The ROI is cut from the lens-corrected frame (calibration is for the
    # full frame), and the outline is shifted back to that frame below.
    roi = camera_roi.box(image.shape) if raw_capture and camera_roi is not None else None
    search = image
    if roi:
        x0, y0, x1, y1 = roi
        search = np.ascontiguousarray(image[y0:y1, x0:x1])
    located = locate_board(search, min_confidence, expected_aspect=design_aspect,
                           allow_turns=allow_turns or bool(width_mm and height_mm),
                           raw_capture=raw_capture)
    if roi:
        located["corners_px"] = (np.float64(located["corners_px"]) + (x0, y0)).round(2).tolist()
    elif raw_capture and camera_roi is not None:
        located["warnings"].append(
            f"Camera ROI skipped: the photo is {image.shape[1]} x {image.shape[0]} px, and the ROI "
            f"is set for {camera_roi.reference_px[0]} x {camera_roi.reference_px[1]} px framing.")
    if corrected:
        # The dashboard draws the outline over the original uploaded photo.
        k = calibration.camera_matrix
        rays = cv2.undistortPoints(np.float64(located["corners_px"]), k, None).reshape(-1, 2)
        raw, _ = cv2.projectPoints(np.column_stack((rays, np.ones(4))), np.zeros(3),
                                   np.zeros(3), k, calibration.dist_coeffs)
        located["corners_px"] = raw.reshape(-1, 2).round(2).tolist()
    elif calibration is not None:
        located["warnings"].append("Photo resolution differs from camera calibration. Lens correction skipped.")
    board = located["board_image"]
    board_px = (board.shape[1], board.shape[0])

    # Validate in the entered coordinate system so the same 3% tolerance
    # applies to a board in either orientation, including at the cutoff.
    sideways = (width_mm and height_mm and width_mm > 0 and height_mm > 0
                and (width_mm > height_mm) != (board_px[0] > board_px[1])
                and abs(board_px[0] / board_px[1] / width_mm * height_mm - 1) > ASPECT_TOLERANCE)
    scale = resolve_scale(board_px[::-1] if sideways else board_px, width_mm, height_mm)
    if sideways:
        if allow_turns:
            # Inspection keeps the photo axes until the design matcher
            # determines which of the four orientations matches the traces.
            scale["width_mm"], scale["height_mm"] = height_mm, width_mm
            scale["px_per_mm_x"], scale["px_per_mm_y"] = scale["px_per_mm_y"], scale["px_per_mm_x"]
        else:
            # Registration defines the reference axes. Preserve the mapping
            # back to the uploaded image when turning the reference.
            board = cv2.rotate(board, cv2.ROTATE_90_CLOCKWISE)
            board_px = board_px[::-1]
            corners = located["corners_px"]
            located["corners_px"] = corners[-1:] + corners[:-1]
            located["warnings"].append("Rotated the reference 90 degrees clockwise to match the PCB dimensions.")
    if scale is None:
        scale = {"width_mm": None, "height_mm": None, "px_per_mm_x": None,
                 "px_per_mm_y": None, "scale_source": None}
        warnings = []
    else:
        warnings = scale.pop("warnings")
    warnings = list(located.get("warnings", [])) + warnings

    analysis = GoldenAnalysis(
        board_image=board, board_px=board_px,
        image_px=(image.shape[1], image.shape[0]),
        located_by=located["located_by"], angle_deg=located["angle_deg"],
        corners_px=located["corners_px"], rectangularity=located["rectangularity"],
        warnings=warnings, **scale,
    )

    if abs(analysis.angle_deg) > 0.2:
        analysis.warnings.append(
            f"The board was rotated {analysis.angle_deg:.1f} degrees in the image "
            "and has been straightened"
        )

    return analysis


# ---------------------------------------------------------- references

def board_at(analysis: GoldenAnalysis, px_per_mm: float) -> np.ndarray:
    """The board resampled to px_per_mm (square pixels)."""

    return resize_board(analysis.board_image, analysis.width_mm, analysis.height_mm, px_per_mm)


def resize_board(image, width_mm, height_mm, px_per_mm):
    size = (max(1, round(width_mm * px_per_mm)), max(1, round(height_mm * px_per_mm)))
    if size == image.shape[1::-1]:
        return image
    shrinking = size[0] * size[1] < image.shape[0] * image.shape[1]
    return cv2.resize(image, size, interpolation=cv2.INTER_AREA if shrinking else cv2.INTER_CUBIC)
