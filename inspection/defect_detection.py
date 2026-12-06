
"""
OpenCV visual-difference detection for Inspectra (M3).

Aligns an inspection region to its golden reference, calculates
pixel differences, thresholds them and extracts defect candidates.
"""

from __future__ import annotations

from dataclasses import dataclass

import cv2
import numpy as np

from inspection.preprocess import prepare_region, to_gray


# Smallest grey-level difference (0-255) that can count as a defect.
MIN_DIFFERENCE = 30.0

# Pixels this close to the edge of the aligned area are ignored:
# interpolation there blends in the black border.
EDGE_MARGIN_PX = 4


@dataclass
class DefectDetectionResult:
    defects: list[dict]
    aligned_image: np.ndarray
    difference_image: np.ndarray
    threshold_image: np.ndarray
    alignment_method: str
    alignment_score: float
    # Threshold actually applied: max(Otsu, min_difference).
    otsu_threshold: float
    alignment_transform: np.ndarray


def detect_defects(
    inspection_image: np.ndarray,
    reference_image: np.ndarray,
    image_px_per_mm: float,
    canonical_px_per_mm: float = 40.0,
    min_blob_area: float = 20.0,
    morphology_kernel_size: int = 3,
    min_difference: float = MIN_DIFFERENCE,
    blur_kernel_size: int = 5,
) -> DefectDetectionResult:
    """
    Detect visual differences between one inspection region and its
    golden reference.

    Bounding boxes are returned in the aligned reference image's
    coordinate system as [x1, y1, x2, y2].

    The difference threshold is Otsu's, but never below min_difference
    grey levels: Otsu always splits an image in two, so on a clean
    board it would otherwise turn sensor noise into candidates.
    """

    if inspection_image is None or reference_image is None:
        raise ValueError("Inspection and reference images are required")

    if inspection_image.size == 0 or reference_image.size == 0:
        raise ValueError("Input images cannot be empty")

    if image_px_per_mm <= 0 or canonical_px_per_mm <= 0:
        raise ValueError("Image resolutions must be positive")

    if min_blob_area < 0:
        raise ValueError("Minimum blob area cannot be negative")

    if morphology_kernel_size < 1:
        raise ValueError("Morphology kernel size must be positive")

    # 1. Normalize and align inspection image to golden reference.
    alignment = prepare_region(
        image=inspection_image,
        image_px_per_mm=image_px_per_mm,
        reference=reference_image,
        canonical_px_per_mm=canonical_px_per_mm,
    )

    reference_gray = to_gray(reference_image)
    aligned_gray = to_gray(alignment.image)

    # A light blur stops sensor noise and sub-pixel misalignment from
    # showing up as differences.
    if blur_kernel_size > 1:
        blur = (blur_kernel_size | 1, blur_kernel_size | 1)
        reference_gray = cv2.GaussianBlur(reference_gray, blur, 0)
        aligned_gray = cv2.GaussianBlur(aligned_gray, blur, 0)

    # 2. Calculate absolute pixel differences.
    difference = cv2.absdiff(reference_gray, aligned_gray)

    # Only compare where the inspection image covers the reference,
    # away from the interpolated border.
    valid_mask = cv2.erode(
        alignment.mask,
        np.ones((2 * EDGE_MARGIN_PX + 1, 2 * EDGE_MARGIN_PX + 1), np.uint8),
    )

    # 3. Use only valid pixels when calculating Otsu's threshold.
    valid_pixels = difference[valid_mask > 0]

    if valid_pixels.size == 0:
        raise ValueError("No valid overlapping image area after alignment")

    otsu_threshold, _ = cv2.threshold(
        valid_pixels.reshape(-1, 1),
        0,
        255,
        cv2.THRESH_BINARY + cv2.THRESH_OTSU,
    )

    threshold = max(float(otsu_threshold), float(min_difference))

    # 4. Hysteresis threshold: a defect must reach `threshold` somewhere,
    # but its extent is everything connected to it above min_difference,
    # so a strong threshold does not clip the box.
    strong = (difference >= threshold) & (valid_mask > 0)
    weak = ((difference >= min_difference) & (valid_mask > 0)).astype(np.uint8)

    _, labels = cv2.connectedComponents(weak, connectivity=8)
    seeded = np.unique(labels[strong])
    seeded = seeded[seeded > 0]

    threshold_image = np.where(
        np.isin(labels, seeded), 255, 0
    ).astype(np.uint8)

    # 5. Remove isolated noise and close small gaps.
    kernel = cv2.getStructuringElement(
        cv2.MORPH_RECT,
        (morphology_kernel_size, morphology_kernel_size),
    )

    threshold_image = cv2.morphologyEx(
        threshold_image,
        cv2.MORPH_OPEN,
        kernel,
    )

    threshold_image = cv2.morphologyEx(
        threshold_image,
        cv2.MORPH_CLOSE,
        kernel,
    )

    threshold_image[valid_mask == 0] = 0

    # 6. Extract external contours.
    contours, _ = cv2.findContours(
        threshold_image,
        cv2.RETR_EXTERNAL,
        cv2.CHAIN_APPROX_SIMPLE,
    )

    defects = []

    for contour in contours:
        area = float(cv2.contourArea(contour))

        if area < min_blob_area:
            continue

        x, y, width, height = cv2.boundingRect(contour)

        region = difference[y:y + height, x:x + width]
        region_mask = threshold_image[y:y + height, x:x + width] > 0

        mean_difference = float(region[region_mask].mean())

        defects.append({
            "class": "visual_difference",
            "bbox_px": [
                int(x),
                int(y),
                int(x + width),
                int(y + height),
            ],
            "area_px": round(area, 2),
            "mean_difference": round(mean_difference, 2),
        })

    defects.sort(
        key=lambda defect: defect["area_px"],
        reverse=True,
    )

    return DefectDetectionResult(
        defects=defects,
        aligned_image=alignment.image,
        difference_image=difference,
        threshold_image=threshold_image,
        alignment_method=alignment.method,
        alignment_score=alignment.score,
        otsu_threshold=threshold,
        alignment_transform=alignment.transform
    )
