"""
Board boundary detection and size estimation (identification stage A).

Finds an unknown board on the fixture / belt in overview frames and
measures it, using only the calibrated camera (camera.mm_per_px, the
camera positions) and the colour of the empty fixture:

1. board_mask(): pixels that differ in colour from the fixture
   background (CIE Lab distance, lightness weighted down so lighting
   changes and shadows matter less), cleaned with morphology, and the
   largest blob filled, so dark parts on the board (ICs, holes) count as
   board.
2. frame_extent(): where the board starts and ends inside one frame,
   judged across the board's whole height. The overview scanner uses
   it to decide when to stop moving.
3. estimate_boundary(): the board's rotated rectangle in the stitched
   overview, converted to mm, with an uncertainty and a confidence,
   and the board cut out and straightened for identification.

A measurement is never made up: when the board is cut off, not found,
not rectangular or taller than the field of view, the estimate says so
in `status` and `reasons` and carries no size.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Optional, Sequence

import cv2
import numpy as np

# A frame shows a board only if some column holds at least this share
# of the frame's height in board pixels (a 2 x 2 mm blob does not).
_PRESENCE_FRACTION = 0.05

# A size estimate needs at least this rectangularity (blob area / area
# of its rotated rectangle); rounded corners and chips cost ~1-2 %.
_MIN_RECTANGULARITY = 0.9


def board_mask(
    image: np.ndarray,
    background_bgr: Sequence[int],
    colour_distance: float,
    px_per_mm: float,
    valid: Optional[np.ndarray] = None,
) -> np.ndarray:
    """
    uint8 mask (255 = board) of the largest blob that differs from the
    background colour, with its holes filled. `valid` marks pixels that
    were actually imaged (stitched overviews have uncovered corners);
    others count as background.
    """

    # Lab channels are bytes. Look up the 256 possible squared differences
    # instead of allocating two full RGB float arrays for a camera photo.
    channels = cv2.split(cv2.cvtColor(image, cv2.COLOR_BGR2LAB))
    background = cv2.cvtColor(
        np.uint8([[list(background_bgr)]]), cv2.COLOR_BGR2LAB
    )[0, 0].astype(np.float32)

    values = np.arange(256, dtype=np.float32)
    distance = cv2.LUT(channels[0], ((values - background[0]) * 0.5) ** 2)
    for channel, reference in zip(channels[1:], background[1:]):
        distance += cv2.LUT(channel, (values - reference) ** 2)
    del channels
    np.sqrt(distance, out=distance)
    distance = cv2.GaussianBlur(distance, (0, 0), max(0.5, 0.05 * px_per_mm))

    mask = (distance > colour_distance).astype(np.uint8) * 255

    if valid is not None:
        mask[~valid] = 0

    # Remove specks (belt texture, dust), close gaps along the edge.
    small = max(3, int(round(0.15 * px_per_mm)) | 1)
    large = max(3, int(round(0.6 * px_per_mm)) | 1)
    # Pad with background first: OpenCV's erosion treats the border as
    # foreground, which would glue a board to a nearby frame edge.
    pad = large
    mask = cv2.copyMakeBorder(mask, pad, pad, pad, pad, cv2.BORDER_CONSTANT, value=0)
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((small, small), np.uint8))
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((large, large), np.uint8))
    mask = mask[pad:-pad, pad:-pad]

    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    filled = np.zeros_like(mask)

    if contours:
        largest = max(contours, key=cv2.contourArea)
        # Ignore blobs too small to be a board (< 2 x 2 mm).
        if cv2.contourArea(largest) >= (2 * px_per_mm) ** 2:
            cv2.drawContours(filled, [largest], -1, 255, cv2.FILLED)

    return filled


@dataclass
class FrameExtent:
    """Where the board is inside one overview frame (frame pixels)."""

    board_present: bool
    first_column: Optional[int] = None
    last_column: Optional[int] = None
    width_px: int = 0
    # Background separates the board from the frame's left / right edge.
    left_edge_visible: bool = False
    right_edge_visible: bool = False
    # Board-free background between the board and the frame's left /
    # right border, over the board's whole height, in mm.
    background_left_mm: float = 0.0
    background_right_mm: float = 0.0
    # The board's last column, in mm from the frame's left border.
    right_mm: Optional[float] = None


def frame_extent(
    image: np.ndarray,
    px_per_mm: float,
    background_bgr: Sequence[int],
    colour_distance: float,
    edge_margin_mm: float,
    work_px_per_mm: float = 10.0,
) -> FrameExtent:
    """
    Board columns in one frame, judged over the board's own rows (its
    blob's top to bottom): a column is board when any board pixel lies
    in it there. Dark components close to the belt's colour (ICs,
    connectors) leave holes in the board's mask, and where they touch
    the frame border those holes are not filled; counting a column as
    board only above a share of the peak (as before) let such a cluster
    end the board early. Now the board ends only where no board pixel is
    left across its whole height: a few dark parts cannot end it on
    their own, while a skewed corner or an overhanging connector can only
    move the edge outwards (the sweep then takes a frame more, never one
    too few).

    An edge counts as visible only with at least edge_margin_mm of such
    board-free background between it and the frame border. Works on a
    copy reduced to work_px_per_mm, which is plenty to decide whether
    the camera must move on.
    """

    scale = min(1.0, work_px_per_mm / px_per_mm)
    small = cv2.resize(image, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    small_ppm = px_per_mm * scale

    mask = board_mask(small, background_bgr, colour_distance, small_ppm) > 0
    width = mask.shape[1]

    if float(mask.mean(axis=0).max()) < _PRESENCE_FRACTION:
        return FrameExtent(board_present=False, width_px=image.shape[1])

    rows = np.flatnonzero(mask.any(axis=1))
    band = mask[rows[0]:rows[-1] + 1]
    columns = np.flatnonzero(band.any(axis=0))
    first, last = int(columns[0]), int(columns[-1])
    margin = max(1, int(math.ceil(edge_margin_mm * small_ppm)))

    return FrameExtent(
        board_present=True,
        first_column=int(round(first / scale)),
        last_column=int(round(last / scale)),
        width_px=image.shape[1],
        left_edge_visible=first >= margin,
        right_edge_visible=last <= width - 1 - margin,
        background_left_mm=first / small_ppm,
        background_right_mm=(width - 1 - last) / small_ppm,
        right_mm=(last + 1) / small_ppm,
    )


@dataclass
class BoundaryEstimate:
    """
    The board as measured in the stitched overview.

    status: "ok"             size measured with enough confidence;
            "low_confidence" measured, but not reliably enough to use;
            "not_found"      no board in the overview;
            "incomplete"     the board runs off the overview (start or
                             end not imaged);
            "unsupported"    the board does not fit this machine (taller
                             than the field of view: it needs a Y axis).
    Sizes are None unless the board was measured. width_mm is along X
    (the scan direction) and height_mm along Y, as in registration.
    """

    status: str
    reasons: list[str] = field(default_factory=list)
    x_start_mm: Optional[float] = None
    x_end_mm: Optional[float] = None
    y_start_mm: Optional[float] = None
    y_end_mm: Optional[float] = None
    width_mm: Optional[float] = None
    height_mm: Optional[float] = None
    angle_deg: Optional[float] = None
    # One standard deviation, mm.
    width_uncertainty_mm: Optional[float] = None
    height_uncertainty_mm: Optional[float] = None
    confidence: float = 0.0
    rectangularity: Optional[float] = None
    # The board cut out of the overview and straightened, at the
    # overview's px/mm (for identification); None unless measured.
    board_image: Optional[np.ndarray] = field(default=None, repr=False)
    # Board outline in overview pixels (4 corners), for drawing.
    corners_px: Optional[list[list[float]]] = None

    @property
    def measured(self) -> bool:
        return self.width_mm is not None

    def to_dict(self) -> dict:
        def r(value, digits=3):
            return None if value is None else round(float(value), digits)

        return {
            "status": self.status,
            "reasons": self.reasons,
            "x_start_mm": r(self.x_start_mm),
            "x_end_mm": r(self.x_end_mm),
            "y_start_mm": r(self.y_start_mm),
            "y_end_mm": r(self.y_end_mm),
            "width_mm": r(self.width_mm),
            "height_mm": r(self.height_mm),
            "angle_deg": r(self.angle_deg),
            "width_uncertainty_mm": r(self.width_uncertainty_mm),
            "height_uncertainty_mm": r(self.height_uncertainty_mm),
            "confidence": r(self.confidence),
            "rectangularity": r(self.rectangularity, 4),
            "corners_px": self.corners_px,
        }


def estimate_boundary(
    overview: np.ndarray,
    px_per_mm: float,
    origin_mm: tuple[float, float],
    background_bgr: Sequence[int],
    colour_distance: float,
    min_confidence: float,
    scale_uncertainty: float,
    position_uncertainty_mm: float = 0.0,
    coverage: Optional[np.ndarray] = None,
    stitch_status: str = "ok",
) -> BoundaryEstimate:
    """
    Measures the board in a stitched overview (inspection/stitch.py):
    px_per_mm and origin_mm map overview pixels to machine mm.

    The uncertainty combines the edge localisation (+/- 1 px per edge),
    the calibration's relative scale error and, along X, the camera
    position error between the frames holding the two ends.
    """

    mask = board_mask(overview, background_bgr, colour_distance, px_per_mm, coverage)
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)

    if not contours:
        return BoundaryEstimate("not_found", ["No board found in the overview"])

    contour = max(contours, key=cv2.contourArea)
    height_px, width_px = mask.shape
    x, y, w, h = cv2.boundingRect(contour)

    # Which overview borders the board touches. Uncovered pixels count
    # as border too: the board runs into unimaged area there.
    edge = max(1, int(round(0.1 * px_per_mm)))
    touches_left = x <= edge
    touches_right = x + w >= width_px - edge
    if coverage is not None:
        columns = np.flatnonzero(coverage.any(axis=0))
        touches_left |= x <= columns[0] + edge
        touches_right |= x + w >= columns[-1] + 1 - edge

    if touches_left or touches_right:
        side = "start" if touches_left else "end"
        return BoundaryEstimate(
            "incomplete",
            [f"The board's {side} (X) is outside the imaged area"],
        )

    # Fit a straight line to each edge from its visible points only:
    # a slight skew can push corner tips of a board that nearly fills
    # the field of view out of the top / bottom of the frame, but the
    # edges between stay visible and still fix the board's size.
    # Only the outermost row counts as cut off: boards that nearly fill
    # the field of view keep their edges within a pixel or two of it.
    lines, clipped = _edge_lines(mask, (x, y, w, h), 0)

    if lines is None:
        return BoundaryEstimate(
            "unsupported",
            [
                "The board's top or bottom edge is outside the field of view "
                f"({height_px / px_per_mm:.1f} mm tall) along most of its length: "
                "the board is too tall for this camera and would need a Y axis "
                "(raster scan), which this machine lacks"
            ],
        )

    top, bottom, left, right = lines
    corners = np.array([
        _intersect(top, left), _intersect(top, right),
        _intersect(bottom, right), _intersect(bottom, left),
    ], dtype=np.float32)

    size_x = float(np.mean([
        np.linalg.norm(corners[1] - corners[0]), np.linalg.norm(corners[2] - corners[3])
    ]))
    size_y = float(np.mean([
        np.linalg.norm(corners[3] - corners[0]), np.linalg.norm(corners[2] - corners[1])
    ]))
    angle = float(np.degrees(np.arctan2(
        (corners[1] - corners[0])[1] + (corners[2] - corners[3])[1],
        (corners[1] - corners[0])[0] + (corners[2] - corners[3])[0],
    )))
    cx, cy = (float(v) for v in corners.mean(axis=0))

    # How well the fitted rectangle explains the blob, inside the image
    # (parts cut off by the frame are missing from both).
    outline = np.zeros_like(mask)
    cv2.fillPoly(outline, [np.round(corners).astype(np.int32)], 255)
    board, rectangle = mask > 0, outline > 0
    rectangularity = float((board & rectangle).sum()) / max(1, int((board | rectangle).sum()))

    reasons = []
    confidence = float(np.clip((rectangularity - _MIN_RECTANGULARITY) / 0.07, 0, 1))
    if clipped > 0:
        confidence *= 1 - 0.2 * clipped
        reasons.append(
            f"{clipped:.0%} of the board's top/bottom edge is at the frame border "
            "(measured from the visible part)"
        )
    if stitch_status != "ok":
        confidence *= 0.7 if stitch_status == "low_quality" else 0.0
        reasons.append(f"Overview stitching: {stitch_status}")
    if rectangularity < _MIN_RECTANGULARITY:
        reasons.append(
            f"Outline matches a rectangle only {rectangularity:.0%}: the board "
            "is obscured, damaged, or not a board"
        )

    width_mm = size_x / px_per_mm
    height_mm = size_y / px_per_mm
    edge_mm = math.sqrt(2) / px_per_mm

    width_sigma = math.sqrt(
        edge_mm ** 2 + (scale_uncertainty * width_mm) ** 2 + position_uncertainty_mm ** 2
    )
    height_sigma = math.sqrt(edge_mm ** 2 + (scale_uncertainty * height_mm) ** 2)

    xs = corners[:, 0] / px_per_mm + origin_mm[0]
    ys = corners[:, 1] / px_per_mm + origin_mm[1]

    status = "ok" if confidence >= min_confidence else "low_confidence"
    if status == "low_confidence":
        reasons.append(
            f"Boundary confidence {confidence:.2f} is below {min_confidence:g}"
        )

    return BoundaryEstimate(
        status=status,
        reasons=reasons,
        x_start_mm=float(xs.min()),
        x_end_mm=float(xs.max()),
        y_start_mm=float(ys.min()),
        y_end_mm=float(ys.max()),
        width_mm=width_mm,
        height_mm=height_mm,
        angle_deg=angle,
        width_uncertainty_mm=width_sigma,
        height_uncertainty_mm=height_sigma,
        confidence=confidence,
        rectangularity=rectangularity,
        board_image=straighten(overview, (cx, cy), (size_x, size_y), angle),
        corners_px=[[round(float(px), 1), round(float(py), 1)] for px, py in corners],
    )


def _fit(points: np.ndarray) -> tuple[float, float, float, float]:
    vx, vy, x0, y0 = cv2.fitLine(points.astype(np.float32), cv2.DIST_HUBER, 0, 0.01, 0.01).ravel()
    return float(vx), float(vy), float(x0), float(y0)


def _intersect(a, b) -> tuple[float, float]:
    """Intersection of two lines given as (vx, vy, x0, y0)."""
    (vx1, vy1, x1, y1), (vx2, vy2, x2, y2) = a, b
    det = vx1 * (-vy2) - vy1 * (-vx2)
    if abs(det) < 1e-9:
        return x1, y1
    t = ((x2 - x1) * (-vy2) - (y2 - y1) * (-vx2)) / det
    return x1 + t * vx1, y1 + t * vy1


def _edge_lines(mask: np.ndarray, box, edge: int):
    """
    Lines through the board's four edges, from edge points that are not
    at the image border, skipping the rounded corners (outer 10 %).
    Returns (top, bottom, left, right), clipped fraction; lines is None
    when the top or bottom edge is visible along less than 15 % of the
    board.
    """

    x, y, w, h = box
    height, width = mask.shape
    board = mask > 0

    cols = np.arange(x + int(0.1 * w), x + int(0.9 * w))
    rows = np.arange(y + int(0.1 * h), y + int(0.9 * h))
    if len(cols) < 4 or len(rows) < 4:
        return None, 1.0

    column_has = board[:, cols].any(axis=0)
    cols = cols[column_has]
    first_row = board[:, cols].argmax(axis=0)
    last_row = height - 1 - board[::-1, cols].argmax(axis=0)

    row_has = board[rows].any(axis=1)
    rows = rows[row_has]
    first_col = board[rows].argmax(axis=1)
    last_col = width - 1 - board[rows, ::-1].argmax(axis=1)

    top_ok = first_row > edge
    bottom_ok = last_row < height - 1 - edge
    clipped = float(1 - min(top_ok.mean(), bottom_ok.mean())) if len(cols) else 1.0

    if top_ok.sum() < max(8, 0.15 * len(cols)) or bottom_ok.sum() < max(8, 0.15 * len(cols)):
        return None, clipped

    top = _fit(np.column_stack([cols[top_ok], first_row[top_ok]]))
    bottom = _fit(np.column_stack([cols[bottom_ok], last_row[bottom_ok]]))
    left = _fit(np.column_stack([first_col, rows]))
    right = _fit(np.column_stack([last_col, rows]))

    return (top, bottom, left, right), clipped


def straighten(
    image: np.ndarray,
    centre: tuple[float, float],
    size: tuple[float, float],
    angle_deg: float,
) -> np.ndarray:
    """The rotated rectangle cut out of `image`, axis-aligned."""

    width, height = int(round(size[0])), int(round(size[1]))
    matrix = cv2.getRotationMatrix2D(centre, angle_deg, 1.0)
    matrix[0, 2] += width / 2 - centre[0]
    matrix[1, 2] += height / 2 - centre[1]

    return cv2.warpAffine(
        image, matrix, (max(1, width), max(1, height)),
        flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE,
    )
