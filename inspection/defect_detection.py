
"""
OpenCV visual-difference detection for Inspectra (M3).

Aligns an inspection region to its golden reference, calculates
pixel differences, thresholds them and extracts defect candidates.
"""

from __future__ import annotations

from dataclasses import dataclass, fields
from pathlib import Path
from typing import Optional

import cv2
import numpy as np

from inspection.preprocess import prepare_region, to_gray
from inspection.local_comparison import local_reference, structural_evidence


    # Base difference threshold. Structural corroboration can admit weaker pixels.
MIN_DIFFERENCE = 30.0

# Pixels this close to the edge of the aligned area are ignored:
# interpolation there blends in the black border.
EDGE_MARGIN_PX = 4


@dataclass(frozen=True)
class DetectionSettings:
    """
    OpenCV difference-detection settings: the "cv" section of
    config/machine.yaml. Tune them with `python -m inspection.evaluate`.
    """

    # Smallest difference (0-255) that can count as a defect.
    min_difference: float = MIN_DIFFERENCE
    # Smallest defect area, in px at processing.px_per_mm.
    min_blob_area: float = 20.0
    # Gaussian blur before differencing (odd size; 1 = none).
    blur_kernel: int = 5
    # Open/close kernel that removes speckle and joins fragments.
    morphology_kernel: int = 3
    # Compare colour, not just brightness: in grey, a green solder-mask
    # gap on a green copper trace can almost disappear.
    colour_difference: bool = False
    # Remove a global brightness/contrast change (lighting) before
    # comparing.
    match_lighting: bool = False
    # Keep thin features the opening would erase (opens, spurs):
    # differences narrower than the morphology kernel survive when
    # they are at least this strong (0 = off).
    thin_feature_difference: float = 0.0
    # Difference regions closer than this (mm, gap between their boxes)
    # are one candidate: the fragments of one scratch or burn. Farther
    # apart they stay separate defects. 0 = no grouping.
    group_distance_mm: float = 0.0
    # A capture pixel is compared with the range of the reference's values
    # within this many px (at the canonical resolution), so edges
    # misplaced by less are not differences (see difference_map). 0 = a
    # plain pixel-to-pixel difference.
    edge_tolerance_px: int = 0
    # After lighting is matched, a golden reference taken with the same
    # camera and lighting differs from a good board by noise only (90 %
    # of pixels within 1-2 levels). Above this (90th percentile, levels,
    # any channel) the reference itself does not look like the board, and
    # the region is reported as such. 0 = not checked.
    max_reference_residual: float = 0.0
    # Maximum residual motion after global alignment, in canonical pixels.
    local_alignment_px: float = 0.0
    structural_comparison: bool = False

    @classmethod
    def from_config(cls, config: Optional[dict]) -> "DetectionSettings":
        section = (config or {}).get("cv") or {}
        known = {item.name for item in fields(cls)}
        unknown = set(section) - known

        if unknown:
            raise ValueError(
                f"Unknown cv setting(s) in machine.yaml: {sorted(unknown)}"
            )

        return cls(**section)

    def replace(self, **changes) -> "DetectionSettings":
        values = {item.name: getattr(self, item.name) for item in fields(self)}
        values.update(changes)
        return DetectionSettings(**values)


def load_detection_settings(path: Optional[Path] = None) -> DetectionSettings:
    """The cv section of config/machine.yaml (defaults when absent)."""

    from inspection.scan_plan import load_config

    return DetectionSettings.from_config(load_config(path))


# Lighting changes are modest; a fit outside these means the reference
# does not look like the board under other light (a wrong board, or a
# golden image rendered in other colours) and is not applied.
LIGHTING_GAIN_RANGE = (0.6, 1.6)
LIGHTING_MAX_OFFSET = 80.0


def match_lighting(
    image: np.ndarray, reference: np.ndarray, mask: np.ndarray,
    report: Optional[list] = None,
) -> np.ndarray:
    """
    Returns the reference as it would look under the capture's lighting:
    one gain and offset per channel, fitted by least squares over the
    valid (aligned) pixels and refitted without the worst 5 % so defects
    do not skew it, then clipped to 0-255 like the camera clips.

    Changing the reference rather than the capture means a part of the
    capture that the brighter light saturated is saturated in both, so
    it does not show up as a difference, while a real defect still does.

    report, when given, receives one entry per channel fitted:
    {"channel", "gain", "offset", "applied"}. A channel whose fit is
    outside LIGHTING_GAIN_RANGE / LIGHTING_MAX_OFFSET is left as it is
    (applied False): the caller should say the comparison is unreliable.
    """

    valid = mask > 0

    if valid.sum() < 100:
        return reference

    adjusted = reference.astype(np.float32)
    channels = 1 if reference.ndim == 2 else reference.shape[2]

    for channel in range(channels):
        target = image if channels == 1 else image[:, :, channel]
        source = adjusted if channels == 1 else adjusted[:, :, channel]

        # float64: np.polyfit on float32 loses its precision over the
        # millions of pixels of a full region (it returned a gain of 0.26
        # where the data's is 0.89), so every fit was rejected and lighting
        # was never matched on real-size regions.
        stride = max(1, int(np.sqrt(valid.size / 75000)))
        sample = np.s_[::stride, ::stride]
        y = target[sample][valid[sample]].astype(np.float64)
        x = source[sample][valid[sample]].astype(np.float64)

        # Clipped capture pixels say nothing about the mapping.
        usable = (y > 2) & (y < 253) & (x > 2) & (x < 253)
        x, y = x[usable], y[usable]

        if x.size < 100 or float(x.std()) < 1.0:
            continue

        gain, offset = np.polyfit(x, y, 1)
        residual = np.abs(gain * x + offset - y)
        keep = residual <= np.percentile(residual, 95)
        if x[keep].std() < 1.0:
            continue
        gain, offset = np.polyfit(x[keep], y[keep], 1)

        # Lighting changes are modest; a wild fit means something else
        # (e.g. a wrong board) and is better left to show as differences.
        applied = (LIGHTING_GAIN_RANGE[0] <= gain <= LIGHTING_GAIN_RANGE[1]
                   and abs(offset) <= LIGHTING_MAX_OFFSET)
        if report is not None:
            report.append({"channel": channel, "gain": round(float(gain), 3),
                           "offset": round(float(offset), 2), "applied": bool(applied)})
        if not applied:
            continue

        mapped = source * gain + offset

        if channels == 1:
            adjusted = mapped
        else:
            adjusted[:, :, channel] = mapped

    return np.clip(adjusted, 0, 255).astype(np.uint8)


def _match_shading(image, reference, mask):
    """Fit gradual shading and diffuse highlights across the board.

    Robust tile medians and a low-order surface avoid fitting individual
    components, scratches or highlights. Preserve the original capture.
    """
    h, w = image.shape[:2]
    if min(h, w) < 64:
        return reference
    src, dst = to_gray(reference), to_gray(image)
    samples = []
    for rows in np.array_split(np.arange(h), 8):
        for cols in np.array_split(np.arange(w), 8):
            tile = np.s_[rows[0]:rows[-1]+1, cols[0]:cols[-1]+1]
            a, b = src[tile], dst[tile]
            valid = (mask[tile] > 0) & (a > 5) & (a < 250) & (b > 5) & (b < 250)
            if valid.sum() < 0.5 * valid.size:
                continue
            delta = b[valid].astype(np.int16) - a[valid]
            u, v = cols.mean() / w - 0.5, rows.mean() / h - 0.5
            samples.append((u, v, 1, u*u, v*v, u*v, np.median(delta)))
    if len(samples) < 32:
        return reference
    samples = np.array(samples)
    x, y = samples[:, :-1], samples[:, -1]
    fit = np.linalg.lstsq(x, y, rcond=None)[0]
    keep = np.abs(x @ fit - y) <= 6
    if keep.mean() < 0.75:
        return reference
    fit = np.linalg.lstsq(x[keep], y[keep], rcond=None)[0]
    if np.ptp(x @ fit) < 4:
        return reference
    dx, dy, offset, qx, qy, cross = fit.astype(np.float32)
    u = np.arange(w, dtype=np.float32) / w - 0.5
    v = np.arange(h, dtype=np.float32) / h - 0.5
    field = offset + u * (dx + qx*u) + (v * (dy + qy*v))[:, None]
    field += cross * v[:, None] * u
    shift = np.clip(np.rint(field), -24, 24).astype(np.int16)
    if reference.ndim == 3:
        shift = shift[:, :, None]
    return np.clip(reference.astype(np.int16) + shift, 0, 255).astype(np.uint8)


def _difference_threshold(values, otsu, minimum):
    # Estimate noise from typical pixels, not the largest defect. Cap
    # Otsu's influence so a very bright spot cannot hide smaller changes.
    sample = values[::max(1, values.size // 65536)].astype(np.float32)
    median = float(np.median(sample))
    mad = float(np.median(np.abs(sample - median)))
    noise = min(median + 4.5 * 1.4826 * mad, minimum * 1.5)
    floor = max(minimum, noise)
    return max(floor, min(otsu, floor + 12))


def _beyond(capture: np.ndarray, reference: np.ndarray, tolerance_px: int) -> np.ndarray:
    """
    How far each capture value lies outside the range of the reference's
    values within tolerance_px of the pixel (per channel, float32).
    0 tolerance: the plain absolute difference.
    """
    capture = capture.astype(np.float32)
    reference = reference.astype(np.float32)
    if tolerance_px <= 0:
        return np.abs(capture - reference)
    kernel = cv2.getStructuringElement(
        cv2.MORPH_ELLIPSE, (2 * tolerance_px + 1, 2 * tolerance_px + 1)
    )
    low = cv2.erode(reference, kernel, borderType=cv2.BORDER_REPLICATE)
    high = cv2.dilate(reference, kernel, borderType=cv2.BORDER_REPLICATE)
    return np.maximum(low - capture, 0) + np.maximum(capture - high, 0)


def difference_map(
    aligned: np.ndarray, reference: np.ndarray, colour: bool,
    tolerance_px: int = 0,
) -> np.ndarray:
    """
    Per-pixel difference, 0-255. In colour mode: the largest difference
    over the L, a and b channels of CIE Lab, so a change of hue counts
    even when brightness stays the same.

    tolerance_px: a capture pixel differs only by how far it lies outside
    the range of the reference's values within this distance. An edge
    misplaced by less (sub-pixel residual of the alignment, different
    resampling of the two images) is not a difference: at a bright pad
    ring next to a dark drill hole, half a pixel moves a pixel by 80
    levels. A real defect (a missing pad, an extra spur, a burn, a gap
    in a trace wider than the tolerance) differs from every reference
    value around it and still shows.
    """

    if not colour or aligned.ndim == 2 or reference.ndim == 2:
        beyond = _beyond(to_gray(aligned), to_gray(reference), tolerance_px)
        return np.clip(beyond, 0, 255).astype(np.uint8)

    reference_lab = cv2.cvtColor(reference[:, :, :3], cv2.COLOR_BGR2LAB)
    aligned_lab = cv2.cvtColor(aligned[:, :, :3], cv2.COLOR_BGR2LAB)
    per_channel = _beyond(aligned_lab, reference_lab, tolerance_px)

    # a and b span a smaller range than L in OpenCV's 8-bit Lab, so they
    # are scaled up to weigh about as much as a brightness change.
    per_channel = per_channel.astype(np.float32)
    per_channel[:, :, 1:] *= 2.0

    return np.clip(per_channel.max(axis=2), 0, 255).astype(np.uint8)


@dataclass
class DefectDetectionResult:
    defects: list[dict]
    aligned_image: np.ndarray
    difference_image: np.ndarray
    threshold_image: np.ndarray
    alignment_method: str
    alignment_score: float
    # Actual threshold after noise estimation and Otsu limiting.
    otsu_threshold: float
    alignment_transform: np.ndarray
    # False when the lighting model could not map the reference onto the
    # image (see match_lighting); None when lighting is not matched.
    lighting_matched: Optional[bool] = None
    lighting_fit: Optional[list] = None
    # Difference regions before grouping (group_distance_mm).
    regions_before_grouping: int = 0
    # 90th percentile of |capture - reference| per channel after lighting
    # matching and blur, over the valid pixels (levels).
    reference_residual: Optional[list] = None


def detect_defects(
    inspection_image: np.ndarray,
    reference_image: np.ndarray,
    image_px_per_mm: float,
    canonical_px_per_mm: float = 40.0,
    min_blob_area: Optional[float] = None,
    morphology_kernel_size: Optional[int] = None,
    min_difference: Optional[float] = None,
    blur_kernel_size: Optional[int] = None,
    settings: Optional[DetectionSettings] = None,
    diagnostics=None,
    comparison=None,
) -> DefectDetectionResult:
    """
    Detect visual differences between one inspection region and its
    golden reference.

    Bounding boxes are returned in the aligned reference image's
    coordinate system as [x1, y1, x2, y2].

    The pixel threshold uses robust noise and bounded Otsu. With structural
    comparison, weaker changes also need SSIM and edge evidence.

    `settings` (default: DetectionSettings()) holds every tuning knob;
    the separate keyword arguments override single values.
    """

    settings = (settings or DetectionSettings()).replace(**{
        name: value
        for name, value in (
            ("min_blob_area", min_blob_area),
            ("morphology_kernel", morphology_kernel_size),
            ("min_difference", min_difference),
            ("blur_kernel", blur_kernel_size),
        )
        if value is not None
    })

    min_blob_area = settings.min_blob_area
    morphology_kernel_size = settings.morphology_kernel
    min_difference = settings.min_difference
    blur_kernel_size = settings.blur_kernel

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
    prepare = prepare_region if comparison is None else comparison.prepare
    alignment = prepare(
        image=inspection_image,
        image_px_per_mm=image_px_per_mm,
        reference=reference_image,
        canonical_px_per_mm=canonical_px_per_mm,
    )

    if diagnostics is not None:
        diagnostics("Alignment", reference_image, alignment.image, alignment.mask)

    reference_view = reference_image
    aligned_view = alignment.image

    if reference_view.ndim != aligned_view.ndim:
        reference_view = to_gray(reference_view)
        aligned_view = to_gray(aligned_view)

    if settings.local_alignment_px > 0:
        reference_view = local_reference(aligned_view, reference_view, alignment.mask,
                                         settings.local_alignment_px)

    # A sharp pad and a compressed, colour-fringed pad can otherwise bias
    # the gain estimate for the entire board before the images are matched.
    early = getattr(comparison, "preprocess_before_lighting", False)
    if early:
        reference_view, aligned_view = comparison.preprocess(
            reference_view, aligned_view, alignment.mask
        )

    lighting_fit = None
    if settings.match_lighting:
        lighting_fit = []
        reference_view = match_lighting(
            aligned_view, reference_view, alignment.mask, report=lighting_fit
        )
        if lighting_fit and all(entry["applied"] for entry in lighting_fit):
            reference_view = _match_shading(aligned_view, reference_view, alignment.mask)

    if comparison is not None and not early:
        reference_view, aligned_view = comparison.preprocess(
            reference_view, aligned_view, alignment.mask
        )

    # A light blur stops sensor noise and sub-pixel misalignment from
    # showing up as differences.
    if blur_kernel_size > 1:
        blur = (blur_kernel_size | 1, blur_kernel_size | 1)
        reference_view = cv2.GaussianBlur(reference_view, blur, 0)
        aligned_view = cv2.GaussianBlur(aligned_view, blur, 0)

    if diagnostics is not None:
        diagnostics("Pre-processing", reference_view, aligned_view, alignment.mask)

    # 2. Calculate absolute pixel differences.
    compute_difference = difference_map if comparison is None else comparison.difference
    difference = compute_difference(
        aligned_view, reference_view, settings.colour_difference,
        settings.edge_tolerance_px,
    )

    # Only compare where the inspection image covers the reference,
    # away from the interpolated border and from the reference's own
    # edges (the board edge, where belt can show after sub-pixel
    # alignment). The zero border makes erode trim the image edges too;
    # by default it treats outside pixels as valid.
    valid_mask = cv2.erode(
        alignment.mask,
        np.ones((2 * EDGE_MARGIN_PX + 1, 2 * EDGE_MARGIN_PX + 1), np.uint8),
        borderType=cv2.BORDER_CONSTANT,
        borderValue=0,
    )

    # 3. Use only valid pixels when calculating Otsu's threshold.
    signal = (difference if comparison is None else
              comparison.threshold_input(difference, valid_mask, min_difference))
    valid_pixels = signal[valid_mask > 0]

    if valid_pixels.size == 0:
        raise ValueError("No valid overlapping image area after alignment")

    # How far the (lighting-matched) reference is from the capture over
    # the whole region: noise for a faithful reference, more when the
    # reference was taken or rendered differently.
    residual = np.abs(
        aligned_view.astype(np.int16) - reference_view.astype(np.int16)
    )[valid_mask > 0]
    reference_residual = np.atleast_1d(
        np.percentile(residual, 90, axis=0)
    ).round(1).tolist()

    otsu_threshold, _ = cv2.threshold(
        valid_pixels.reshape(-1, 1),
        0,
        255,
        cv2.THRESH_BINARY + cv2.THRESH_OTSU,
    )

    threshold = _difference_threshold(valid_pixels, float(otsu_threshold), float(min_difference))

    del residual
    # 4. Keep weak pixels connected to a strong seed. Skip the structural
    # pass when even the largest difference is below its evidence floor.
    if settings.structural_comparison and valid_pixels.max() >= .65 * min_difference:
        evidence = structural_evidence if comparison is None else comparison.evidence
        strong, weak = evidence(aligned_view, reference_view, signal,
                                threshold, min_difference, settings.edge_tolerance_px)
    else:
        strong, weak = signal >= threshold, signal >= min_difference
    strong &= valid_mask > 0
    weak = (weak & (valid_mask > 0)).astype(np.uint8)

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

    opened = cv2.morphologyEx(
        threshold_image,
        cv2.MORPH_OPEN,
        kernel,
    )

    if settings.thin_feature_difference > 0:
        # Top-hat: what the opening removed. Keep the parts of it that
        # are strong differences (a thin cut or stub), drop the speckle.
        removed = cv2.subtract(threshold_image, opened)
        strong_thin = (
            (removed > 0) & (difference >= settings.thin_feature_difference)
        )
        opened[strong_thin] = 255

    threshold_image = opened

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

    regions = []

    for contour in contours:
        # The minimum area applies to each region as before: grouping
        # only joins regions that are defects on their own, so it never
        # makes noise specks count by adding them up.
        if float(cv2.contourArea(contour)) < min_blob_area:
            continue

        x, y, width, height = cv2.boundingRect(contour)
        region_mask = threshold_image[y:y + height, x:x + width] > 0
        regions.append({
            "box": [int(x), int(y), int(x + width), int(y + height)],
            "area": float(cv2.contourArea(contour)),
            "pixels": int(region_mask.sum()),
            "difference_sum": float(difference[y:y + height, x:x + width][region_mask].sum()),
            "fragments": 1,
        })

    # 7. Fragments of one physical defect (a scratch broken by the
    # threshold, a burn with gaps) closer than group_distance_mm are one
    # candidate, reporting how many fragments it joined.
    gap_px = int(round(settings.group_distance_mm * canonical_px_per_mm))
    grouped = group_regions(regions, gap_px) if gap_px > 0 else regions

    defects = []

    for group in grouped:
        if group["area"] < min_blob_area or group["pixels"] == 0:
            continue

        defects.append({
            "class": "visual_difference",
            "bbox_px": group["box"],
            "area_px": round(group["area"], 2),
            "mean_difference": round(group["difference_sum"] / group["pixels"], 2),
            "fragments": group["fragments"],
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
        alignment_transform=alignment.transform,
        lighting_matched=(
            None if lighting_fit is None
            else all(entry["applied"] for entry in lighting_fit)
        ),
        lighting_fit=lighting_fit,
        regions_before_grouping=len(regions),
        reference_residual=reference_residual,
    )


def group_regions(regions: list[dict], gap_px: int) -> list[dict]:
    """
    Joins difference regions whose boxes are at most gap_px apart
    (single linkage: a chain of close fragments is one group). Each group
    keeps the union box, the summed area, pixels and difference, and the
    number of fragments it was made of.
    """

    parent = list(range(len(regions)))

    def root(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    # Sweep horizontally, then test Euclidean separation. Diagonal gaps
    # longer than the physical tolerance should remain separate.
    order = sorted(range(len(regions)), key=lambda i: regions[i]["box"][0])
    for pos, i in enumerate(order):
        a = regions[i]["box"]
        for index in range(pos + 1, len(order)):
            j = order[index]
            b = regions[j]["box"]
            dx = max(0, b[0] - a[2])
            if dx > gap_px:
                break
            dy = max(0, a[1] - b[3], b[1] - a[3])
            if dx*dx + dy*dy <= gap_px*gap_px:
                parent[root(i)] = root(j)

    groups: dict[int, dict] = {}
    for i, region in enumerate(regions):
        group = groups.setdefault(root(i), {
            "box": list(region["box"]), "area": 0.0, "pixels": 0,
            "difference_sum": 0.0, "fragments": 0,
        })
        box = group["box"]
        group["box"] = [min(box[0], region["box"][0]), min(box[1], region["box"][1]),
                        max(box[2], region["box"][2]), max(box[3], region["box"][3])]
        group["area"] += region["area"]
        group["pixels"] += region["pixels"]
        group["difference_sum"] += region["difference_sum"]
        group["fragments"] += region["fragments"]

    return list(groups.values())
