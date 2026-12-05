"""
Golden-reference builder (M3).

Takes one image of a defect-free board (any resolution, cropped to the
board's edges), works out the board's scan plan from its size and the
camera calibration, and cuts one reference crop per planned region at
the canonical resolution.

    python -m inspection.reference_builder data/golden_board.jpg PCB-001 \
        --width-mm 53 --height-mm 27 [--name "Test PCB"] [--api http://127.0.0.1:8000]

Output: inspection/references/<board_id>/region_<n>.png + metadata.json.
With --api the board is registered and the crops are uploaded to the
backend (POST /boards, POST /boards/{id}/references).
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Optional

import cv2

from inspection.preprocess import normalize
from inspection.scan_plan import (
    DEFAULT_CONFIG_PATH,
    CameraConfig,
    ScanPlan,
    load_camera_config,
    plan_scan,
)

OUTPUT_ROOT = Path(__file__).resolve().parent / "references"

# Warn when horizontal and vertical resolution differ by more than this:
# the image is probably not cropped to the board or is skewed.
MAX_SCALE_MISMATCH = 0.03


def build_reference(
    image_path: Path,
    board_id: str,
    width_mm: float,
    height_mm: float,
    camera: Optional[CameraConfig] = None,
    output_root: Path = OUTPUT_ROOT,
) -> dict:

    camera = camera or load_camera_config()

    image = cv2.imread(str(image_path))

    if image is None:
        raise FileNotFoundError(f"Could not read image: {image_path}")

    image_height, image_width = image.shape[:2]

    # Resolution of the source image in each direction.
    px_per_mm_x = image_width / width_mm
    px_per_mm_y = image_height / height_mm

    mismatch = abs(px_per_mm_x - px_per_mm_y) / max(px_per_mm_x, px_per_mm_y)

    if mismatch > MAX_SCALE_MISMATCH:
        print(
            f"Warning: image is {px_per_mm_x:.1f} px/mm across but "
            f"{px_per_mm_y:.1f} px/mm down ({mismatch:.0%} apart). Is it "
            f"cropped to the board edges and taken straight on?"
        )

    if min(px_per_mm_x, px_per_mm_y) < camera.min_px_per_mm:
        raise ValueError(
            f"Image resolution {min(px_per_mm_x, px_per_mm_y):.1f} px/mm is "
            f"below the minimum {camera.min_px_per_mm:g} px/mm"
        )

    plan: ScanPlan = plan_scan(width_mm, height_mm, camera)

    # Whole board at the canonical resolution; every crop comes from it.
    canonical = normalize(image, width_mm, height_mm, camera.canonical_px_per_mm)
    scale = camera.canonical_px_per_mm

    output_dir = Path(output_root) / board_id
    output_dir.mkdir(parents=True, exist_ok=True)

    for old_file in output_dir.glob("region_*.png"):
        old_file.unlink()

    regions = []

    for region in plan.regions:

        x1 = round(region.x_mm * scale)
        x2 = min(canonical.shape[1], x1 + region.canonical_width_px)
        x1 = x2 - region.canonical_width_px  # keep every crop full width

        crop = canonical[:, x1:x2]

        filename = f"region_{region.region_no}.png"
        cv2.imwrite(str(output_dir / filename), crop)

        regions.append({
            "region_no": region.region_no,
            "x_mm": region.x_mm,
            "width_mm": region.width_mm,
            "x_px": x1,
            "width_px": crop.shape[1],
            "height_px": crop.shape[0],
            "filename": filename,
        })

        print(f"Created {output_dir / filename} ({crop.shape[1]}x{crop.shape[0]} px)")

    metadata = {
        "board_id": board_id,
        "output_dir": str(output_dir),
        "width_mm": width_mm,
        "height_mm": height_mm,
        "source_image": str(image_path),
        "source_size_px": [image_width, image_height],
        "px_per_mm": camera.canonical_px_per_mm,
        "scan_plan": plan.to_dict(),
        "regions": regions,
    }

    with open(output_dir / "metadata.json", "w", encoding="utf-8") as file:
        json.dump(metadata, file, indent=2)

    print(
        f"Golden reference for {board_id}: {plan.total_regions} region(s), "
        f"{plan.overlap:.0%} overlap"
    )

    return metadata


def upload_to_backend(metadata: dict, board_name: str, api_url: str) -> None:
    """Registers the board and uploads every reference crop."""

    import httpx

    board_id = metadata["board_id"]
    output_dir = Path(metadata["output_dir"])

    with httpx.Client(base_url=api_url.rstrip("/"), timeout=30) as client:

        response = client.post("/boards", json={
            "board_id": board_id,
            "board_name": board_name,
            "width_mm": metadata["width_mm"],
            "height_mm": metadata["height_mm"],
        })

        if response.status_code == 409:
            print(f"{board_id} is already registered; uploading references")
        else:
            response.raise_for_status()

            if response.json()["total_regions"] != len(metadata["regions"]):
                raise RuntimeError(
                    "Backend scan plan differs from the local one; check that "
                    "both use the same config/machine.yaml"
                )

        for region in metadata["regions"]:

            with open(output_dir / region["filename"], "rb") as image_file:
                response = client.post(
                    f"/boards/{board_id}/references",
                    data={
                        "region_no": str(region["region_no"]),
                        "scan_x_mm": str(region["x_mm"]),
                    },
                    files={"file": (region["filename"], image_file, "image/png")},
                )

            response.raise_for_status()
            print(f"Uploaded region {region['region_no']}")


def main(output_root: Path = OUTPUT_ROOT) -> None:

    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("image", type=Path, help="Golden board image, cropped to the board")
    parser.add_argument("board_id")
    parser.add_argument("--width-mm", type=float, required=True)
    parser.add_argument("--height-mm", type=float, required=True)
    parser.add_argument("--name", help="Board name (for --api)")
    parser.add_argument("--api", help="Backend URL to register and upload to")
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG_PATH)
    args = parser.parse_args()

    metadata = build_reference(
        args.image,
        args.board_id,
        args.width_mm,
        args.height_mm,
        camera=load_camera_config(args.config),
        output_root=output_root,
    )

    if args.api:
        upload_to_backend(metadata, args.name or args.board_id, args.api)


if __name__ == "__main__":
    main()
