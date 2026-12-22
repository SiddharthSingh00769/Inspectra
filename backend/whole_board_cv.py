"""Shared whole-board photo pipeline for registration, inspection and the local lab."""
import cv2
import numpy as np

from inspection.defect_detection import EDGE_MARGIN_PX
from inspection.golden_reference import GoldenImageError, analyse_golden
from inspection.inspection import inspect_regions
from backend.lab_refinement import assess, exterior
from backend.lab_tiles import TileComparison, scale_settings


def locate_photo(frame, camera, width, height, confidence, calibration, allow_turns, design_aspect=None):
    # Always use registration geometry first. Retry sideways photos only if needed.
    for turns in ([False, True] if allow_turns else [False]):
        try:
            return analyse_golden(frame, camera, width, height, min_confidence=confidence,
                                  allow_turns=turns, calibration=calibration,
                                  design_aspect=design_aspect)
        except GoldenImageError as exc:
            if turns or not allow_turns or exc.code != "size_mismatch":
                raise


def colour_limit(region, processed, baseline):
    """Estimate background variation after detection, without editing its inputs."""
    # Never relax an unsuccessful lighting fit or a broad scene change.
    changed = region["threshold_image"]
    if (not region["lighting_matched"] or baseline <= 0
            or cv2.countNonZero(changed) > .05 * changed.size):
        return baseline
    valid = cv2.erode(processed["mask"], np.ones((2 * EDGE_MARGIN_PX + 1,) * 2, np.uint8),
                      borderType=cv2.BORDER_CONSTANT, borderValue=0)
    # Exclude all suspected pixels and their immediate surroundings, even
    # candidates omitted from the persistent-change preview.
    clean = (valid > 0) & (cv2.dilate(changed, np.ones((5, 5), np.uint8)) == 0)
    if clean.mean() < .75:
        return baseline
    # Sample the full field with bounded scratch memory on large boards.
    stride = max(1, int(np.ceil(np.sqrt(clean.size / 200_000))))
    sample = np.s_[::stride, ::stride]
    keep = clean[sample]
    if keep.sum() < 1024:
        return baseline
    delta = processed["left"][sample].astype(np.int16) - processed["right"][sample]
    values = delta[keep]
    centre = np.median(values, axis=0)
    if np.max(np.abs(centre)) > baseline / 2:
        return baseline
    # A broad local colour cast is not random capture noise.
    h, w = keep.shape
    for rows in np.array_split(np.arange(h), 4):
        for cols in np.array_split(np.arange(w), 4):
            if not len(rows) or not len(cols):
                return baseline
            block = np.s_[rows[0]:rows[-1]+1, cols[0]:cols[-1]+1]
            if keep[block].mean() < .5:
                return baseline
            bias = np.median(delta[block][keep[block]], axis=0)
            if np.max(np.abs(bias)) > baseline:
                return baseline
    # Three robust standard deviations, capped at twice the configured
    # baseline. Still compare against the original, unmasked 90th percentile.
    mad = np.median(np.abs(values - centre), axis=0)
    return float(np.clip(np.ceil(3 * 1.4826 * np.max(mad)), baseline, 2 * baseline))


def review_message(region, reason, limit):
    """Explain the quality gate without guessing how the photos were taken."""
    if not region["defects"]:
        return reason
    if region["lighting_matched"] is False:
        return "The brightness and colour adjustment was outside the accepted range. Check the highlighted areas manually."
    residual = max(region["reference_residual"])
    return (f"The remaining colour difference was {residual:g} (limit {limit:g}). "
            "This check uses the 90th percentile across the image. "
            "Resizing, focus or small shifts can affect it even under the same lighting.")


def compare_grid(reference, capture, ppm, tuning, tiles, trace=None):
    processed = {}

    def observe(name, left, right, mask):
        if trace:
            trace(name, left, right, mask)
        if name == "Pre-processing":
            processed.update(left=left, right=right, mask=mask)

    output = inspect_regions([dict(region_no=1, scan_x_mm=0, image=capture,
                                   reference=reference, image_px_per_mm=ppm)],
                             canonical_px_per_mm=ppm, stitch=False, settings=tuning,
                             whole_board=True, diagnostics=observe, comparison=tiles)
    return output, processed


def confirm_changes(reference, capture, backgrounds, jpeg, processed, region, tiles, tuning,
                    metrics, record=None):
    exteriors = [exterior(im, hint) for im, hint in zip((reference, capture), backgrounds)]
    return assess(processed, region, tiles, tuning, exteriors, jpeg, metrics, record)


def check_colour(output, baseline, limit):
    if not output["reference_mismatches"]:
        return
    region = output["regions"][0]
    if region["lighting_matched"] and baseline < max(region["reference_residual"]) <= limit:
        output["reference_mismatches"].clear()
    else:
        issue = output["reference_mismatches"][0]
        issue["reason"] = review_message(region, issue["reason"], limit)


def inspect_photo_grid(reference, capture, golden, photo, canonical, settings):
    ppm = photo["comparison_ppm"]
    tuning = scale_settings(settings, ppm / canonical)
    jpeg = (golden.get("source_jpeg", False), photo.get("source_jpeg", False))
    tiles = TileComparison(photo_jpeg=jpeg)
    output, processed = compare_grid(reference, capture, ppm, tuning, tiles)
    region = output["regions"][0]
    if not region["aligned"]:
        return output
    baseline = tuning.max_reference_residual
    check_colour(output, baseline, colour_limit(region, processed, baseline))
    if not region["defects"]:
        return output

    backgrounds = [item.get("background_hint") for item in (golden, photo)]
    selected = confirm_changes(reference, capture, backgrounds, jpeg, processed, region,
                               tiles, tuning, {})
    # Keep the original evidence available for AI matching, even for glare and fine lines.
    output["raw_candidates"] = output["defects"]
    region.update(defects=selected, defect_count=len(selected))
    output.update(defects=selected, total_candidates=len(selected), unique_defects=len(selected))
    if not selected:
        output["reference_mismatches"].append({
            "region_no": 1,
            "reason": "OpenCV detected possible differences, but the second comparison could not confirm them. Inspect the board manually.",
        })
    return output
