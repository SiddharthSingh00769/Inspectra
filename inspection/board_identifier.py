"""
Identifies which registered design a board is (identification stage B).

Compares the board cut out of the overview sweep (board_boundary.
estimate_boundary().board_image) with every registered design that has
a complete set of golden references, using three independent cues:

- size:        measured width x height against the registered size,
               allowing the measurement's uncertainty plus
               identification.dimension_tolerance_mm;
- appearance:  normalised cross-correlation of the blurred grey images
               (insensitive to brightness and contrast), searched over
               +/- 1 mm of residual misplacement;
- layout:      ORB features matched between the two images whose
               positions agree with one consistent placement (RANSAC),
               as a fraction of the features available.

score = 0.6 x appearance + 0.4 x layout. Size is a check, not a score:
a design that looks right but has the wrong size goes to the operator.
A design registered from a golden image of unknown scale (its size
still to be measured on the machine) is checked by its proportions
(width / height) instead.

Outcomes (thresholds from the identification section of machine.yaml):
  MATCH      best score >= match_score, ahead of the runner-up by at
             least min_margin, size consistent, not rotated;
  UNCERTAIN  measured but not conclusive (score between unknown_score
             and match_score, look-alike designs, size mismatch, board
             loaded the wrong way round, or the overview could not be
             measured reliably);
  UNKNOWN    no registered design scores unknown_score or more.
Only MATCH names a board for automatic inspection: the best guess of an
UNCERTAIN result is listed for the operator, never used.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Optional, Sequence

import cv2
import numpy as np

from inspection.board_boundary import BoundaryEstimate
from inspection.preprocess import match_photo_features, resize_to_px_per_mm, structure_image
from inspection.stitch import stitch_regions

APPEARANCE_WEIGHT = 0.6
LAYOUT_WEIGHT = 0.4

# Residual misplacement searched by the appearance score, mm.
SEARCH_MM = 1.0

# ORB layout: features that land within this distance (in px of the
# feature image) of where the placement puts them count as consistent.
RANSAC_PX = 3.0
# Consistent features needed, as a fraction of the smaller feature set,
# for a full layout score.
FULL_LAYOUT_FRACTION = 0.25

# Appearance is judged tile by tile (about TILE_MM square), so a local
# defect (missing part, scratch, burn, broken track) spoils only the
# tiles it covers: the board's appearance score is the median tile.
TILE_MM = 5.0
# Tiles flatter than this (spread of the normalised reference) carry no
# evidence (bare solder mask) and are not counted.
MIN_TILE_SPREAD = 0.25
# Fewer textured tiles than this: the whole-board correlation is used.
MIN_TILES = 6

# A MATCH needs at least this many features in a consistent placement
# (geometric verification): looking alike is not enough.
MIN_MATCH_FEATURES = 12


@dataclass(frozen=True)
class IdentificationSettings:
    px_per_mm: float = 8.0
    match_score: float = 0.7
    unknown_score: float = 0.4
    min_margin: float = 0.08
    dimension_tolerance_mm: float = 1.0

    @classmethod
    def from_config(cls, config: dict) -> "IdentificationSettings":
        section = dict(config.get("identification") or {})
        unknown = set(section) - set(cls.__dataclass_fields__)
        if unknown:
            raise ValueError(f"Unknown identification setting(s): {', '.join(sorted(unknown))}")
        settings = cls(**{k: float(v) for k, v in section.items()})
        if not 0 <= settings.unknown_score <= settings.match_score <= 1:
            raise ValueError("identification: need 0 <= unknown_score <= match_score <= 1")
        if settings.min_margin < 0 or settings.dimension_tolerance_mm < 0:
            raise ValueError("identification: min_margin and dimension_tolerance_mm must be >= 0")
        return settings


@dataclass
class DesignProfile:
    """What identification knows about one registered design."""

    board_id: str
    width_mm: float
    height_mm: float
    # Board image at the identification resolution.
    image: np.ndarray = field(repr=False)
    keypoints: tuple = field(default=(), repr=False)
    descriptors: Optional[np.ndarray] = field(default=None, repr=False)
    # False for a design registered from a golden image of unknown
    # scale: width_mm x height_mm is then only provisional (its
    # proportions are the board's, its size is not), and the size check
    # compares proportions instead of millimetres.
    size_known: bool = True

    @classmethod
    def from_image(
        cls,
        board_id: str,
        width_mm: float,
        height_mm: float,
        image: np.ndarray,
        settings: IdentificationSettings,
        size_known: bool = True,
    ) -> "DesignProfile":
        size = _size_px(width_mm, height_mm, settings.px_per_mm)
        resized = cv2.resize(image, size, interpolation=cv2.INTER_AREA)
        keypoints, descriptors = _features(resized)
        return cls(board_id, width_mm, height_mm, resized, keypoints, descriptors, size_known)

    @property
    def aspect(self) -> float:
        return self.width_mm / self.height_mm


def profile_from_references(
    board_id: str,
    width_mm: float,
    height_mm: float,
    references: Sequence[tuple[np.ndarray, float, float]],
    settings: IdentificationSettings,
) -> DesignProfile:
    """
    A design's profile from its golden references: (image, scan_x_mm,
    px_per_mm) per region, board-only crops at the planned positions.
    They are stitched at their positions (no refinement: references are
    taken at known positions) and cut to the registered size.
    """

    work_ppm = max(settings.px_per_mm * 2, 16.0)
    stitched = stitch_regions(
        images=[image for image, _, _ in references],
        scan_x_mm=[x for _, x, _ in references],
        px_per_mm=[ppm for _, _, ppm in references],
        canonical_px_per_mm=work_ppm,
        refine=False,
    )
    left = int(round((0 - stitched.origin_mm[0]) * work_ppm))
    width = int(round(width_mm * work_ppm))
    board = stitched.image[:, max(0, left):max(0, left) + width]
    return DesignProfile.from_image(board_id, width_mm, height_mm, board, settings)


def _size_px(width_mm: float, height_mm: float, ppm: float) -> tuple[int, int]:
    return max(8, int(round(width_mm * ppm))), max(8, int(round(height_mm * ppm)))


def _normalised(image: np.ndarray, ppm: float) -> np.ndarray:
    """
    Structure (colour-independent edges, preprocess.structure_image),
    blurred against small misplacement, zero mean, unit spread. Grey
    levels are not compared: a golden image rendered in other colours
    than the photo can reverse a trace's contrast against the solder
    mask (darker on one, brighter on the other), which lowered the
    score of the right design (0.47 instead of a MATCH on real photos).
    """
    gray = structure_image(image).astype(np.float32)
    gray = cv2.GaussianBlur(gray, (0, 0), max(0.8, 0.15 * ppm))
    return (gray - gray.mean()) / max(1e-6, float(gray.std()))


def _features(image: np.ndarray):
    # On the structure image (see _normalised): ORB compares intensities,
    # so contrast reversed between two renderings defeats it in grey.
    gray = structure_image(image)
    # Feature image at 2x the comparison resolution: fine traces and pads
    # are what tells designs apart.
    gray = cv2.resize(gray, None, fx=2, fy=2, interpolation=cv2.INTER_CUBIC)
    gray = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8)).apply(gray)
    orb = cv2.ORB_create(nfeatures=1500, fastThreshold=10)
    keypoints, descriptors = orb.detectAndCompute(gray, None)
    return tuple(keypoints), descriptors


def appearance_score(board: np.ndarray, profile: DesignProfile, ppm: float) -> float:
    """
    How alike the board and the design look, in [0, 1], tolerant of
    local defects. The board is placed on the design by the best
    whole-board correlation within +/- SEARCH_MM; then each textured
    tile of about TILE_MM is correlated on its own and the median tile
    is the score. A defect covering a few tiles (a missing component, a
    scratch, a burn, a broken track) lowers only those tiles, so it
    cannot pull the score of the right design down; a different design
    differs in most tiles. The whole-board correlation is kept when it
    is higher, and used alone when too few tiles carry texture.
    """

    height, width = profile.image.shape[:2]
    captured = _normalised(cv2.resize(board, (width, height), interpolation=cv2.INTER_AREA), ppm)
    reference = _normalised(profile.image, ppm)

    margin = int(round(SEARCH_MM * ppm))
    if width <= 2 * margin + 8 or height <= 2 * margin + 8:
        margin = 0
    template = reference[margin:height - margin, margin:width - margin]
    result = cv2.matchTemplate(captured, template, cv2.TM_CCOEFF_NORMED)
    _, best, _, (dx, dy) = cv2.minMaxLoc(result)
    whole = float(np.clip(best, 0.0, 1.0))

    # The captured board where the template fits best.
    th, tw = template.shape[:2]
    aligned = captured[dy:dy + th, dx:dx + tw]
    tile = max(8, int(round(TILE_MM * ppm)))
    scores = []
    for y in range(0, th - tile + 1, tile):
        for x in range(0, tw - tile + 1, tile):
            ref = template[y:y + tile, x:x + tile]
            if float(ref.std()) < MIN_TILE_SPREAD:
                continue
            got = aligned[y:y + tile, x:x + tile]
            scores.append(float(cv2.matchTemplate(got, ref, cv2.TM_CCOEFF_NORMED)[0, 0]))

    if len(scores) < MIN_TILES:
        return whole
    return float(np.clip(max(whole, float(np.median(scores))), 0.0, 1.0))


def layout_score(board: np.ndarray, profile: DesignProfile, ppm: float) -> tuple[float, int]:
    """
    Fraction of features matched in a consistent placement (scaled so
    FULL_LAYOUT_FRACTION scores 1), and the number of such features.
    """

    height, width = profile.image.shape[:2]
    keypoints, descriptors = _features(
        cv2.resize(board, (width, height), interpolation=cv2.INTER_AREA)
    )

    if descriptors is None or profile.descriptors is None:
        return 0.0, 0
    if len(keypoints) < 8 or len(profile.keypoints) < 8:
        return 0.0, 0

    matcher = cv2.BFMatcher(cv2.NORM_HAMMING)
    pairs = matcher.knnMatch(descriptors, profile.descriptors, k=2)
    good = [p[0] for p in pairs if len(p) == 2 and p[0].distance < 0.8 * p[1].distance]

    if len(good) < 6:
        return 0.0, 0

    source = np.float32([keypoints[m.queryIdx].pt for m in good])
    target = np.float32([profile.keypoints[m.trainIdx].pt for m in good])
    matrix, inliers = cv2.estimateAffinePartial2D(
        source, target, method=cv2.RANSAC, ransacReprojThreshold=RANSAC_PX
    )

    if matrix is None or inliers is None:
        return 0.0, 0

    # Both images are the straightened board at the same scale, so the
    # placement must be close to identity; anything else is chance.
    scale = math.hypot(matrix[0, 0], matrix[1, 0])
    shift_mm = math.hypot(matrix[0, 2], matrix[1, 2]) / (2 * ppm)
    rotation = math.degrees(math.atan2(matrix[1, 0], matrix[0, 0]))
    if abs(scale - 1) > 0.05 or shift_mm > 2 * SEARCH_MM or abs(rotation) > 3:
        return 0.0, 0

    consistent = int(inliers.sum())
    available = min(len(keypoints), len(profile.keypoints))
    return float(min(1.0, consistent / (FULL_LAYOUT_FRACTION * available))), consistent


@dataclass
class Candidate:
    board_id: str
    score: float
    appearance: float
    layout: float
    layout_features: int
    rotated_180: bool
    width_difference_mm: Optional[float]
    height_difference_mm: Optional[float]
    dimensions_consistent: Optional[bool]
    # "mm": measured size against the registered one; "proportions":
    # width / height only, when one of the two sizes is not known in mm.
    size_checked_by: str = "mm"
    # Relative difference of the proportions (width / height), when
    # checked by proportions.
    aspect_difference: Optional[float] = None
    rotation_deg: int = 0
    rotation_margin: float = 0.0

    def to_dict(self) -> dict:
        return {
            "board_id": self.board_id,
            "score": round(self.score, 4),
            "appearance": round(self.appearance, 4),
            "layout": round(self.layout, 4),
            "layout_features": self.layout_features,
            "rotated_180": self.rotated_180,
            "rotation_deg": self.rotation_deg,
            "width_difference_mm": None if self.width_difference_mm is None else round(self.width_difference_mm, 3),
            "height_difference_mm": None if self.height_difference_mm is None else round(self.height_difference_mm, 3),
            "dimensions_consistent": self.dimensions_consistent,
            "size_checked_by": self.size_checked_by,
            "aspect_difference": None if self.aspect_difference is None else round(self.aspect_difference, 4),
        }


@dataclass
class Identification:
    result: str  # MATCH | UNCERTAIN | UNKNOWN
    board_id: Optional[str]
    confidence: float
    reasons: list[str]
    candidates: list[Candidate]
    method: str = "size check + grey-level correlation + ORB layout"

    def to_dict(self) -> dict:
        return {
            "result": self.result,
            "board_id": self.board_id,
            "confidence": round(self.confidence, 4),
            "method": self.method,
            "reasons": self.reasons,
            "candidates": [c.to_dict() for c in self.candidates],
        }


def score_candidate(
    board: np.ndarray,
    board_px_per_mm: float,
    boundary: BoundaryEstimate,
    profile: DesignProfile,
    settings: IdentificationSettings,
    boundary_size_known: bool = True,
    allow_turns: bool = False,
) -> Candidate:
    """
    Scores one design in its plausible orientations. Appearance and
    layout are compared with both images at the design's size, so they
    do not depend on either image's scale. The size is checked in mm
    when both sizes are known (boundary_size_known: the boundary's mm
    are real, not provisional), otherwise by proportions only.
    """

    ppm = settings.px_per_mm
    small = resize_to_px_per_mm(board, board_px_per_mm, ppm * 2, min_px_per_mm=1)

    turns = (0, 2)
    if allow_turns:
        aspect = board.shape[1] / board.shape[0]
        # For near-square designs the dimensions alone cannot choose an axis.
        direct = abs(math.log(aspect / profile.aspect))
        swapped = abs(math.log(aspect * profile.aspect))
        turns = (0, 2, 1, 3) if abs(direct - swapped) < 0.12 else (
            (1, 3) if swapped < direct else (0, 2)
        )
    scores = []
    for turn in turns:
        image = np.ascontiguousarray(np.rot90(small, -turn))
        appearance = appearance_score(image, profile, ppm)
        layout, features = layout_score(image, profile, ppm)
        if allow_turns and appearance >= 0.45 and layout < 0.5:
            # Cross-check weak ORB evidence with distributed SIFT matches.
            # Require appearance agreement even after the geometric fit.
            size = profile.image.shape[1::-1]
            view = cv2.resize(image, size, interpolation=cv2.INTER_AREA)
            match = match_photo_features(view, profile.image, MIN_MATCH_FEATURES)
            if match is not None:
                matrix, count, total = match
                aligned = cv2.warpAffine(view, matrix, size, borderMode=cv2.BORDER_REPLICATE)
                agreement = appearance_score(aligned, profile, ppm)
                if agreement >= 0.60:
                    appearance = max(appearance, agreement)
                    layout = max(layout, min(1.0, count / (0.6 * total), count / 30))
                    features = max(features, count)
        score = APPEARANCE_WEIGHT * appearance + LAYOUT_WEIGHT * layout
        scores.append((score, appearance, layout, features, turn))

    scores.sort(key=lambda item: item[0], reverse=True)
    score, appearance, layout, features, turn = scores[0]
    width, height = boundary.width_mm, boundary.height_mm
    ux, uy = boundary.width_uncertainty_mm, boundary.height_uncertainty_mm
    if turn % 2:
        width, height, ux, uy = height, width, uy, ux

    width_diff = height_diff = consistent = aspect_diff = None
    by_proportions = not (profile.size_known and boundary_size_known)
    if boundary.measured and not by_proportions:
        width_diff = width - profile.width_mm
        height_diff = height - profile.height_mm
        consistent = (
            abs(width_diff) <= settings.dimension_tolerance_mm + 2 * (ux or 0)
            and abs(height_diff) <= settings.dimension_tolerance_mm + 2 * (uy or 0)
        )
    elif boundary.measured:
        aspect_diff = (width / height) / profile.aspect - 1
        consistent = abs(aspect_diff) <= aspect_tolerance(boundary, settings)

    return Candidate(
        board_id=profile.board_id,
        score=score,
        appearance=appearance,
        layout=layout,
        layout_features=features,
        rotated_180=turn == 2,
        rotation_deg=90 * turn,
        rotation_margin=score - scores[1][0],
        width_difference_mm=width_diff,
        height_difference_mm=height_diff,
        dimensions_consistent=consistent,
        size_checked_by="proportions" if by_proportions else "mm",
        aspect_difference=aspect_diff,
    )


def aspect_tolerance(boundary: BoundaryEstimate, settings: IdentificationSettings) -> float:
    """
    How far width / height may differ, relatively, from a design's: the
    same allowance as the size check (dimension_tolerance_mm plus twice
    the measurement's uncertainty on each side), as a share of each side.
    """

    width_allowance = settings.dimension_tolerance_mm + 2 * (boundary.width_uncertainty_mm or 0)
    height_allowance = settings.dimension_tolerance_mm + 2 * (boundary.height_uncertainty_mm or 0)
    return width_allowance / boundary.width_mm + height_allowance / boundary.height_mm


def identify(
    boundary: BoundaryEstimate,
    board_px_per_mm: float,
    profiles: Sequence[DesignProfile],
    settings: IdentificationSettings,
    boundary_size_known: bool = True,
    allow_turns: bool = False,
) -> Identification:
    """
    Decides which registered design the measured board is. `boundary`
    is the overview measurement (its board_image is compared); the
    board's source or name is never an input. boundary_size_known is
    False for a board from a photo of unknown scale: its mm are then
    provisional and only its proportions are checked.
    """

    if not profiles:
        return Identification(
            "UNKNOWN", None, 0.0,
            ["No registered design has a complete set of golden references to compare with"],
            [],
        )

    if not boundary.measured or boundary.board_image is None:
        return Identification(
            "UNCERTAIN", None, 0.0,
            ["The overview could not be measured, so the board cannot be identified: "
             + "; ".join(boundary.reasons or [boundary.status])],
            [],
        )

    candidates = sorted(
        (score_candidate(boundary.board_image, board_px_per_mm, boundary, p, settings,
                         boundary_size_known=boundary_size_known, allow_turns=allow_turns)
         for p in profiles),
        key=lambda c: c.score,
        reverse=True,
    )
    best = candidates[0]
    runner_up = candidates[1] if len(candidates) > 1 else None
    margin = best.score - (runner_up.score if runner_up else 0.0)
    # Confidence in the decision: the score, reduced when a look-alike
    # is close behind.
    confidence = best.score * min(1.0, margin / settings.min_margin) if settings.min_margin else best.score

    reasons: list[str] = []
    measured_note = (
        f"measured {boundary.width_mm:.2f} x {boundary.height_mm:.2f} mm"
        if boundary_size_known else
        f"proportions {boundary.width_mm / boundary.height_mm:.3f}"
    )

    if boundary.status != "ok":
        reasons.append(
            "Overview measurement is not reliable: " + "; ".join(boundary.reasons or [boundary.status])
        )

    if best.score < settings.unknown_score:
        result = "UNKNOWN"
        reasons.append(
            f"No registered design matches (best {best.board_id} scores "
            f"{best.score:.2f} < {settings.unknown_score:g}; {measured_note})"
        )
    elif best.score < settings.match_score:
        result = "UNCERTAIN"
        reasons.append(
            f"Best design {best.board_id} scores {best.score:.2f}, below the "
            f"match threshold {settings.match_score:g}"
        )
    else:
        result = "MATCH"

    if result == "MATCH" and best.layout_features < MIN_MATCH_FEATURES:
        result = "UNCERTAIN"
        reasons.append(
            f"{best.board_id} looks alike but only {best.layout_features} features "
            f"agree in a consistent placement (at least {MIN_MATCH_FEATURES} needed): "
            "not enough geometric evidence"
        )
    if result == "MATCH" and allow_turns and best.rotation_margin < settings.min_margin:
        result = "UNCERTAIN"
        reasons.append("Several orientations look alike. Check the board orientation.")
    if result == "MATCH" and not allow_turns and best.rotated_180:
        result = "UNCERTAIN"
        reasons.append(f"The board looks like {best.board_id} turned 180 degrees: reload it")
    if result == "MATCH" and runner_up and margin < settings.min_margin:
        result = "UNCERTAIN"
        reasons.append(
            f"{best.board_id} ({best.score:.2f}) and {runner_up.board_id} "
            f"({runner_up.score:.2f}) look alike: margin {margin:.2f} < {settings.min_margin:g}"
        )
    if result == "MATCH" and not best.dimensions_consistent:
        result = "UNCERTAIN"
        if best.size_checked_by == "proportions":
            reasons.append(
                f"Looks like {best.board_id} but its proportions differ from the "
                f"golden image's by {100 * abs(best.aspect_difference or 0):.1f}% "
                f"({measured_note}): check the board"
            )
        else:
            reasons.append(
                f"Looks like {best.board_id} but the size differs from its registration "
                f"({measured_note} vs {best_size(profiles, best.board_id)}): check the board"
            )
    if result == "MATCH" and boundary.status != "ok":
        result = "UNCERTAIN"

    return Identification(
        result=result,
        board_id=best.board_id if result == "MATCH" else None,
        confidence=confidence if result == "MATCH" else min(confidence, best.score),
        reasons=reasons,
        candidates=candidates,
    )


def best_size(profiles: Sequence[DesignProfile], board_id: str) -> str:
    profile = next(p for p in profiles if p.board_id == board_id)
    return f"{profile.width_mm:g} x {profile.height_mm:g} mm"
