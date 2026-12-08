"""
Registering a PCB design from one whole-board golden image, of any
pixel size, and the operator's width and height in mm.

    analysis = analyse_golden(image, camera, width_mm=.., height_mm=..)
    references = region_references(analysis, plan, camera)

1. Find the board in the image (locate_board): its outline against the
   background (inspection/board_boundary.py); else, when the outline is
   broken, the board's solder-mask colour; else, for an image cropped to
   the board, the whole image, with a warning to check the preview. The
   board is cut out and straightened.
2. Check it against the typed size (resolve_scale). Pixels have no
   physical size (the same board is 800 or 4000 px wide depending on
   the camera and distance), so the size is always the operator's. The
   board's proportions in the image must match it within
   ASPECT_TOLERANCE (the image is never stretched to fit a wrong size),
   and it must show at least camera.min_px_per_mm in both directions
   (check_resolution; below the camera's own detail it is a warning).
3. Cut the per-region golden references the inspection compares with
   (one per camera position of the scan plan: the region's slice of the
   board, full board height), exactly what the machine's camera would
   capture, at the image's own resolution capped to the camera's: no
   upscaling, which adds no detail. Every comparison then resamples
   both images to the canonical camera.canonical_px_per_mm.

A photo for inspection goes through the same steps, possibly without a
size: it then has only proportions (analysis.measured is False) until
it is identified and mapped onto its design's registered size.

Width is along the camera travel (the image's horizontal axis), as in
registration.
"""

import math
from dataclasses import dataclass, field
from typing import Optional

import cv2
import numpy as np

from inspection.board_boundary import estimate_boundary
from inspection.scan_plan import CameraConfig, ScanPlan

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
        """The largest board this image has enough detail for: golden
        references need camera.min_px_per_mm."""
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
            "rectangularity": boundary.rectangularity, "warnings": [],
        }

    # The outline is broken (dark parts on a dark background, connectors
    # overhanging the edge): find the board by its own colour.
    by_colour = _locate_by_colour(image, background)
    if by_colour is not None:
        return by_colour

    if _colour_share(image, background) >= BOARD_IS_BACKGROUND:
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
                f"{100 * ASPECT_TOLERANCE:g}% allowed. Check the width and height "
                "(width is the image's horizontal side), or upload an image of the "
                "correct board taken straight on (not at an angle)",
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


def check_resolution(analysis: "GoldenAnalysis", camera: CameraConfig) -> None:
    """
    Raises GoldenImageError("low_resolution") when the image has too
    little detail, at the board's size, for golden references; warns
    when it is less sharp than the camera's frames it is compared with.
    """

    full = full_detail_px_per_mm(camera)

    # 1 % slack: a board measured from the image itself lands on the
    # threshold within rounding.
    if analysis.px_per_mm >= 0.99 * full:
        return

    if analysis.px_per_mm >= camera.min_px_per_mm:
        analysis.warnings.append(
            f"The image has {analysis.px_per_mm:.1f} px/mm, less detail than the "
            f"camera's {full:.1f} px/mm: fine features are softer than in the "
            "camera's images, so some good boards may go to REVIEW. For full "
            f"detail the board should be at least "
            f"{math.ceil(analysis.width_mm * full)} x "
            f"{math.ceil(analysis.height_mm * full)} px in the image"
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


def analyse_golden(image: np.ndarray, camera: CameraConfig,
                   width_mm=None, height_mm=None,
                   min_confidence: float = 0.8) -> GoldenAnalysis:
    """
    Locates the board (locate_board), checks its proportions against the
    typed size and the image's detail at that size (resolve_scale,
    check_resolution). A golden image always comes with its width and
    height (the backend requires them). A photo for inspection may come
    without: it is then returned unmeasured, its proportions known, and
    is mapped onto its design's registered size once identified.
    Problems with the image raise GoldenImageError.
    """

    if image is None or image.ndim != 3:
        raise GoldenImageError("invalid_image", "The file could not be read as a colour image")

    located = locate_board(image, min_confidence)
    board = located["board_image"]
    board_px = (board.shape[1], board.shape[0])

    scale = resolve_scale(board_px, width_mm, height_mm)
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

    if analysis.measured:
        check_resolution(analysis, camera)

    if abs(analysis.angle_deg) > 0.2:
        analysis.warnings.append(
            f"The board was rotated {analysis.angle_deg:.1f} degrees in the image "
            "and has been straightened"
        )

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
