"""
Simulator settings, read from the shared config/machine.yaml so the
simulator, CV and backend use the same camera, belt and servo values.
"""

import os
from pathlib import Path

import yaml

# Project root directory
ROOT_DIR = Path(__file__).resolve().parent.parent

# Shared machine configuration
CONFIG_PATH = ROOT_DIR / "config" / "machine.yaml"

with open(CONFIG_PATH, "r", encoding="utf-8") as file:
    config = yaml.safe_load(file)

_camera = config["camera"]
_processing = config["processing"]
_conveyor = config.get("conveyor", {})
_servo = config.get("servo", {})


# ==========================================
# CAMERA SETTINGS
# ==========================================

CAMERA_HEIGHT_PX = _camera["resolution_px"][1]

MM_PER_PX = _camera["mm_per_px"]

FOV_HEIGHT_MM = CAMERA_HEIGHT_PX * MM_PER_PX

CAMERA_SPEED_MM_S = float(_camera.get("x_speed_mm_s", 30.0))

CAPTURE_DELAY_S = float(_camera.get("settle_s", 0.5))

CAMERA_REPEATABILITY_MM = float(_camera.get("x_repeatability_mm", 0.1))


# ==========================================
# PROCESSING SETTINGS
# ==========================================

MAX_POSITION_ERROR_MM = _processing["max_position_error_mm"]


# ==========================================
# CONVEYOR AND SERVO SETTINGS
# ==========================================

BELT_SPEED_MM_S = float(_conveyor.get("belt_speed_mm_s", 50.0))

IR_TO_STOP_MM = float(_conveyor.get("ir_to_stop_mm", 40.0))

STOP_TO_REJECT_MM = float(_conveyor.get("stop_to_reject_mm", 250.0))

BOARD_SPACING_MM = float(_conveyor.get("board_spacing_mm", 80.0))

MAX_BOARDS_ON_BELT = int(_conveyor.get("max_boards_on_belt", 1))

SERVO_OUT_TIME = float(_servo.get("extend_s", 0.6))

SERVO_RETURN_TIME = float(_servo.get("return_s", 0.6))


# ==========================================
# BACKEND
# ==========================================

# Override with --api or the INSPECTRA_API_URL environment variable.
DEFAULT_API_URL = os.environ.get(
    "INSPECTRA_API_URL",
    "http://127.0.0.1:8000"
)



# ==========================================
# SIMULATOR DIRECTORIES
# Created by the code that writes to them, not on import.
# ==========================================

OUTPUT_DIR = ROOT_DIR / "sim" / "output"
