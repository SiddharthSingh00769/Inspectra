
"""
Central inspection pipeline for Inspectra (M3).

This is the ONLY OpenCV inspection path: the backend calls
inspect_regions() rather than keeping its own copy. It combines:

1. OpenCV image alignment and defect detection.
2. Pixel-to-board-millimetre coordinate conversion.
3. Duplicate-defect merging across overlapping regions.
4. Optional whole-board image stitching.

CV produces unclassified "visual_difference" candidates. AI
classification and the final PASS/FAIL/REVIEW decision are made by the
orchestrator (backend). A region that cannot be aligned is reported in
"alignment_failures" instead of stopping the run, so the board can be
sent to REVIEW with a reason.
"""

from __future__ import annotations

from typing import Optional

import numpy as np

from inspection.defect_detection import DetectionSettings, detect_defects
from inspection.preprocess import AlignmentError
from inspection.scan_plan import (
    region_bbox_to_board_mm,
    merge_overlapping_defects,
)
from inspection.stitch import stitch_regions


CV_CLASS = "visual_difference"


def _widespread_difference(mask: np.ndarray) -> bool:
    """Check actual changed pixels, since a merged box can span mostly empty space."""
    if np.count_nonzero(mask) < .40 * mask.size or min(mask.shape) < 4:
        return False
    # A large localized defect should still reach the normal classifier.
    tiles = (tile for row in np.array_split(mask, 4) for tile in np.array_split(row, 4, axis=1))
    return sum(np.count_nonzero(tile) >= .25 * tile.size for tile in tiles) >= 12


def inspect_regions(
    regions: list[dict],
    canonical_px_per_mm: float = 40.0,
    min_blob_area: Optional[float] = None,
    duplicate_iou_threshold: float = 0.5,
    stitch: bool = True,
    refine_stitching: bool = True,
    settings: Optional[DetectionSettings] = None,
    whole_board: bool = False,
    diagnostics=None,
    comparison=None,
) -> dict:
    """
    Process captured PCB regions against golden references.

    Required fields per region:
        region_no
        scan_x_mm             Planned camera position (the reference's)
        image                 Inspection image (NumPy array)
        reference             Golden reference at canonical_px_per_mm
        image_px_per_mm       Inspection image resolution

    Optional field:
        actual_scan_x_mm      Actual reported camera position.
                              Used for stitching when available.

    Candidate boxes: "bbox_px" is in pixels of the aligned region at
    canonical_px_per_mm (the reference's frame); "bbox_mm" is on the
    board, measured from the planned position, because alignment has
    already removed any camera overshoot.

    `settings` are the OpenCV detection settings (the cv section of
    machine.yaml); min_blob_area, when given, overrides theirs.
    For a whole-board photo, widespread differences combined with an
    unreliable reference require review before individual defects can be located.
    """

    if not regions:
        raise ValueError("At least one inspection region is required")

    required_fields = [
        "region_no",
        "scan_x_mm",
        "image",
        "reference",
        "image_px_per_mm",
    ]

    region_results = []
    all_defects = []
    alignment_failures = []
    # Regions whose golden reference the lighting model could not map
    # onto the capture: their differences may come from the reference.
    reference_mismatches = []

    # Inputs collected for whole-board stitching.
    stitch_images = []
    stitch_positions = []
    stitch_resolutions = []

    for region in regions:

        missing = [
            field for field in required_fields
            if field not in region
        ]

        if missing:
            raise ValueError(
                f"Region is missing required fields: {missing}"
            )

        region_no = int(region["region_no"])
        planned_x_mm = float(region["scan_x_mm"])
        image_px_per_mm = float(region["image_px_per_mm"])

        # Prefer actual camera position for stitching.
        # Fall back to planned position for synthetic tests.
        actual_x_mm = float(
            region.get("actual_scan_x_mm", planned_x_mm)
        )

        stitch_images.append(region["image"])
        stitch_positions.append(actual_x_mm)
        stitch_resolutions.append(image_px_per_mm)

        try:
            result = detect_defects(
                inspection_image=region["image"],
                reference_image=region["reference"],
                image_px_per_mm=image_px_per_mm,
                canonical_px_per_mm=canonical_px_per_mm,
                min_blob_area=min_blob_area,
                settings=settings,
                **({"diagnostics": diagnostics} if diagnostics is not None else {}),
                **({"comparison": comparison} if comparison is not None else {}),
            )

        except (AlignmentError, ValueError) as exc:
            # ImageValidationError is a ValueError too.
            reason = f"Region {region_no} could not be aligned: {exc}"

            alignment_failures.append({
                "region_no": region_no,
                "reason": reason,
            })

            region_results.append({
                "region_no": region_no,
                "planned_scan_x_mm": planned_x_mm,
                "actual_scan_x_mm": actual_x_mm,
                "aligned": False,
                "error": reason,
                "defect_count": 0,
                "defects": [],
            })
            continue

        poor_fit = result.lighting_matched is False
        high_residual = (
            settings is not None and settings.max_reference_residual > 0
            and result.reference_residual
            and max(result.reference_residual) > settings.max_reference_residual
        )
        # A board-wide mismatch would let an unrelated AI detection anywhere
        # on the PCB match one giant CV box. Keep the diagnostic mask and
        # report the unreliable comparison instead of classifying that box.
        unreliable = (whole_board and (poor_fit or high_residual)
                      and _widespread_difference(result.threshold_image))
        region_defects = []

        for candidate in ([] if unreliable else result.defects):

            bbox_px = candidate["bbox_px"]

            bbox_mm = region_bbox_to_board_mm(
                bbox_px,
                planned_x_mm,
                canonical_px_per_mm,
            )

            # Normalized difference strength, NOT AI confidence.
            confidence = min(
                1.0,
                max(0.0, candidate["mean_difference"] / 255.0)
            )

            defect = {
                "class": CV_CLASS,
                "confidence": round(confidence, 4),
                "bbox_px": [float(value) for value in bbox_px],
                "bbox_mm": bbox_mm,
                "area_px": float(candidate["area_px"]),
                "mean_difference": float(candidate["mean_difference"]),
                "region_no": region_no,
                "source": "CV",
                # Difference regions grouped into this one candidate.
                "fragments": int(candidate.get("fragments", 1)),
            }

            region_defects.append(defect)
            all_defects.append(defect)

        problem = None
        if poor_fit:
            channels = ", ".join(
                f"{'BGR'[entry['channel']] if len(result.lighting_fit) == 3 else 'grey'} "
                f"gain {entry['gain']:.2f} offset {entry['offset']:.0f}"
                for entry in result.lighting_fit if not entry["applied"]
            )
            problem = (
                f"its colours do not map onto this image by a lighting change "
                f"({channels}; a lighting change is a gain of 0.6-1.6 and an offset "
                "of at most 80)"
            )
        elif high_residual:
            problem = (
                "after matching the lighting it still differs from this image across "
                f"the region (90 % of pixels within {max(result.reference_residual):g} "
                f"levels; a reference taken with the same camera and lighting is "
                f"within {settings.max_reference_residual:g})"
            )
        if problem:
            if unreliable:
                fraction = np.count_nonzero(result.threshold_image) / result.threshold_image.size
                reason = (
                    f"Changes cover {fraction:.0%} of the board image. Individual defects "
                    "cannot be located reliably. Check the PCB type and retake the photo "
                    "with the same lighting, focus and camera position as the golden photo."
                )
            else:
                reason = (
                    f"Region {region_no}: the golden reference does not look like this "
                    f"board under any lighting: {problem}. Its differences may come from "
                    "the reference rather than the board; register a golden image taken "
                    "with the same camera and lighting"
                )
            reference_mismatches.append({
                "region_no": region_no,
                "reason": reason,
                "lighting_fit": result.lighting_fit,
                "reference_residual": result.reference_residual,
            })

        region_results.append({
            "region_no": region_no,
            "planned_scan_x_mm": planned_x_mm,
            "actual_scan_x_mm": actual_x_mm,
            "aligned": True,
            "lighting_matched": result.lighting_matched,
            "lighting_fit": result.lighting_fit,
            "reference_residual": result.reference_residual,
            "regions_before_grouping": result.regions_before_grouping,
            "error": None,
            "alignment_method": result.alignment_method,
            "alignment_score": result.alignment_score,
            "otsu_threshold": result.otsu_threshold,
            "defect_count": len(region_defects),
            "defects": region_defects,
            "aligned_image": result.aligned_image,
            "alignment_transform": result.alignment_transform,
            "difference_image": result.difference_image,
            "threshold_image": result.threshold_image,
        })

    # The same defect seen in two overlapping regions is reported once.
    merged_defects = merge_overlapping_defects(
        all_defects,
        iou_threshold=duplicate_iou_threshold,
    )

    output = {
        "status": "completed",
        "total_regions": len(regions),
        "total_candidates": len(all_defects),
        "unique_defects": len(merged_defects),
        "regions": region_results,
        "defects": merged_defects,
        "alignment_failures": alignment_failures,
        "reference_mismatches": reference_mismatches,
        "stitched_image": None,
        "stitching": None,
    }

    if stitch:
        stitched_result = stitch_regions(
            images=stitch_images,
            scan_x_mm=stitch_positions,
            px_per_mm=stitch_resolutions,
            canonical_px_per_mm=canonical_px_per_mm,
            max_correction_mm=3.0,
            refine=refine_stitching,
        )

        output["stitched_image"] = stitched_result.image
        output["stitching"] = {
            "offsets_px": stitched_result.offsets_px,
            "corrections_mm": stitched_result.corrections_mm,
            "joint_scores": stitched_result.joint_scores,
            "canonical_px_per_mm": canonical_px_per_mm,
        }

    return output


def inspect_region(
    image,
    reference,
    region_no: int,
    scan_x_mm: float,
    image_px_per_mm: float,
    canonical_px_per_mm: float = 40.0,
    min_blob_area: Optional[float] = None,
    settings: Optional[DetectionSettings] = None,
) -> dict:
    """Convenience function for inspecting one region (no stitching)."""

    return inspect_regions(
        regions=[{
            "region_no": region_no,
            "scan_x_mm": scan_x_mm,
            "image": image,
            "reference": reference,
            "image_px_per_mm": image_px_per_mm,
        }],
        canonical_px_per_mm=canonical_px_per_mm,
        min_blob_area=min_blob_area,
        stitch=False,
        settings=settings,
    )
