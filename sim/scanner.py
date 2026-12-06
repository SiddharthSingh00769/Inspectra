
import cv2
import json

from sim.config import OUTPUT_DIR
from sim.camera import VirtualCamera


# Temporary simulation timing parameters
CAMERA_SPEED_MM_S = 30.0
CAPTURE_DELAY_S = 0.5


class ScanController:

    def __init__(self, camera):

        self.camera = camera

        self.capture_dir = OUTPUT_DIR / "captures"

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

    @property
    def progress(self):

        return (
            self.captured_regions
            / self.total_regions
        )

    # ======================================
    # START AUTOMATIC SCANNING
    # ======================================

    def start(self):

        if self.state != "IDLE":

            return

        # Generate fresh actual camera positions
        # for every new scan
        self.camera.prepare_scan()

        if not self.camera.validate_positions():

            raise ValueError(
                "Invalid camera scan positions."
            )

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


# ==========================================
# INDEPENDENT SCANNER TEST
# ==========================================

if __name__ == "__main__":

    from sim.config import ROOT_DIR

    camera = VirtualCamera(
        image_path=(
            ROOT_DIR
            / "data"
            / "golden_board.png"
        ),
        board_width_mm=53.0,
        board_height_mm=27.0
    )

    scanner = ScanController(camera)

    print("INSPECTRA Scan Controller Test")
    print("------------------------------")

    scanner.start()

    elapsed_time = 0.0

    dt = 0.01

    while (
        scanner.state != "SCAN_COMPLETE"
        and elapsed_time < 30.0
    ):

        scanner.update(dt)

        elapsed_time += dt

    # Verify scanning completed
    assert scanner.state == "SCAN_COMPLETE"

    assert (
        scanner.captured_regions
        == scanner.total_regions
    )

    assert scanner.latest_image is not None

    assert scanner.progress == 1.0

    assert camera.validate_positions()

    # Verify all captured regions
    for metadata in scanner.results:

        assert (
            metadata["position_error_mm"]
            <= camera.max_position_error_mm
        )

        assert abs(
            metadata["scan_x_mm"]
            - camera.get_actual_position(
                metadata["region_no"]
            )
        ) < 0.000001

        if (
            metadata["overlap_with_previous"]
            is not None
        ):

            assert (
                metadata["overlap_with_previous"]
                >= camera.camera.min_overlap - 1e-6
            )

    print(
        f"\nSimulated scan time: "
        f"{elapsed_time:.2f} seconds"
    )

    print(
        f"Final camera position: "
        f"{scanner.camera_x_mm:.2f} mm"
    )

    print(
        f"Final state: "
        f"{scanner.state}"
    )

    print("------------------------------")

    print("Position synchronization passed!")

    print("Scanner test passed!")
