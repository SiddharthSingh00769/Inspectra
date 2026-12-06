
"""
Adaptive golden-reference builder for Inspectra (M3).

Features:
- Accepts different source image resolutions.
- Validates physical image scale and aspect ratio.
- Rejects images below minimum native resolution.
- Normalizes the complete PCB to canonical px/mm.
- Dynamically generates reference regions using the scan planner.
- Saves detailed metadata for every reference region.
- Optionally registers the board and uploads references to the backend.

Usage:
python -m inspection.reference_builder data/golden_board.png PCB-001 \
    --width-mm 53 --height-mm 27

Optional:
    --name "Test PCB"
    --api http://127.0.0.1:8000
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Optional

import cv2

from inspection.preprocess import (
    normalize,
    ImageValidationError,
)
from inspection.scan_plan import (
    DEFAULT_CONFIG_PATH,
    CameraConfig,
    ScanPlan,
    load_camera_config,
    plan_scan,
)


OUTPUT_ROOT = Path(__file__).resolve().parent / "references"

# Must match the tolerance used by preprocess.normalize().
MAX_SCALE_MISMATCH = 0.02

METADATA_VERSION = "1.0"


def build_reference(
    image_path: Path,
    board_id: str,
    width_mm: float,
    height_mm: float,
    camera: Optional[CameraConfig] = None,
    output_root: Path = OUTPUT_ROOT,
) -> dict:
    """
    Build canonical golden-reference regions for a PCB.

    The source image must:
    - Show the complete PCB.
    - Be cropped to its physical board edges.
    - Have known physical width and height.
    - Meet the minimum native resolution requirement.
    """

    camera = camera or load_camera_config()
    image_path = Path(image_path)

    # --------------------------------------------------------
    # 1. Validate input
    # --------------------------------------------------------

    if not board_id or board_id.strip() != board_id:
        raise ValueError("board_id must be a non-empty identifier")

    if "/" in board_id or "\\" in board_id:
        raise ValueError("board_id must not contain path separators")

    if width_mm <= 0 or height_mm <= 0:
        raise ValueError("PCB dimensions must be greater than zero")

    image = cv2.imread(str(image_path), cv2.IMREAD_COLOR)

    if image is None:
        raise FileNotFoundError(
            f"Could not read golden PCB image: {image_path}"
        )

    image_height, image_width = image.shape[:2]

    # --------------------------------------------------------
    # 2. Calculate source image resolution
    # --------------------------------------------------------

    px_per_mm_x = image_width / width_mm
    px_per_mm_y = image_height / height_mm

    scale_mismatch = (
        abs(px_per_mm_x - px_per_mm_y)
        / max(px_per_mm_x, px_per_mm_y)
    )

    print("\n========== GOLDEN REFERENCE BUILDER ==========\n")

    print("Board ID:", board_id)
    print("Source image:", image_path)
    print("Source dimensions:", image_width, "x", image_height, "px")
    print("Physical dimensions:", width_mm, "x", height_mm, "mm")

    print(f"Horizontal resolution: {px_per_mm_x:.3f} px/mm")
    print(f"Vertical resolution: {px_per_mm_y:.3f} px/mm")

    print(f"Scale mismatch: {scale_mismatch:.2%}")

    # --------------------------------------------------------
    # 3. Validate scale and resolution
    # --------------------------------------------------------

    if scale_mismatch > MAX_SCALE_MISMATCH:
        raise ImageValidationError(
            f"Image aspect ratio mismatch: {scale_mismatch:.2%}. "
            f"Maximum permitted mismatch is "
            f"{MAX_SCALE_MISMATCH:.0%}. Check physical dimensions, "
            f"cropping and perspective."
        )

    minimum_source_resolution = min(
        px_per_mm_x,
        px_per_mm_y
    )

    if minimum_source_resolution < camera.min_px_per_mm:
        raise ImageValidationError(
            f"Source image resolution is insufficient: "
            f"{minimum_source_resolution:.2f} px/mm. "
            f"Minimum required: {camera.min_px_per_mm:.2f} px/mm."
        )

    # --------------------------------------------------------
    # 4. Calculate dynamic scan plan
    # --------------------------------------------------------

    plan: ScanPlan = plan_scan(
        width_mm,
        height_mm,
        camera
    )

    print("\nDynamic scan plan:")
    print("Total regions:", plan.total_regions)
    print("Camera step:", plan.step_mm, "mm")
    print("Overlap:", f"{plan.overlap:.2%}")

    # --------------------------------------------------------
    # 5. Normalize complete board
    # --------------------------------------------------------

    canonical_scale = camera.canonical_px_per_mm

    canonical = normalize(
        image=image,
        width_mm=width_mm,
        height_mm=height_mm,
        target_px_per_mm=canonical_scale,
        min_px_per_mm=camera.min_px_per_mm,
    )

    canonical_height, canonical_width = canonical.shape[:2]

    print("\nCanonical board:")
    print("Dimensions:", canonical_width, "x", canonical_height)
    print("Resolution:", canonical_scale, "px/mm")

    # --------------------------------------------------------
    # 6. Create output directory
    # --------------------------------------------------------

    output_dir = Path(output_root) / board_id
    output_dir.mkdir(parents=True, exist_ok=True)

    regions = []
    generated_files = []

    # --------------------------------------------------------
    # 7. Generate dynamic reference regions
    # --------------------------------------------------------

    for region in plan.regions:

        x1 = round(region.x_mm * canonical_scale)

        crop_width = region.canonical_width_px

        # Keep the complete crop inside the canonical board.
        x1 = min(
            x1,
            canonical_width - crop_width
        )

        x2 = x1 + crop_width

        if x1 < 0 or x2 > canonical_width:
            raise RuntimeError(
                f"Invalid crop boundaries for region {region.region_no}"
            )

        crop = canonical[:, x1:x2].copy()

        if crop.size == 0:
            raise RuntimeError(
                f"Empty reference crop for region {region.region_no}"
            )

        filename = f"region_{region.region_no}.png"
        output_path = output_dir / filename

        success = cv2.imwrite(
            str(output_path),
            crop
        )

        if not success:
            raise RuntimeError(
                f"Failed to save reference image: {output_path}"
            )

        generated_files.append(output_path)

        crop_height, actual_crop_width = crop.shape[:2]

        region_metadata = {
            "region_no": region.region_no,

            # Physical coordinates
            "x_mm": region.x_mm,
            "y_mm": 0.0,
            "width_mm": region.width_mm,
            "height_mm": height_mm,

            # Canonical pixel coordinates
            "x_px": x1,
            "y_px": 0,
            "width_px": actual_crop_width,
            "height_px": crop_height,

            # Image resolution
            "px_per_mm": canonical_scale,

            # Overlap information
            "overlap_with_previous": region.overlap_with_previous,

            "filename": filename,
        }

        regions.append(region_metadata)

        print(
            f"Created region {region.region_no}: "
            f"{actual_crop_width} x {crop_height} px, "
            f"X = {region.x_mm} mm"
        )

    # --------------------------------------------------------
    # 8. Build complete metadata
    # --------------------------------------------------------

    metadata = {
        "metadata_version": METADATA_VERSION,

        "board_id": board_id,

        "output_dir": str(output_dir.resolve()),

        "physical_dimensions": {
            "width_mm": width_mm,
            "height_mm": height_mm,
        },

        "source_image": {
            "filename": image_path.name,
            "path": str(image_path.resolve()),

            "width_px": image_width,
            "height_px": image_height,

            "px_per_mm_x": round(px_per_mm_x, 6),
            "px_per_mm_y": round(px_per_mm_y, 6),

            "scale_mismatch": round(scale_mismatch, 6),
        },

        "processing": {
            "canonical_px_per_mm": canonical_scale,
            "minimum_px_per_mm": camera.min_px_per_mm,

            "canonical_width_px": canonical_width,
            "canonical_height_px": canonical_height,
        },

        "camera": camera.to_dict(),

        "scan_plan": plan.to_dict(),

        "total_regions": len(regions),

        "regions": regions,
    }

    # --------------------------------------------------------
    # 9. Save metadata
    # --------------------------------------------------------

    metadata_path = output_dir / "metadata.json"
    temporary_path = output_dir / "metadata.tmp"

    with open(
        temporary_path,
        "w",
        encoding="utf-8"
    ) as file:

        json.dump(
            metadata,
            file,
            indent=2
        )

    temporary_path.replace(metadata_path)

    # Remove stale region images from older scan plans.
    valid_filenames = {
        region["filename"] for region in regions
    }

    for old_file in output_dir.glob("region_*.png"):

        if old_file.name not in valid_filenames:
            old_file.unlink()

    # --------------------------------------------------------
    # 10. Completion
    # --------------------------------------------------------

    print("\n========== REFERENCE BUILD COMPLETED ==========\n")

    print("Board ID:", board_id)
    print("Regions generated:", len(regions))
    print("Metadata:", metadata_path)
    print("Output directory:", output_dir)

    return metadata


def upload_to_backend(
    metadata: dict,
    board_name: str,
    api_url: str
) -> None:
    """Register the PCB and upload all golden-reference regions."""

    import httpx

    board_id = metadata["board_id"]
    output_dir = Path(metadata["output_dir"])

    with httpx.Client(
        base_url=api_url.rstrip("/"),
        timeout=30
    ) as client:

        response = client.post(
            "/boards",
            json={
                "board_id": board_id,
                "board_name": board_name,
                "width_mm": metadata["physical_dimensions"]["width_mm"],
                "height_mm": metadata["physical_dimensions"]["height_mm"],
            }
        )

        if response.status_code == 409:

            print(
                f"{board_id} already registered; "
                "uploading references."
            )

        else:

            response.raise_for_status()

            if (
                response.json()["total_regions"]
                != len(metadata["regions"])
            ):
                raise RuntimeError(
                    "Backend scan plan differs from local scan plan. "
                    "Check that both use the same machine.yaml."
                )

        for region in metadata["regions"]:

            image_path = output_dir / region["filename"]

            with open(image_path, "rb") as image_file:

                response = client.post(
                    f"/boards/{board_id}/references",

                    data={
                        "region_no": str(region["region_no"]),
                        "scan_x_mm": str(region["x_mm"]),
                    },

                    files={
                        "file": (
                            region["filename"],
                            image_file,
                            "image/png"
                        )
                    }
                )

            response.raise_for_status()

            print(
                f"Uploaded reference region {region['region_no']}"
            )

    print("All reference regions uploaded successfully.")


def main(output_root: Path = OUTPUT_ROOT) -> None:

    parser = argparse.ArgumentParser(
        description="Build adaptive golden PCB references."
    )

    parser.add_argument(
        "image",
        type=Path,
        help="Golden PCB image cropped to the board edges"
    )

    parser.add_argument("board_id")

    parser.add_argument(
        "--width-mm",
        type=float,
        required=True
    )

    parser.add_argument(
        "--height-mm",
        type=float,
        required=True
    )

    parser.add_argument(
        "--name",
        help="PCB name for backend registration"
    )

    parser.add_argument(
        "--api",
        help="Backend URL for registration and upload"
    )

    parser.add_argument(
        "--config",
        type=Path,
        default=DEFAULT_CONFIG_PATH
    )

    args = parser.parse_args()

    camera = load_camera_config(args.config)

    metadata = build_reference(
        image_path=args.image,
        board_id=args.board_id,
        width_mm=args.width_mm,
        height_mm=args.height_mm,
        camera=camera,
        output_root=output_root,
    )

    if args.api:

        upload_to_backend(
            metadata=metadata,
            board_name=args.name or args.board_id,
            api_url=args.api,
        )


if __name__ == "__main__":
    main()
