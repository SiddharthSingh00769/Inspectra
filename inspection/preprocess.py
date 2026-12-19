
"""
Adaptive image normalisation and alignment for Inspectra (M3).

Supports different input image resolutions while preserving physical
scale. Images are normalized to a canonical processing resolution
before reference comparison.

Pipeline:
1. Validate image and scale.
2. Reject images below minimum source resolution.
3. Normalize to canonical px/mm.
4. Align inspection image to golden reference.
5. Return aligned image and valid overlap mask.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

import math

import cv2
import numpy as np


# An inspection image may be this much smaller than its reference
# (rounding, slight crop); the uncovered strip is masked out.
MAX_SIZE_SHORTFALL = 0.02


class AlignmentError(RuntimeError):
    """Inspection image could not be aligned to its reference."""


class ImageValidationError(ValueError):
    """Image dimensions, scale or quality are invalid."""


def validate_image(image: np.ndarray, name: str = "image") -> None:
    """Validate basic image properties."""

    if not isinstance(image, np.ndarray):
        raise ImageValidationError(f"{name} must be a NumPy array")

    if image.size == 0:
        raise ImageValidationError(f"{name} is empty")

    if image.ndim not in (2, 3):
        raise ImageValidationError(
            f"{name} must be grayscale or color"
        )

    if image.ndim == 3 and image.shape[2] not in (1, 3, 4):
        raise ImageValidationError(
            f"{name} must have 1, 3 or 4 channels"
        )

    height, width = image.shape[:2]

    if width < 2 or height < 2:
        raise ImageValidationError(
            f"{name} dimensions are too small"
        )


def validate_resolution(
    source_px_per_mm: float,
    min_px_per_mm: float = 20.0
) -> None:
    """Reject images with insufficient native physical resolution."""

    if not np.isfinite(source_px_per_mm) or source_px_per_mm <= 0:
        raise ImageValidationError(
            "Source px_per_mm must be a positive finite number"
        )

    if source_px_per_mm < min_px_per_mm:
        raise ImageValidationError(
            f"Image resolution {source_px_per_mm:.2f} px/mm "
            f"is below the minimum of {min_px_per_mm:.2f} px/mm"
        )


def resize_to_px_per_mm(
    image: np.ndarray,
    source_px_per_mm: float,
    target_px_per_mm: float,
    min_px_per_mm: float = 20.0
) -> np.ndarray:
    """Resample an image while preserving its physical scale."""

    validate_image(image)
    validate_resolution(source_px_per_mm, min_px_per_mm)

    if not np.isfinite(target_px_per_mm) or target_px_per_mm <= 0:
        raise ValueError("Target px_per_mm must be positive and finite")

    scale = target_px_per_mm / source_px_per_mm

    if abs(scale - 1) < 1e-3:
        return image.copy()

    height, width = image.shape[:2]

    size = (
        max(1, round(width * scale)),
        max(1, round(height * scale))
    )

    interpolation = (
        cv2.INTER_AREA if scale < 1 else cv2.INTER_CUBIC
    )

    return cv2.resize(image, size, interpolation=interpolation)


def normalize(
    image: np.ndarray,
    width_mm: float,
    height_mm: float,
    target_px_per_mm: float,
    min_px_per_mm: float = 20.0
) -> np.ndarray:
    """
    Normalize an image representing a known physical area.

    Physical width and height must be known. The input resolution is
    validated independently in both dimensions.
    """

    validate_image(image)

    if not np.isfinite(width_mm) or not np.isfinite(height_mm):
        raise ValueError("Physical dimensions must be finite")

    if width_mm <= 0 or height_mm <= 0:
        raise ValueError("Physical dimensions must be positive")

    if not np.isfinite(target_px_per_mm) or target_px_per_mm <= 0:
        raise ValueError("Target px_per_mm must be positive")

    height, width = image.shape[:2]

    source_x = width / width_mm
    source_y = height / height_mm

    validate_resolution(source_x, min_px_per_mm)
    validate_resolution(source_y, min_px_per_mm)

    # Prevent silently stretching an incorrectly proportioned image.
    if abs(source_x - source_y) / max(source_x, source_y) > 0.02:
        raise ImageValidationError(
            "Image aspect ratio does not match the supplied "
            "physical dimensions within 2%"
        )

    target_size = (
        max(1, round(width_mm * target_px_per_mm)),
        max(1, round(height_mm * target_px_per_mm))
    )

    shrinking = (
        target_size[0] < width or
        target_size[1] < height
    )

    return cv2.resize(
        image,
        target_size,
        interpolation=(
            cv2.INTER_AREA if shrinking else cv2.INTER_CUBIC
        )
    )


def to_gray(image: np.ndarray) -> np.ndarray:
    validate_image(image)

    if image.ndim == 2:
        return image

    if image.shape[2] == 1:
        return image[:, :, 0]

    if image.shape[2] == 4:
        return cv2.cvtColor(image, cv2.COLOR_BGRA2GRAY)

    return cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)


@dataclass
class Alignment:
    image: np.ndarray
    mask: np.ndarray
    transform: np.ndarray
    method: str
    score: float


def structure_image(image: np.ndarray) -> np.ndarray:
    """
    Where the board's structure is (uint8), independent of its colours:
    for each CIE Lab channel, standardised, the gradient magnitude; the
    largest over the channels. Feature matching runs on this rather than
    on grey levels, because grey levels depend on how the colours were
    rendered: on one golden image a red trace was 5 levels darker than
    the green solder mask, on the photo of the same board 15 levels
    brighter, so grey-level features (ORB compares intensities) of the
    two did not match. Edges are where they are in both.
    """

    if image.ndim == 2:
        channels = [image.astype(np.float32)]
    else:
        lab = cv2.cvtColor(image[:, :, :3], cv2.COLOR_BGR2LAB).astype(np.float32)
        channels = [lab[:, :, c] for c in range(3)]

    magnitudes = []
    for channel in channels:
        channel = (channel - channel.mean()) / max(1e-6, float(channel.std()))
        magnitudes.append(cv2.magnitude(
            cv2.Sobel(channel, cv2.CV_32F, 1, 0, ksize=3),
            cv2.Sobel(channel, cv2.CV_32F, 0, 1, ksize=3),
        ))

    strength = np.max(magnitudes, axis=0)
    top = float(np.percentile(strength, 99.5)) or 1.0
    return np.clip(strength / top * 255, 0, 255).astype(np.uint8)


# A feature-based alignment is accepted only within these limits: a
# region and its reference show the same board at the same nominal
# scale, so anything larger is a wrong fit, not the board.
MAX_ALIGN_SCALE_ERROR = 0.10
MAX_ALIGN_SHEAR = 0.05
MAX_ALIGN_ROTATION_DEG = 10.0
# Model selection: matches within this distance (px at the canonical
# resolution) count as fitted; each more general model (affine, then
# homography) must fit this much more than the best simpler one.
ALIGN_TIGHT_PX = 1.5
AFFINE_GAIN = 0.02
# Largest perspective term of an accepted homography (per px): a camera
# a few degrees off square, not a different view of the board.
MAX_PERSPECTIVE = 2e-4


def apply_transform(points: np.ndarray, transform: np.ndarray) -> np.ndarray:
    """Points (N x 2) through a 2x3 affine or a 3x3 homography."""
    points = np.asarray(points, np.float32).reshape(-1, 1, 2)
    if transform.shape == (3, 3):
        return cv2.perspectiveTransform(points, transform).reshape(-1, 2)
    return cv2.transform(points, transform).reshape(-1, 2)


def warp(image: np.ndarray, transform: np.ndarray, size: tuple, flags: int) -> np.ndarray:
    """warpAffine or warpPerspective, by the transform's shape."""
    if transform.shape == (3, 3):
        return cv2.warpPerspective(image, transform, size, flags=flags)
    return cv2.warpAffine(image, transform, size, flags=flags)


def _homography(src, dst, method, ransacReprojThreshold):
    matrix, inliers = cv2.findHomography(src, dst, method, ransacReprojThreshold)
    if matrix is None or abs(matrix[2, 2]) < 1e-9:
        return None, None
    matrix = matrix / matrix[2, 2]
    if max(abs(matrix[2, 0]), abs(matrix[2, 1])) > MAX_PERSPECTIVE:
        return None, None
    return matrix, inliers


def plausible_transform(transform: np.ndarray) -> bool:
    """Scale per axis, shear and rotation of a 2x3 affine within limits."""

    a, b = float(transform[0, 0]), float(transform[0, 1])
    c, d = float(transform[1, 0]), float(transform[1, 1])
    scale_x = math.hypot(a, c)
    determinant = a * d - b * c
    if scale_x < 1e-6 or determinant <= 0:
        return False
    scale_y = determinant / scale_x
    shear = (a * b + c * d) / determinant
    rotation = math.degrees(math.atan2(c, a))
    return (
        abs(scale_x - 1) <= MAX_ALIGN_SCALE_ERROR
        and abs(scale_y - 1) <= MAX_ALIGN_SCALE_ERROR
        and abs(shear) <= MAX_ALIGN_SHEAR
        and abs(rotation) <= MAX_ALIGN_ROTATION_DEG
    )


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

    matcher = cv2.BFMatcher(
        cv2.NORM_HAMMING,
        crossCheck=True
    )

    matches = sorted(
        matcher.match(des_moving, des_ref),
        key=lambda match: match.distance
    )

    if len(matches) < min_inliers:
        return None

    src = np.float32([
        kp_moving[m.queryIdx].pt for m in matches
    ]).reshape(-1, 1, 2)

    dst = np.float32([
        kp_ref[m.trainIdx].pt for m in matches
    ]).reshape(-1, 1, 2)

    # Two models, the better kept. A similarity (one scale) fits camera
    # frames, which differ by a shift and a slight turn. A full affine
    # (scale per axis, shear) fits a photo against a golden image: each is
    # mapped onto the registered size from its own detected outline, so
    # their scales can differ by a percent or two per axis, which a
    # similarity left as up to 1.4 px of misregistration at a region's
    # edges: dozens of thin differences along every pad and hole (33 of 34
    # candidates on one board). The affine is kept only when it puts
    # clearly more matches (2 %) within ALIGN_TIGHT_PX: with no such
    # distortion its extra freedom only adds error. RANSAC keeps defects
    # out of both fits; plausible_transform() bounds them.
    # A homography (perspective) is the third model: a camera slightly
    # off square makes a keystone no affine fits (on a dataset photo with
    # 0.4 % keystone: up to 0.1 mm of misregistration at a region's
    # corners, 14-31 false differences along every edge of a clean board).
    transform, inliers = None, None
    best_tight = -1

    for model, estimate in (
        ("similarity", cv2.estimateAffinePartial2D),
        ("affine", cv2.estimateAffine2D),
        ("homography", _homography),
    ):
        if model == "homography":
            candidate, candidate_inliers = estimate(src, dst, cv2.RANSAC, 3.0)
        else:
            candidate, candidate_inliers = estimate(
                src, dst, method=cv2.RANSAC, ransacReprojThreshold=3.0
            )
        if candidate is None or candidate_inliers is None or not np.isfinite(candidate).all():
            continue
        support = candidate_inliers.ravel() > 0
        if support.sum() < min_inliers:
            continue
        if model == "homography":
            # A single chip can supply many matches yet say little about
            # perspective at the opposite edge of the board.
            h, w = reference.shape[:2]
            if cv2.contourArea(cv2.convexHull(dst[support])) < 0.12 * w * h:
                continue
            if abs(candidate[2, 0]) * w + abs(candidate[2, 1]) * h > 0.12:
                continue
        if not plausible_transform(candidate[:2] if candidate.shape == (3, 3) else candidate):
            continue
        predicted = apply_transform(src, candidate)
        error = np.linalg.norm(predicted - dst.reshape(-1, 2), axis=1)
        tight = int((error <= ALIGN_TIGHT_PX).sum())
        better = tight > best_tight * (1 + AFFINE_GAIN) if model != "similarity" else True
        if better:
            transform, inliers, best_tight = candidate, candidate_inliers, tight

    if transform is None or inliers is None:
        return None

    inlier_count = int(inliers.sum())

    if inlier_count < min_inliers:
        return None

    return transform, float(inlier_count)


def match_photo_features(moving, reference, min_inliers=25):
    """Fallback for real photographs with different focus or reflections.

    Fit at a bounded scale, then map the transform back to native pixels.
    Count only distinctive matches spread across the board.
    """
    h, w = reference.shape[:2]
    if moving.shape[:2] != (h, w) or min(h, w) < 64:
        return None
    scale = min(1, 480 / max(w, h))
    size = (round(w * scale), round(h * scale))
    sift = cv2.SIFT_create(nfeatures=1200, contrastThreshold=0.02)
    features = [sift.detectAndCompute(cv2.resize(to_gray(image), size, interpolation=cv2.INTER_AREA), None)
                for image in (moving, reference)]
    (kp, desc), (ref_kp, ref_desc) = features
    if min(len(kp), len(ref_kp)) < min_inliers:
        return None
    pairs = cv2.BFMatcher().knnMatch(desc, ref_desc, k=2)
    matches = [m for m, n in pairs if m.distance < 0.78 * n.distance]
    if len(matches) < min_inliers:
        return None
    src = np.float32([kp[m.queryIdx].pt for m in matches])
    dst = np.float32([ref_kp[m.trainIdx].pt for m in matches])
    matrix, inliers = cv2.estimateAffine2D(src, dst, method=cv2.RANSAC, ransacReprojThreshold=3)
    if matrix is None or not plausible_transform(matrix):
        return None
    support = np.unique(dst[inliers.ravel() > 0], axis=0)
    if len(support) < max(min_inliers, 0.3 * len(matches)):
        return None
    if cv2.contourArea(cv2.convexHull(support)) < 0.18 * size[0] * size[1]:
        return None
    # Reject a large shift, even if a repeating connector pattern matches.
    if np.any(np.abs(matrix[:, 2]) > np.array(size) * 0.1):
        return None
    sx, sy = size[0] / w, size[1] / h
    resize = np.array([[sx, 0, (sx-1)/2], [0, sy, (sy-1)/2], [0, 0, 1]])
    native = np.linalg.inv(resize) @ np.vstack((matrix, [0, 0, 1])) @ resize
    return native[:2], len(support), len(matches)


def _locate_reference_window(
    moving: np.ndarray,
    reference: np.ndarray
) -> tuple[np.ndarray, int, int]:
    """
    Cut a reference-sized window out of `moving` (grayscale).

    Camera frames are usually larger than their reference crop (the
    field of view is taller than the board), and may be a pixel or two
    smaller after rounding. Smaller sides are padded by edge
    replication; when larger, template matching finds where the
    reference sits. Returns (window, x_offset, y_offset): a window
    pixel (u, v) is pixel (u + x_offset, v + y_offset) of `moving`.
    """

    ref_h, ref_w = reference.shape[:2]

    pad_bottom = max(0, ref_h - moving.shape[0])
    pad_right = max(0, ref_w - moving.shape[1])

    if pad_bottom or pad_right:
        moving = cv2.copyMakeBorder(
            moving, 0, pad_bottom, 0, pad_right, cv2.BORDER_REPLICATE
        )

    if moving.shape[:2] == (ref_h, ref_w):
        return moving, 0, 0

    scores = cv2.matchTemplate(
        moving.astype(np.float32),
        reference.astype(np.float32),
        cv2.TM_CCOEFF_NORMED
    )

    _, _, _, (x, y) = cv2.minMaxLoc(scores)

    return moving[y:y + ref_h, x:x + ref_w], int(x), int(y)


def _align_ecc(
    moving: np.ndarray,
    reference: np.ndarray,
    min_correlation: float
) -> Optional[tuple[np.ndarray, float]]:

    moving, x_offset, y_offset = _locate_reference_window(moving, reference)

    warp = np.eye(2, 3, dtype=np.float32)

    criteria = (
        cv2.TERM_CRITERIA_EPS | cv2.TERM_CRITERIA_COUNT,
        200,
        1e-5
    )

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

    if not math.isfinite(correlation) or correlation < min_correlation or not plausible_transform(warp):
        return None

    # ECC's warp maps reference pixels to window pixels; shift it to
    # pixels of the full moving image, then invert (moving -> reference).
    warp = warp.astype(np.float64)
    warp[0, 2] += x_offset
    warp[1, 2] += y_offset

    return cv2.invertAffineTransform(warp), float(correlation)


def align(
    image: np.ndarray,
    reference: np.ndarray,
    max_features: int = 4000,
    min_inliers: int = 25,
    min_correlation: float = 0.6
) -> Alignment:
    """
    Align inspection image to reference.

    Both images must use the same canonical pixel resolution. The
    inspection image may cover more than the reference (a camera frame
    is taller than the board, or overshoot shifted it); the result is
    always reference-sized, and `mask` marks the pixels the inspection
    image actually covers.

    Features (ORB, RANSAC, full affine within plausible limits) are
    matched on structure images, so a golden image rendered in other
    colours than the inspection image still aligns; ECC on grey levels
    is the fallback. Neither working raises AlignmentError (REVIEW).
    """

    validate_image(image, "inspection image")
    validate_image(reference, "reference image")

    moving_gray = to_gray(image)
    reference_gray = to_gray(reference)

    result = _align_features(
        structure_image(image),
        structure_image(reference),
        max_features,
        min_inliers
    )

    method = "features"

    if result is None:
        photo = match_photo_features(moving_gray, reference_gray, min_inliers)
        if photo is not None:
            result = photo[:2]
            method = "sift"

    if result is None:
        result = _align_ecc(
            moving_gray,
            reference_gray,
            min_correlation
        )

        method = "ecc"

    if result is None:
        raise AlignmentError(
            "Could not align image to reference. "
            "Board should be sent for REVIEW."
        )

    transform, score = result

    size = (
        reference.shape[1],
        reference.shape[0]
    )

    aligned = warp(image, transform, size, cv2.INTER_LINEAR)

    mask = warp(
        np.full(image.shape[:2], 255, dtype=np.uint8),
        transform,
        size,
        cv2.INTER_NEAREST
    )
    if cv2.countNonZero(mask) < 0.90 * mask.size:
        raise AlignmentError("Alignment leaves over 10% of the golden image uncovered")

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
    canonical_px_per_mm: float,
    min_px_per_mm: float = 20.0
) -> Alignment:
    """
    Normalize and align one inspection region.

    image_px_per_mm must describe the actual native image scale.
    Reference must already be normalized to canonical resolution.
    """

    validate_image(image, "inspection image")
    validate_image(reference, "reference image")

    normalized = resize_to_px_per_mm(
        image,
        image_px_per_mm,
        canonical_px_per_mm,
        min_px_per_mm
    )

    # The frame may be larger than the reference (the camera's field of
    # view is taller than the board) but must not be clearly smaller,
    # or part of the region was never imaged.
    for side, have, need in (
        ("width", normalized.shape[1], reference.shape[1]),
        ("height", normalized.shape[0], reference.shape[0]),
    ):
        if have < need * (1 - MAX_SIZE_SHORTFALL):
            raise AlignmentError(
                f"Inspection image {side} covers {have} px at canonical "
                f"scale but its reference needs {need} px. Check the "
                f"image and its pixel-to-mm metadata."
            )

    return align(normalized, reference)
