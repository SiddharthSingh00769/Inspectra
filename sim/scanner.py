
import cv2
import json
from pathlib import Path

from sim.config import CAMERA_SPEED_MM_S, CAPTURE_DELAY_S


class ScanController:

    def __init__(self, camera, capture_dir):

        self.camera = camera

        # One folder per scan, so boards never overwrite each other.
        self.capture_dir = Path(capture_dir)

        self.capture_dir.mkdir(
            parents=True,
            exist_ok=True
        )

        self.reset()

    # ======================================
    # RESET SCANNER
    # ======================================

    def reset(self):

        self.state = "IDLE"

        self.camera_x_mm = 0.0

        self.region_index = 0

        self.capture_timer = 0.0

        self.latest_image = None

        self.results = []

    # ======================================
    # SCAN PROPERTIES
    # ======================================

    @property
    def total_regions(self):

        return self.camera.plan.total_regions

    @property
    def captured_regions(self):

        return len(self.results)

    # ======================================
    # START AUTOMATIC SCANNING
    # ======================================

    def start(self, overshoot_mm=None):

        if self.state != "IDLE":

            return

        # Place the board for this scan: the conveyor's overshoot
        # shifts every camera position relative to the board.
        self.camera.prepare_scan(overshoot_mm=overshoot_mm)

        self.state = "MOVING_CAMERA"

        print("\nAUTOMATIC SCAN STARTED")

        print(
            f"Total regions: "
            f"{self.total_regions}"
        )

        print(
            f"Position errors enabled: "
            f"{self.camera.enable_position_error}"
        )

        print(
            f"Image effects enabled: "
            f"{self.camera.enable_effects}"
        )

    # ======================================
    # UPDATE CAMERA MOVEMENT
    # ======================================

    def update(self, dt):

        if self.state in (
            "IDLE",
            "SCAN_COMPLETE"
        ):

            return

        region = self.camera.plan.regions[
            self.region_index
        ]

        # Move towards ACTUAL position,
        # not the ideal planned position
        target_x = (
            self.camera.get_actual_position(
                region.region_no
            )
        )

        # Move camera towards target
        if self.state == "MOVING_CAMERA":

            difference = (
                target_x - self.camera_x_mm
            )

            movement = (
                CAMERA_SPEED_MM_S * dt
            )

            if abs(difference) <= movement:

                self.camera_x_mm = target_x

                self.capture_timer = 0.0

                self.state = "CAPTURING"

            elif difference > 0:

                self.camera_x_mm += movement

            else:

                self.camera_x_mm -= movement

        # Wait briefly before capturing
        elif self.state == "CAPTURING":

            self.capture_timer += dt

            if (
                self.capture_timer
                >= CAPTURE_DELAY_S
            ):

                self.capture_current_region()

    # ======================================
    # CAPTURE CURRENT REGION
    # ======================================

    def capture_current_region(self):

        region = self.camera.plan.regions[
            self.region_index
        ]

        image, metadata = (
            self.camera.capture_region(
                region.region_no
            )
        )

        # Verify animated camera position
        # matches actual image acquisition
        coordinate_difference = abs(
            self.camera_x_mm
            - metadata["scan_x_mm"]
        )

        if coordinate_difference > 0.000001:

            raise ValueError(
                "Camera position and capture "
                "coordinates do not match."
            )

        filename = (
            f"region_{region.region_no:02d}.png"
        )

        output_path = (
            self.capture_dir / filename
        )

        saved = cv2.imwrite(
            str(output_path),
            image
        )

        if not saved:

            raise IOError(
                f"Cannot save {output_path}"
            )

        metadata["filename"] = filename

        self.results.append(metadata)

        # Latest image for Pygame preview
        self.latest_image = image

        print(
            f"\nCaptured region "
            f"{region.region_no}/"
            f"{self.total_regions}"
        )

        print(
            f"  Planned X: "
            f"{metadata['planned_x_mm']:.2f} mm"
        )

        print(
            f"  Actual X: "
            f"{metadata['scan_x_mm']:.2f} mm"
        )

        print(
            f"  Position error: "
            f"{metadata['position_error_mm']:.2f} mm"
        )

        print(
            f"  Rotation: "
            f"{metadata['rotation_deg']:.2f} degrees"
        )

        if (
            metadata["overlap_with_previous"]
            is not None
        ):

            print(
                f"  Actual overlap: "
                f"{metadata['overlap_with_previous'] * 100:.2f}%"
            )

        self.region_index += 1

        # Check whether scanning is finished
        if (
            self.region_index
            >= self.total_regions
        ):

            self.finish()

        else:

            self.state = "MOVING_CAMERA"

    # ======================================
    # FINISH SCAN
    # ======================================

    def finish(self):

        metadata_path = (
            self.capture_dir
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
                        self.camera.board_width_mm,

                    "board_height_mm":
                        self.camera.board_height_mm,

                    "total_regions":
                        self.total_regions,

                    "overshoot_mm":
                        self.camera.overshoot_mm,

                    "skew_deg":
                        self.camera.skew_deg,

                    "regions":
                        self.results
                },
                file,
                indent=4
            )

        self.state = "SCAN_COMPLETE"

        print("\nAUTOMATIC SCAN COMPLETED")

        print(
            f"Captured regions: "
            f"{self.captured_regions}"
            f"/{self.total_regions}"
        )

        print(
            f"Metadata saved to: "
            f"{metadata_path}"
        )
