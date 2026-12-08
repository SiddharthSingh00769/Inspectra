
"""
Camera movement at the scan station, animated in simulated time.

Two stages for a board whose design is not given (identification):
  OVERVIEW_MOVING / OVERVIEW_CAPTURING  sweep from the stopper, frame by
                                        frame, until the board's far
                                        edge is seen (the shared
                                        OverviewScanner decides);
  OVERVIEW_COMPLETE -> IDENTIFYING      frames go to the backend; the
                                        caller waits for its answer;
  MOVING_CAMERA / CAPTURING             the detailed region scan of the
                                        identified design (start_regions);
  SCAN_COMPLETE.
start() runs only the detailed scan (design given), as before.
"""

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

        # "overview" while sweeping / identifying, then "inspection".
        self.stage = "inspection"

        self.sweep = None

        # Machine-mm target of the next overview frame.
        self.sweep_target = None

        # Overview sweeps made for this board (1, then 2 on a retry).
        self.overview_attempt = 0

        # Overview frames taken so far, in board mm (for drawing).
        self.overview_frames = []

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
    # OVERVIEW SWEEP (unknown board)
    # ======================================

    def start_overview(self, sweep, overshoot_mm=None):
        """
        Places the board and starts the identification sweep. sweep is
        an inspection.overview_scanner.OverviewScanner; it is given only
        the frames, never the board's design or size.
        """

        if self.state != "IDLE":
            return

        self.camera.prepare_scan(overshoot_mm=overshoot_mm)

        self.stage = "overview"
        self.sweep = sweep
        self.overview_attempt = 1
        sweep.attempt = 1
        self.overview_frames = []
        self.sweep_target = sweep.begin()
        self.state = "OVERVIEW_MOVING"

        print("\nOVERVIEW SWEEP STARTED (design unknown)")

    def retry_overview(self):
        """
        Sweeps the same board again after a failed sweep: the camera
        drives back to the start and the frames of the failed sweep are
        discarded. The caller limits the attempts (overview.max_attempts).
        """

        self.overview_attempt += 1
        self.sweep.attempt = self.overview_attempt
        self.overview_frames = []
        self.sweep_target = self.sweep.begin()
        self.state = "OVERVIEW_MOVING"

        print(f"OVERVIEW SWEEP RETRY (attempt {self.overview_attempt})")

    @property
    def overview_scan(self):
        """The finished sweep (OverviewScan), or None while sweeping."""

        return self.sweep.result if self.sweep is not None else None

    def start_regions(self):
        """
        Starts the detailed region scan after identification. The
        camera has been aimed (VirtualCamera.aim) at the identified
        design's plan; the board has not moved.
        """

        self.stage = "inspection"
        self.region_index = 0
        self.results = []
        self.state = "MOVING_CAMERA"

        print(f"\nREGION SCAN STARTED ({self.total_regions} regions)")

    def _move_towards(self, target_x, dt):
        """Moves the camera; True once it is there."""

        difference = target_x - self.camera_x_mm
        movement = CAMERA_SPEED_MM_S * dt

        if abs(difference) <= movement:
            self.camera_x_mm = target_x
            return True

        self.camera_x_mm += movement if difference > 0 else -movement
        return False

    def _update_overview(self, dt):

        # Overview targets are machine mm; the camera is drawn in board
        # mm, and the board lies overshoot_mm past the stopper.
        target_x = self.sweep_target - self.camera.overshoot_mm

        if self.state == "OVERVIEW_MOVING":

            if self._move_towards(target_x, dt):
                self.capture_timer = 0.0
                self.state = "OVERVIEW_CAPTURING"

        elif self.state == "OVERVIEW_CAPTURING":

            self.capture_timer += dt

            if self.capture_timer < CAPTURE_DELAY_S:
                return

            image, machine_x = self.camera.capture_at(self.sweep_target)

            # Where the axis really stopped (encoder).
            self.camera_x_mm = machine_x - self.camera.overshoot_mm
            self.latest_image = image

            self.overview_frames.append({
                "frame_no": len(self.overview_frames) + 1,
                "x_mm": round(self.camera_x_mm, 3),
                "width_mm": self.camera.camera.fov_width_mm,
            })

            print(
                f"Overview frame {len(self.overview_frames)} at "
                f"{machine_x:.2f} mm (machine)"
            )

            self.sweep_target = self.sweep.record(image, machine_x)

            if self.sweep_target is None:

                scan = self.sweep.result
                print(f"OVERVIEW SWEEP {scan.status.upper()}: {scan.reason}")
                self.state = "OVERVIEW_COMPLETE"

            else:

                self.state = "OVERVIEW_MOVING"

    # ======================================
    # UPDATE CAMERA MOVEMENT
    # ======================================

    def update(self, dt):

        if self.state in ("OVERVIEW_MOVING", "OVERVIEW_CAPTURING"):

            self._update_overview(dt)

            return

        if self.state in (
            "IDLE",
            "SCAN_COMPLETE",
            "OVERVIEW_COMPLETE",
            "IDENTIFYING",
            "NOT_IDENTIFIED"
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

            if self._move_towards(target_x, dt):

                self.capture_timer = 0.0

                self.state = "CAPTURING"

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
