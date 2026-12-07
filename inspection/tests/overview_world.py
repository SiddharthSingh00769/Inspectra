"""A board lying on the fixture, seen by a camera on the X axis (tests)."""

from __future__ import annotations

import random

import cv2
import numpy as np

from inspection.scan_plan import CameraConfig

BACKGROUND = (40, 40, 40)


class FixtureWorld:
    """
    Machine coordinates: X = 0 at the stopper, Y = 0 at the frame top;
    the board is centred in Y (side guides) and its leading edge sits at
    offset_mm. capture(x) returns a full field-of-view frame taken with
    the camera at x (+/- position error) and the reported position.
    """

    def __init__(
        self,
        board: np.ndarray,
        board_px_per_mm: float,
        camera: CameraConfig,
        offset_mm: float = 0.0,
        skew_deg: float = 0.0,
        position_error_mm: float = 0.0,
        report_error_mm: float = 0.0,
        lighting: tuple[float, float] = (1.0, 0.0),
        # Darkest factor of a soft shadow over the frame's lower part (1 = none).
        shadow: float = 1.0,
        noise: float = 2.0,
        seed: int = 0,
    ):
        self.camera = camera
        self.rng = random.Random(seed)
        self.np_rng = np.random.default_rng(seed)
        self.ppm = camera.native_px_per_mm
        self.position_error_mm = position_error_mm
        self.report_error_mm = report_error_mm
        self.lighting = lighting
        self.shadow = shadow
        self.noise = noise
        self.offset_mm = offset_mm

        scale = self.ppm / board_px_per_mm
        board = cv2.resize(board, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
        self.board_width_mm = board.shape[1] / self.ppm
        self.board_height_mm = board.shape[0] / self.ppm

        # World spans X from -20 mm to travel + FOV + 20 mm.
        self.x0_mm = -20.0
        width_mm = camera.x_travel_mm + camera.fov_width_mm + 40
        world_w = int(width_mm * self.ppm)
        world_h = camera.resolution_px[1]
        self.world = np.full((world_h, world_w, 3), BACKGROUND, np.uint8)

        top_mm = (camera.fov_height_mm - self.board_height_mm) / 2
        matrix = cv2.getRotationMatrix2D(
            (board.shape[1] / 2, board.shape[0] / 2), skew_deg, 1.0
        )
        matrix[0, 2] += (offset_mm - self.x0_mm) * self.ppm
        matrix[1, 2] += top_mm * self.ppm
        self.world = cv2.warpAffine(
            board, matrix, (world_w, world_h), dst=self.world,
            borderMode=cv2.BORDER_TRANSPARENT,
        )

    def capture(self, x_mm: float):
        actual = x_mm + self.rng.uniform(-self.position_error_mm, self.position_error_mm)
        left = int(round((actual - self.x0_mm) * self.ppm))
        frame = self.world[:, left:left + self.camera.resolution_px[0]].astype(np.float32)

        gain, offset = self.lighting
        frame = frame * gain + offset
        if self.shadow < 1:
            ramp = np.linspace(1.0, self.shadow, frame.shape[0], dtype=np.float32)[:, None, None]
            frame *= ramp
        frame += self.np_rng.normal(0, self.noise, frame.shape).astype(np.float32)
        frame = np.clip(frame, 0, 255).astype(np.uint8)

        reported = actual + self.rng.uniform(-self.report_error_mm, self.report_error_mm)
        return frame, reported
