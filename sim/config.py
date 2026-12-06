
from pathlib import Path
import yaml

# Project root directory
ROOT_DIR = Path(__file__).resolve().parent.parent

# Shared machine configuration
CONFIG_PATH = ROOT_DIR / "config" / "machine.yaml"

# Load YAML configuration
with open(CONFIG_PATH, "r", encoding="utf-8") as file:
    config = yaml.safe_load(file)


# ==========================================
# CAMERA SETTINGS
# ==========================================

CAMERA_WIDTH_PX, CAMERA_HEIGHT_PX = (
    config["camera"]["resolution_px"]
)

MM_PER_PX = config["camera"]["mm_per_px"]

FOV_WIDTH_MM = CAMERA_WIDTH_PX * MM_PER_PX
FOV_HEIGHT_MM = CAMERA_HEIGHT_PX * MM_PER_PX

MIN_OVERLAP = config["camera"]["min_overlap"]

CAMERA_TRAVEL_MM = config["camera"]["x_travel_mm"]


# ==========================================
# PROCESSING SETTINGS
# ==========================================

MAX_POSITION_ERROR_MM = (
    config["processing"]["max_position_error_mm"]
)

MIN_PX_PER_MM = config["processing"]["min_px_per_mm"]

CANONICAL_PX_PER_MM = config["processing"]["px_per_mm"]


# ==========================================
# CONVEYOR SETTINGS
# Temporary until M4 updates machine.yaml
# ==========================================

BELT_SPEED_MM_S = 50.0

IR_TO_STOP_MM = 40.0

STOP_TO_REJECT_MM = 250.0


# ==========================================
# SERVO SETTINGS
# ==========================================

SERVO_OUT_TIME = 0.6

SERVO_RETURN_TIME = 0.6


# ==========================================
# PYGAME SETTINGS
# ==========================================

WINDOW_WIDTH = 1200

WINDOW_HEIGHT = 700

FPS = 60


# ==========================================
# SIMULATOR DIRECTORIES
# ==========================================

SIM_DIR = ROOT_DIR / "sim"

INPUT_DIR = SIM_DIR / "input"

OUTPUT_DIR = SIM_DIR / "output"

INPUT_DIR.mkdir(parents=True, exist_ok=True)

OUTPUT_DIR.mkdir(parents=True, exist_ok=True)


# ==========================================
# CONFIGURATION TEST
# ==========================================

if __name__ == "__main__":

    print("INSPECTRA Simulator Configuration")
    print("--------------------------------")

    print(
        f"Camera resolution: "
        f"{CAMERA_WIDTH_PX} x {CAMERA_HEIGHT_PX} px"
    )

    print(
        f"Camera FOV: "
        f"{FOV_WIDTH_MM:.2f} x {FOV_HEIGHT_MM:.2f} mm"
    )

    print(f"Camera calibration: {MM_PER_PX} mm/px")

    print(f"Minimum overlap: {MIN_OVERLAP * 100}%")

    print(f"Camera travel: {CAMERA_TRAVEL_MM} mm")

    print(f"Position tolerance: {MAX_POSITION_ERROR_MM} mm")

    print(f"Minimum resolution: {MIN_PX_PER_MM} px/mm")

    print(f"Belt speed: {BELT_SPEED_MM_S} mm/s")

    print(f"IR to stop distance: {IR_TO_STOP_MM} mm")

    print(f"Stop to reject distance: {STOP_TO_REJECT_MM} mm")

    print(f"Servo extension time: {SERVO_OUT_TIME} s")

    print(f"Servo return time: {SERVO_RETURN_TIME} s")

    print("--------------------------------")
    print("Configuration loaded successfully!")
