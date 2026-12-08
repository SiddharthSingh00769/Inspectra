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

def _required(section, key):
    """A value from machine.yaml. No fallbacks here: a default that
    drifts from the configuration (as ir_to_stop_mm 40 and
    stop_to_reject_mm 250 once did) silently changes the machine."""

    values = config.get(section) or {}

    if key not in values:
        raise KeyError(f"{CONFIG_PATH}: {section}.{key} is required by the simulator")

    return values[key]


# ==========================================
# CAMERA SETTINGS
# ==========================================

CAMERA_HEIGHT_PX = _required("camera", "resolution_px")[1]

MM_PER_PX = float(_required("camera", "mm_per_px"))

FOV_HEIGHT_MM = CAMERA_HEIGHT_PX * MM_PER_PX

CAMERA_SPEED_MM_S = float(_required("camera", "x_speed_mm_s"))

CAPTURE_DELAY_S = float(_required("camera", "settle_s"))

# The simulated axis's +/- error per move. It stands in for the error
# of a real axis; the reported position the simulator gives is
# simulated, not an encoder reading.
CAMERA_REPEATABILITY_MM = float(_required("camera", "x_repeatability_mm"))


# ==========================================
# PROCESSING SETTINGS
# ==========================================

MAX_POSITION_ERROR_MM = float(_required("processing", "max_position_error_mm"))


# ==========================================
# CONVEYOR AND SERVO SETTINGS
# ==========================================

BELT_SPEED_MM_S = float(_required("conveyor", "belt_speed_mm_s"))

# Belt position of the IR sensor (mm from the feed point).
IR_SENSOR_MM = float(_required("conveyor", "ir_sensor_mm"))

IR_TO_STOP_MM = float(_required("conveyor", "ir_to_stop_mm"))

STOP_TO_REJECT_MM = float(_required("conveyor", "stop_to_reject_mm"))

BOARD_SPACING_MM = float(_required("conveyor", "board_spacing_mm"))

MAX_BOARDS_ON_BELT = int(_required("conveyor", "max_boards_on_belt"))

SERVO_OUT_TIME = float(_required("servo", "extend_s"))

SERVO_RETURN_TIME = float(_required("servo", "return_s"))

# Overview sweeps per board (2 = one automatic retry), as the shared
# OverviewSettings read it.
from inspection.overview_scanner import OverviewSettings  # noqa: E402

OVERVIEW_MAX_ATTEMPTS = OverviewSettings.from_config(config).max_attempts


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
