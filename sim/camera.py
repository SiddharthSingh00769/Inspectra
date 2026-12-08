"""
Virtual X-axis camera.

The board sits on the belt, shifted along X by the belt's overshoot and
slightly skewed, with belt visible around it. The camera moves to each
planned position of the shared scan plan (inspection/scan_plan.py) and
takes a full field-of-view frame (17.2 x 27.52 mm at 800 x 1280 px),
vertically centred on the board. Positions are reported relative to the
board, the way the backend expects scan_x_mm.

The belt overshoots by 0..max_position_error_mm per board; the camera
aims relative to the board (scan_plan.camera_targets), so that cancels
out and each frame is off only by the X axis's repeatability (+/- per
move). The first and last frames reach past the board's edges by that
much, so no strip of the board goes unseen.
"""

import json
import math
import random
from pathlib import Path

import cv2
import numpy as np

from sim.config import CAMERA_REPEATABILITY_MM
from sim.image_effects import ImageEffects

from inspection.scan_plan import (
    load_camera_config,
    plan_scan,
    actual_overlap,
    camera_targets,
)


# Belt colour around the board (BGR).
BELT_COLOR = (40, 40, 40)

# Largest skew of the board on the belt, in degrees.
MAX_SKEW_DEG = 1.0


class VirtualCamera:

    def __init__(
        self,
        image_path,
        board_width_mm,
        board_height_mm,
        seed=None
    ):

        self.image_path = Path(image_path)

        self.board_width_mm = board_width_mm
        self.board_height_mm = board_height_mm

        self.camera = load_camera_config()

        self.rng = random.Random(seed)

        # Sensor noise and lens blur. Rotation is not applied to
        # frames: the board itself is skewed on the belt instead.
        self.effects = ImageEffects(
            noise_std=3.0,
            blur_kernel=3,
            max_rotation_deg=MAX_SKEW_DEG,
            seed=self.rng.randrange(2 ** 32)
        )

        self.max_skew_deg = MAX_SKEW_DEG

        self.enable_effects = True

        self.enable_position_error = True

        self.max_position_error_mm = (
            self.camera.max_position_error_mm
        )

        self.repeatability_mm = CAMERA_REPEATABILITY_MM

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

        # Frames are sampled at the camera's own resolution.
        self.camera_px_per_mm = 1.0 / self.camera.mm_per_px

        self.fov_height_mm = (
            self.camera.resolution_px[1] * self.camera.mm_per_px
        )

        # Belt margin around the board: room for overshoot, skew and
        # the part of the field of view above and below the board.
        self.margin_mm = (
            self.max_position_error_mm
            + max(0.0, (self.fov_height_mm - self.board_height_mm) / 2)
            + self.board_width_mm / 2 * math.sin(math.radians(MAX_SKEW_DEG))
            + 2.0
        )

        self._board_px = cv2.resize(
            self.image,
            (
                round(self.board_width_mm * self.camera_px_per_mm),
                round(self.board_height_mm * self.camera_px_per_mm)
            ),
            interpolation=cv2.INTER_CUBIC
        )

        self.actual_positions = {}
        self.overshoot_mm = 0.0
        self.skew_deg = 0.0
        self.world = None

        self.prepare_scan()

    # ======================================
    # BOARD ON THE BELT
    # ======================================

    def _build_world(self):
        """The skewed board on the belt, at camera resolution."""

        ppm = self.camera_px_per_mm
        margin_px = self.margin_mm * ppm

        board_h, board_w = self._board_px.shape[:2]

        world_size = (
            math.ceil(board_w + 2 * margin_px),
            math.ceil(board_h + 2 * margin_px)
        )

        center = (board_w / 2, board_h / 2)

        matrix = cv2.getRotationMatrix2D(
            center,
            self.skew_deg,
            1.0
        )

        matrix[0, 2] += margin_px
        matrix[1, 2] += margin_px

        self.world = cv2.warpAffine(
            self._board_px,
            matrix,
            world_size,
            flags=cv2.INTER_LINEAR,
            borderMode=cv2.BORDER_CONSTANT,
            borderValue=BELT_COLOR
        )

    # ======================================
    # GENERATE ACTUAL CAMERA POSITIONS
    # ======================================

    def prepare_scan(self, overshoot_mm=None, skew_deg=None):
        """
        Places the board for a new scan and aims the camera at the plan,
        assuming the overshoot is known exactly (see aim()).

        overshoot_mm: belt overshoot for this board (the conveyor's);
                      random 0..max when position error is enabled.
        skew_deg:     board skew; random within +/- MAX_SKEW_DEG when
                      effects are enabled.
        """

        max_error = self.max_position_error_mm

        if self.enable_position_error:

            if overshoot_mm is None:
                overshoot_mm = self.rng.uniform(0.0, max_error)

            self.overshoot_mm = float(overshoot_mm)

        else:

            self.overshoot_mm = 0.0

        if self.enable_effects:

            if skew_deg is None:
                skew_deg = self.rng.uniform(
                    -self.max_skew_deg,
                    self.max_skew_deg
                )

            self.skew_deg = float(skew_deg)

        else:

            self.skew_deg = 0.0

        self._build_world()
        self.aim()

    def aim(self, board_offset_mm=None, plan=None):
        """
        Works out where each detailed frame lands on the board, without
        moving the board.

        board_offset_mm: where the controller believes the board's
                         leading edge is (machine mm): measured by the
                         overview sweep for an identified board, else
                         the true overshoot (belt steps after the IR
                         trigger).
        plan:            the scan plan to follow, e.g. the identified
                         design's registered plan; default: this board's.
        """

        if plan is not None:
            self.plan = plan

        max_error = self.max_position_error_mm
        offset = self.overshoot_mm if board_offset_mm is None else board_offset_mm
        self.aimed_offset_mm = float(offset)

        self.actual_positions = {}

        # The controller aims relative to the board, so only the axis's
        # repeatability (and any error in the offset) is left, and the
        # end frames reach past it.
        targets = camera_targets(
            self.plan,
            board_offset_mm=offset,
            repeatability_mm=(
                self.repeatability_mm if self.enable_position_error else 0.0
            ),
        )

        for region, target in zip(self.plan.regions, targets):

            # The board sits overshoot_mm further along, so the frame's
            # position on the board is the target minus that.
            x_on_board = target - self.overshoot_mm

            if self.enable_position_error:

                x_on_board += self.rng.uniform(
                    -self.repeatability_mm,
                    self.repeatability_mm
                )

                x_on_board = min(
                    max(x_on_board, region.x_mm - max_error),
                    region.x_mm + max_error
                )

            # The backend keeps 3 decimals.
            self.actual_positions[region.region_no] = round(x_on_board, 3)

        if not self.validate_positions():

            raise ValueError(
                "Invalid camera scan positions."
            )

    # ======================================
    # VALIDATE CAMERA POSITIONS
    # ======================================

    def validate_positions(self):
        """Same checks as the backend's upload validation."""

        previous_x = None

        for region in self.plan.regions:

            actual_x = self.actual_positions[
                region.region_no
            ]

            if not math.isfinite(actual_x):

                return False

            if (
                abs(actual_x - region.x_mm)
                > self.max_position_error_mm + 1e-9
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
    # OVERVIEW FRAME AT ANY X (identification sweep)
    # ======================================

    def capture_at(self, machine_x_mm):
        """
        Moves the camera to machine_x_mm (0 = the stopper, where the
        board's leading edge would be with no overshoot) and takes a
        whole field-of-view frame. Returns (frame, reported machine x):
        the axis lands within +/- repeatability of the target and
        reports where it really is. Knows nothing about which board this
        is; the frame just shows what lies there.

        SIMULATED position feedback: the reported position is the
        simulated landing point, standing in for the machine's encoder,
        which is not implemented here. A target outside the axis's range
        (camera.x_min_mm .. x_max_mm) raises CameraTravelError: the move
        is refused, as a real axis's soft limits would.
        """

        self.camera.check_travel(float(machine_x_mm), "Overview camera target")

        actual_mm = float(machine_x_mm)

        if self.enable_position_error:
            actual_mm += self.rng.uniform(-self.repeatability_mm, self.repeatability_mm)

        ppm = self.camera_px_per_mm
        frame_x_mm = actual_mm - self.overshoot_mm
        frame_y_mm = -(self.fov_height_mm - self.board_height_mm) / 2

        transform = np.array(
            [
                [1.0, 0.0, (frame_x_mm + self.margin_mm) * ppm],
                [0.0, 1.0, (frame_y_mm + self.margin_mm) * ppm]
            ],
            dtype=np.float64
        )

        captured = cv2.warpAffine(
            self.world,
            transform,
            tuple(self.camera.resolution_px),
            flags=cv2.INTER_LINEAR | cv2.WARP_INVERSE_MAP,
            borderMode=cv2.BORDER_CONSTANT,
            borderValue=BELT_COLOR
        )

        if self.enable_effects:
            captured, _ = self.effects.apply(captured, rotate=False)

        return captured, round(actual_mm, 3)

    # ======================================
    # CAPTURE SINGLE REGION
    # ======================================

    def capture_region(self, region_no, board_only=False):
        """
        One frame at the region's actual position. board_only=True
        keeps just the board's height (no belt above and below), which
        is what a golden reference must cover: the backend reads a
        reference's top row as the board's top edge.
        """

        region = self.plan.region(
            region_no
        )

        actual_x_mm = (
            self.get_actual_position(region_no)
        )

        position_error_mm = abs(
            actual_x_mm - region.x_mm
        )

        ppm = self.camera_px_per_mm

        # Full field of view: the region's width (the whole FOV except
        # on boards narrower than one frame) by the FOV height.
        output_width = round(region.width_mm * ppm)
        output_height = self.camera.resolution_px[1]

        # Top-left of the frame on the board, in mm.
        frame_x_mm = actual_x_mm
        frame_y_mm = -(self.fov_height_mm - self.board_height_mm) / 2

        # Frame pixel (u, v) shows world pixel (u + tx, v + ty).
        transform = np.array(
            [
                [1.0, 0.0, (frame_x_mm + self.margin_mm) * ppm],
                [0.0, 1.0, (frame_y_mm + self.margin_mm) * ppm]
            ],
            dtype=np.float64
        )

        captured = cv2.warpAffine(
            self.world,
            transform,
            (output_width, output_height),
            flags=(
                cv2.INTER_LINEAR
                | cv2.WARP_INVERSE_MAP
            ),
            borderMode=cv2.BORDER_CONSTANT,
            borderValue=BELT_COLOR
        )

        effects_metadata = {
            "noise_std": 0.0,
            "blur_kernel": 1
        }

        if self.enable_effects:

            captured, applied = self.effects.apply(
                captured,
                rotate=False
            )

            effects_metadata = {
                "noise_std": applied["noise_std"],
                "blur_kernel": applied["blur_kernel"]
            }

        if board_only:

            top = round(-frame_y_mm * ppm)
            captured = captured[
                top:top + round(self.board_height_mm * ppm)
            ].copy()

        height, width = captured.shape[:2]

        if (
            width < region.min_width_px
            or height < region.min_height_px
        ):

            raise ValueError(
                f"Region {region_no} is too small."
            )

        overlap_with_previous = None

        if region_no > 1:

            overlap_with_previous = actual_overlap(
                self.get_actual_position(region_no - 1),
                actual_x_mm,
                region.width_mm
            )

        metadata = {
            "region_no": region.region_no,
            "planned_x_mm": region.x_mm,
            "scan_x_mm": actual_x_mm,
            "width_mm": region.width_mm,
            "position_error_mm": round(position_error_mm, 6),
            "overshoot_mm": round(self.overshoot_mm, 4),
            "overlap_with_previous": overlap_with_previous,
            "image_width_px": width,
            "image_height_px": height,
            "effects_enabled": self.enable_effects,
            "position_error_enabled": self.enable_position_error,
            # Skew of the board on the belt (the frame is not rotated).
            "rotation_deg": round(self.skew_deg, 4),
            **effects_metadata
        }

        return captured, metadata

    # ======================================
    # CAPTURE ALL REGIONS
    # ======================================

    def capture_all(self, capture_dir, overshoot_mm=None, place=True):
        """
        Scans the whole board into capture_dir (one folder per scan, so
        boards never share or overwrite each other's frames).
        place=False keeps the board where it is and the camera aimed as
        it is (after an identification sweep and aim()).
        """

        if place:
            self.prepare_scan(overshoot_mm=overshoot_mm)

        capture_dir = Path(capture_dir)

        capture_dir.mkdir(
            parents=True,
            exist_ok=True
        )

        results = []

        print(
            f"\nStarting camera scan "
            f"(overshoot {self.overshoot_mm:.2f} mm, "
            f"skew {self.skew_deg:+.2f} deg)..."
        )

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

            if not cv2.imwrite(
                str(output_path),
                captured
            ):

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

        with open(
            capture_dir / "capture_metadata.json",
            "w",
            encoding="utf-8"
        ) as file:

            json.dump(
                {
                    "board_width_mm": self.board_width_mm,
                    "board_height_mm": self.board_height_mm,
                    "total_regions": self.plan.total_regions,
                    "overshoot_mm": self.overshoot_mm,
                    "skew_deg": self.skew_deg,
                    "regions": results
                },
                file,
                indent=4
            )

        print("Camera scan completed")

        return results
