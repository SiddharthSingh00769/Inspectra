
import cv2
import json
import random
import math

from pathlib import Path

from sim.config import ROOT_DIR, OUTPUT_DIR
from sim.image_effects import ImageEffects

from inspection.scan_plan import (
    load_camera_config,
    plan_scan,
    actual_overlap,
)


class VirtualCamera:

    def __init__(
        self,
        image_path,
        board_width_mm,
        board_height_mm
    ):

        self.image_path = Path(image_path)

        self.board_width_mm = board_width_mm
        self.board_height_mm = board_height_mm

        self.camera = load_camera_config()

        # Camera imperfections
        self.effects = ImageEffects(
            noise_std=3.0,
            blur_kernel=3,
            max_rotation_deg=2.0
        )

        self.enable_effects = True

        # Camera positioning errors
        self.enable_position_error = True

        self.max_position_error_mm = (
            self.camera.max_position_error_mm
        )

        self.rng = random.Random()

        # Load PCB image
        self.image = cv2.imread(
            str(self.image_path)
        )

        if self.image is None:

            raise FileNotFoundError(
                f"Cannot load image: {self.image_path}"
            )

        self.image_height, self.image_width = (
            self.image.shape[:2]
        )

        self.px_per_mm_x = (
            self.image_width / self.board_width_mm
        )

        self.px_per_mm_y = (
            self.image_height / self.board_height_mm
        )

        if min(
            self.px_per_mm_x,
            self.px_per_mm_y
        ) < self.camera.min_px_per_mm:

            raise ValueError(
                "Source PCB image resolution is too low."
            )

        # Shared scan planner
        self.plan = plan_scan(
            self.board_width_mm,
            self.board_height_mm,
            self.camera
        )

        self.actual_positions = {}

        self.prepare_scan()

    # ======================================
    # GENERATE ACTUAL CAMERA POSITIONS
    # ======================================

    def prepare_scan(self):

        self.actual_positions = {}

        for region in self.plan.regions:

            planned_x = region.x_mm

            actual_x = planned_x

            is_first = (
                region.region_no == 1
            )

            is_last = (
                region.region_no
                == self.plan.total_regions
            )

            # Keep boundary regions fixed
            if (
                self.enable_position_error
                and not is_first
                and not is_last
            ):

                error = self.rng.uniform(
                    0.0,
                    self.max_position_error_mm
                )

                actual_x = planned_x + error

                # Keep entire window on the PCB
                maximum_x = (
                    self.board_width_mm
                    - region.width_mm
                )

                actual_x = min(
                    actual_x,
                    maximum_x
                )

                # Preserve backend's 3-decimal
                # coordinate precision
                actual_x = round(actual_x, 3)

                actual_x = min(
                    actual_x,
                    maximum_x
                )

            self.actual_positions[
                region.region_no
            ] = actual_x

        # Verify all neighbouring overlaps.
        # Fall back to ideal positions if a
        # generated scan violates constraints.
        if not self.validate_positions():

            self.actual_positions = {
                region.region_no: region.x_mm
                for region in self.plan.regions
            }

            print(
                "Position error fallback: "
                "using planned positions."
            )

        if not self.validate_positions():

            raise ValueError(
                "Invalid camera scan positions."
            )

    # ======================================
    # VALIDATE CAMERA POSITIONS
    # ======================================

    def validate_positions(self):

        previous_x = None

        for region in self.plan.regions:

            actual_x = self.actual_positions[
                region.region_no
            ]

            error = abs(
                actual_x - region.x_mm
            )

            if not math.isfinite(actual_x):

                return False

            if (
                error
                > self.max_position_error_mm
            ):

                return False

            if actual_x < -1e-9:

                return False

            if (
                actual_x + region.width_mm
                > self.board_width_mm + 1e-9
            ):

                return False

            if previous_x is not None:

                if actual_x <= previous_x:

                    return False

                overlap = actual_overlap(
                    previous_x,
                    actual_x,
                    region.width_mm
                )

                if (
                    overlap
                    < self.camera.min_overlap - 1e-6
                ):

                    return False

            previous_x = actual_x

        return True

    def get_actual_position(self, region_no):

        return self.actual_positions[
            region_no
        ]

    # ======================================
    # CAPTURE SINGLE REGION
    # ======================================

    def capture_region(self, region_no):

        region = self.plan.region(
            region_no
        )

        actual_x_mm = (
            self.get_actual_position(region_no)
        )

        position_error_mm = abs(
            actual_x_mm - region.x_mm
        )

        # Virtual camera output resolution
        output_width = round(
            region.width_mm
            / self.camera.mm_per_px
        )

        output_height = round(
            self.board_height_mm
            / self.camera.mm_per_px
        )

        # Extract the actual physical window.
        # Subpixel sampling preserves the
        # intended window size and position.
        scale_x = (
            region.width_mm
            * self.px_per_mm_x
            / output_width
        )

        scale_y = (
            self.board_height_mm
            * self.px_per_mm_y
            / output_height
        )

        import numpy as np

        transform = np.array(
            [
                [
                    scale_x,
                    0.0,
                    actual_x_mm * self.px_per_mm_x
                    + scale_x / 2 - 0.5
                ],
                [
                    0.0,
                    scale_y,
                    scale_y / 2 - 0.5
                ]
            ],
            dtype=np.float64
        )

        captured = cv2.warpAffine(
            self.image,
            transform,
            (output_width, output_height),
            flags=(
                cv2.INTER_LINEAR
                | cv2.WARP_INVERSE_MAP
            ),
            borderMode=cv2.BORDER_REPLICATE
        )

        # Default ideal image metadata
        effects_metadata = {
            "rotation_deg": 0.0,
            "noise_std": 0.0,
            "blur_kernel": 1
        }

        # Apply camera imperfections
        if self.enable_effects:

            captured, effects_metadata = (
                self.effects.apply(captured)
            )

        height, width = captured.shape[:2]

        # Minimum resolution validation
        if (
            width < region.min_width_px
            or height < region.min_height_px
        ):

            raise ValueError(
                f"Region {region_no} is too small."
            )

        # Calculate overlap with previous region
        overlap_with_previous = None

        if region_no > 1:

            previous_x = (
                self.get_actual_position(
                    region_no - 1
                )
            )

            overlap_with_previous = (
                actual_overlap(
                    previous_x,
                    actual_x_mm,
                    region.width_mm
                )
            )

        metadata = {
            "region_no": region.region_no,

            "planned_x_mm": region.x_mm,

            "scan_x_mm": actual_x_mm,

            "width_mm": region.width_mm,

            "position_error_mm": round(
                position_error_mm,
                6
            ),

            "overlap_with_previous":
                overlap_with_previous,

            "image_width_px": width,

            "image_height_px": height,

            "effects_enabled":
                self.enable_effects,

            "position_error_enabled":
                self.enable_position_error,

            **effects_metadata
        }

        return captured, metadata

    # ======================================
    # CAPTURE ALL REGIONS
    # ======================================

    def capture_all(self):

        self.prepare_scan()

        capture_dir = (
            OUTPUT_DIR / "captures"
        )

        capture_dir.mkdir(
            parents=True,
            exist_ok=True
        )

        results = []

        print("\nStarting camera scan...")

        for region in self.plan.regions:

            captured, metadata = (
                self.capture_region(
                    region.region_no
                )
            )

            filename = (
                f"region_{region.region_no:02d}.png"
            )

            output_path = (
                capture_dir / filename
            )

            saved = cv2.imwrite(
                str(output_path),
                captured
            )

            if not saved:

                raise IOError(
                    f"Cannot save {output_path}"
                )

            metadata["filename"] = filename

            results.append(metadata)

            print(
                f"Region {region.region_no}: "
                f"Planned = "
                f"{metadata['planned_x_mm']:.2f} mm | "
                f"Actual = "
                f"{metadata['scan_x_mm']:.2f} mm | "
                f"Error = "
                f"{metadata['position_error_mm']:.2f} mm"
            )

            if (
                metadata["overlap_with_previous"]
                is not None
            ):

                print(
                    f"  Actual overlap: "
                    f"{metadata['overlap_with_previous'] * 100:.2f}%"
                )

        metadata_path = (
            capture_dir
            / "capture_metadata.json"
        )

        with open(
            metadata_path,
            "w",
            encoding="utf-8"
        ) as file:

            json.dump(
                {
                    "board_width_mm":
                        self.board_width_mm,

                    "board_height_mm":
                        self.board_height_mm,

                    "total_regions":
                        self.plan.total_regions,

                    "regions":
                        results
                },
                file,
                indent=4
            )

        print("\nCamera scan completed!")

        print(
            f"Images saved to: {capture_dir}"
        )

        return results


# ==========================================
# INDEPENDENT CAMERA TEST
# ==========================================

if __name__ == "__main__":

    camera = VirtualCamera(
        image_path=(
            ROOT_DIR
            / "data"
            / "golden_board.png"
        ),
        board_width_mm=53.0,
        board_height_mm=27.0
    )

    print("INSPECTRA Camera Position Test")
    print("------------------------------")

    print(
        f"Source image: "
        f"{camera.image_width} x "
        f"{camera.image_height} px"
    )

    print(
        f"Total regions: "
        f"{camera.plan.total_regions}"
    )

    print(
        f"Maximum position error: "
        f"{camera.max_position_error_mm} mm"
    )

    print(
        f"Minimum overlap: "
        f"{camera.camera.min_overlap * 100:.0f}%"
    )

    print(
        f"Position errors enabled: "
        f"{camera.enable_position_error}"
    )

    results = camera.capture_all()

    assert (
        len(results)
        == camera.plan.total_regions
    )

    assert camera.validate_positions()

    for metadata in results:

        assert (
            0.0
            <= metadata["position_error_mm"]
            <= camera.max_position_error_mm
        )

        assert abs(
            metadata["rotation_deg"]
        ) <= camera.effects.max_rotation_deg

        if (
            metadata["overlap_with_previous"]
            is not None
        ):

            assert (
                metadata["overlap_with_previous"]
                >= camera.camera.min_overlap - 1e-6
            )

    # Test 100 additional random scan plans
    for _ in range(100):

        camera.prepare_scan()

        assert camera.validate_positions()

    print("------------------------------")
    print("100 random position plans passed!")
    print("Camera position test passed!")
