"""
Stitch a board's region images into one board image (M3).

The scan plan (inspection/scan_plan.py) keeps at least camera.min_overlap
between neighbouring frames, even with belt overshoot, so each pair of
neighbours shares a strip of the board. Stitching:

1. resamples every region image to the canonical px/mm;
2. places each one at its reported camera position (scan_x_mm);
3. refines each placement by phase-correlating the shared strip with
   the previous frame (fixes encoder / overshoot errors of a few mm);
4. blends the overlaps with linear feathering so no seams show.

    from inspection.stitch import stitch_regions
    result = stitch_regions(images, scan_x_mm, px_per_mm, canonical_px_per_mm=40)
    cv2.imwrite("board.png", result.image)
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence

import cv2
import numpy as np

from inspection.preprocess import resize_to_px_per_mm, to_gray

# Phase-correlation peaks below this are treated as unreliable.
MIN_RESPONSE = 0.05


@dataclass
class StitchResult:

    # The stitched board image at canonical_px_per_mm.
    image: np.ndarray

    # Where each region's top-left corner landed in the stitched image (px).
    offsets_px: list[tuple[int, int]]

    # Refinement applied to each region relative to its reported position
    # (mm, x and y). Region 1 is the anchor and is always (0, 0).
    corrections_mm: list[tuple[float, float]]

    # Phase-correlation response per joint (region i with i-1); 0 for the
    # first region, None where the refinement was not used.
    joint_scores: list[float | None]


def _measure_shift(
    previous: np.ndarray,
    current: np.ndarray,
    overlap_px: int
) -> tuple[float, float, float] | None:
    """
    Shift (dx, dy) to apply to `current` so its left strip matches the
    right strip of `previous`, given they overlap by overlap_px nominally.
    """

    height = min(previous.shape[0], current.shape[0])

    if overlap_px < 16 or height < 16:
        return None

    left = to_gray(previous)[:height, -overlap_px:].astype(np.float32)
    right = to_gray(current)[:height, :overlap_px].astype(np.float32)

    window = cv2.createHanningWindow((overlap_px, height), cv2.CV_32F)

    (dx, dy), response = cv2.phaseCorrelate(right, left, window)

    return dx, dy, response


def _feather_weights(height: int, width: int) -> np.ndarray:
    """Weights that fall linearly towards the left and right edges."""

    columns = np.arange(width, dtype=np.float32)
    ramp = np.minimum(columns + 1, width - columns)

    return np.repeat(ramp[np.newaxis, :], height, axis=0)


def stitch_regions(
    images: Sequence[np.ndarray],
    scan_x_mm: Sequence[float],
    px_per_mm: Sequence[float],
    canonical_px_per_mm: float,
    max_correction_mm: float = 3.0,
    refine: bool = True
) -> StitchResult:
    """
    images, scan_x_mm and px_per_mm are per region, in region order
    (left to right). scan_x_mm and px_per_mm are the values the backend
    stores for each uploaded region image.
    """

    if not (len(images) == len(scan_x_mm) == len(px_per_mm)) or not images:
        raise ValueError("Need the same, non-zero number of images, positions and resolutions")

    scale = canonical_px_per_mm

    frames = [
        resize_to_px_per_mm(image, ppm, scale)
        for image, ppm in zip(images, px_per_mm)
    ]

    max_correction_px = max_correction_mm * scale

    positions: list[list[float]] = [[scan_x_mm[0] * scale, 0.0]]
    corrections: list[tuple[float, float]] = [(0.0, 0.0)]
    scores: list[float | None] = [0.0]

    for index in range(1, len(frames)):

        # Position from the reported camera movement, relative to the
        # previous frame's refined position.
        moved_px = (scan_x_mm[index] - scan_x_mm[index - 1]) * scale
        x = positions[index - 1][0] + moved_px
        y = positions[index - 1][1]

        correction = (0.0, 0.0)
        score: float | None = None

        if refine:

            overlap_px = int(round(frames[index - 1].shape[1] - moved_px))
            overlap_px = min(overlap_px, frames[index].shape[1])
            measured = _measure_shift(frames[index - 1], frames[index], overlap_px)

            if measured is not None:

                dx, dy, response = measured
                score = float(response)

                if (
                    response >= MIN_RESPONSE
                    and abs(dx) <= max_correction_px
                    and abs(dy) <= max_correction_px
                ):
                    # The shift is measured against the nominal overlap,
                    # so it corrects the reported movement.
                    x += dx
                    y += dy
                    correction = (dx / scale, dy / scale)

        positions.append([x, y])
        corrections.append((round(correction[0], 3), round(correction[1], 3)))
        scores.append(score)

    # Shift everything so the stitched image starts at (0, 0).
    min_x = min(position[0] for position in positions)
    min_y = min(position[1] for position in positions)

    offsets = [
        (int(round(position[0] - min_x)), int(round(position[1] - min_y)))
        for position in positions
    ]

    width = max(x + frame.shape[1] for (x, _), frame in zip(offsets, frames))
    height = max(y + frame.shape[0] for (_, y), frame in zip(offsets, frames))
    channels = 1 if frames[0].ndim == 2 else frames[0].shape[2]

    accumulated = np.zeros((height, width, channels), dtype=np.float32)
    weights = np.zeros((height, width, 1), dtype=np.float32)

    for (x, y), frame in zip(offsets, frames):

        pixels = frame.reshape(frame.shape[0], frame.shape[1], channels).astype(np.float32)
        weight = _feather_weights(frame.shape[0], frame.shape[1])[..., np.newaxis]

        accumulated[y:y + frame.shape[0], x:x + frame.shape[1]] += pixels * weight
        weights[y:y + frame.shape[0], x:x + frame.shape[1]] += weight

    stitched = accumulated / np.maximum(weights, 1e-6)
    stitched = np.clip(stitched, 0, 255).astype(frames[0].dtype)

    if channels == 1:
        stitched = stitched[..., 0]

    return StitchResult(
        image=stitched,
        offsets_px=offsets,
        corrections_mm=corrections,
        joint_scores=scores
    )
