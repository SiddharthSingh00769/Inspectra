"""
Image normalisation and alignment for Inspectra (M3).

Reference and inspection images may come in any pixel size. Before they
are compared:

1. normalize()  resamples an image to the canonical resolution
               (processing.px_per_mm in config/machine.yaml);
2. align()      registers the inspection region onto its golden
               reference, absorbing belt overshoot (0-3 mm) and small
               rotations;
3. the comparison runs only where the aligned images overlap (the
   returned mask).

prepare_region() does all three for one region.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

import cv2
import numpy as np


class AlignmentError(RuntimeError):
    """The inspection image could not be aligned to its reference."""


def resize_to_px_per_mm(
    image: np.ndarray,
    source_px_per_mm: float,
    target_px_per_mm: float
) -> np.ndarray:
    """Resamples an image from one resolution (px/mm) to another."""

    if source_px_per_mm <= 0 or target_px_per_mm <= 0:
        raise ValueError("px_per_mm values must be positive")

    scale = target_px_per_mm / source_px_per_mm

    if abs(scale - 1) < 1e-3:
        return image.copy()

    height, width = image.shape[:2]
    size = (max(1, round(width * scale)), max(1, round(height * scale)))

    # INTER_AREA avoids aliasing when shrinking; cubic keeps edges sharp
    # when enlarging.
    interpolation = cv2.INTER_AREA if scale < 1 else cv2.INTER_CUBIC

    return cv2.resize(image, size, interpolation=interpolation)


def normalize(
    image: np.ndarray,
    width_mm: float,
    height_mm: float,
    target_px_per_mm: float
) -> np.ndarray:
    """
    Resamples an image that shows exactly width_mm x height_mm of the
    board to the canonical size (round(width_mm * px/mm) x ...).
    Use this for crops whose physical size is known in both directions.
    """

    size = (
        max(1, round(width_mm * target_px_per_mm)),
        max(1, round(height_mm * target_px_per_mm)),
    )

    height, width = image.shape[:2]
    shrinking = size[0] < width or size[1] < height

    return cv2.resize(
        image,
        size,
        interpolation=cv2.INTER_AREA if shrinking else cv2.INTER_CUBIC
    )


def to_gray(image: np.ndarray) -> np.ndarray:

    if image.ndim == 2:
        return image

    return cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)


@dataclass
class Alignment:

    # Inspection image warped into the reference's pixel grid.
    image: np.ndarray

    # 255 where the warped image has data, 0 elsewhere.
    mask: np.ndarray

    # 2x3 affine transform: inspection px -> reference px.
    transform: np.ndarray

    # "features" (ORB + RANSAC) or "ecc" (intensity based).
    method: str

    # Feature inliers, or the ECC correlation coefficient.
    score: float


def _align_features(
    moving: np.ndarray,
    reference: np.ndarray,
    max_features: int,
    min_inliers: int
) -> Optional[tuple[np.ndarray, float]]:

    orb = cv2.ORB_create(nfeatures=max_features)

    kp_moving, des_moving = orb.detectAndCompute(moving, None)
    kp_ref, des_ref = orb.detectAndCompute(reference, None)

    if des_moving is None or des_ref is None:
        return None

    matcher = cv2.BFMatcher(cv2.NORM_HAMMING, crossCheck=True)
    matches = sorted(matcher.match(des_moving, des_ref), key=lambda m: m.distance)

    if len(matches) < min_inliers:
        return None

    src = np.float32([kp_moving[m.queryIdx].pt for m in matches]).reshape(-1, 1, 2)
    dst = np.float32([kp_ref[m.trainIdx].pt for m in matches]).reshape(-1, 1, 2)

    # Rotation + translation + uniform scale: what a camera on a rail
    # looking at a flat board can produce.
    transform, inliers = cv2.estimateAffinePartial2D(
        src, dst, method=cv2.RANSAC, ransacReprojThreshold=3.0
    )

    if transform is None or inliers is None:
        return None

    inlier_count = int(inliers.sum())

    if inlier_count < min_inliers:
        return None

    return transform, float(inlier_count)


def _align_ecc(
    moving: np.ndarray,
    reference: np.ndarray,
    min_correlation: float
) -> Optional[tuple[np.ndarray, float]]:

    # ECC needs both images the same size.
    moving = cv2.resize(moving, (reference.shape[1], reference.shape[0]))

    warp = np.eye(2, 3, dtype=np.float32)
    criteria = (cv2.TERM_CRITERIA_EPS | cv2.TERM_CRITERIA_COUNT, 200, 1e-5)

    try:
        correlation, warp = cv2.findTransformECC(
            reference.astype(np.float32),
            moving.astype(np.float32),
            warp,
            cv2.MOTION_EUCLIDEAN,
            criteria,
            None,
            5
        )
    except cv2.error:
        return None

    if correlation < min_correlation:
        return None

    # ECC maps reference -> moving; invert to get moving -> reference.
    return cv2.invertAffineTransform(warp), float(correlation)


def align(
    image: np.ndarray,
    reference: np.ndarray,
    max_features: int = 4000,
    min_inliers: int = 25,
    min_correlation: float = 0.6
) -> Alignment:
    """
    Aligns an inspection image to its reference (both at the canonical
    resolution). Tries feature matching first and falls back to ECC.
    Raises AlignmentError if neither works; the board should then go to
    REVIEW rather than PASS.
    """

    moving_gray = to_gray(image)
    reference_gray = to_gray(reference)

    result = _align_features(moving_gray, reference_gray, max_features, min_inliers)
    method = "features"

    if result is None:
        result = _align_ecc(moving_gray, reference_gray, min_correlation)
        method = "ecc"

        if result is not None:
            # ECC worked on a copy resized to the reference size.
            sx = reference.shape[1] / image.shape[1]
            sy = reference.shape[0] / image.shape[0]
            scale = np.array([[sx, 0, 0], [0, sy, 0], [0, 0, 1]], dtype=np.float64)
            transform = np.vstack([result[0], [0, 0, 1]]) @ scale
            result = (transform[:2], result[1])

    if result is None:
        raise AlignmentError("Could not align the image to its reference")

    transform, score = result
    size = (reference.shape[1], reference.shape[0])

    aligned = cv2.warpAffine(image, transform, size, flags=cv2.INTER_LINEAR)

    mask = cv2.warpAffine(
        np.full(image.shape[:2], 255, dtype=np.uint8),
        transform,
        size,
        flags=cv2.INTER_NEAREST
    )

    return Alignment(
        image=aligned,
        mask=mask,
        transform=transform,
        method=method,
        score=score
    )


def prepare_region(
    image: np.ndarray,
    image_px_per_mm: float,
    reference: np.ndarray,
    canonical_px_per_mm: float
) -> Alignment:
    """
    Normalises an inspection region (any size, image_px_per_mm as
    reported by the backend) and aligns it to its reference, which must
    already be at canonical_px_per_mm (the reference builder saves them
    that way).
    """

    normalized = resize_to_px_per_mm(image, image_px_per_mm, canonical_px_per_mm)

    return align(normalized, reference)
