from fastapi import (
    BackgroundTasks,
    FastAPI,
    File,
    Form,
    HTTPException,
    Query,
    UploadFile
)
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field
from typing import Literal, Optional
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from uuid import uuid4
import base64
import logging
import math
import os
import random
import struct
import sys
import threading
import time as time_module

import cv2
import numpy as np
import yaml


logger = logging.getLogger("inspectra")


# ============================================================
# 1. MACHINE CONFIGURATION (config/machine.yaml)
# ============================================================

PROJECT_ROOT = Path(__file__).resolve().parent.parent

# The shared scan planner and CV pipeline live in inspection/ at the
# project root, so it must be importable before they are imported.
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from inspection.board_boundary import BoundaryEstimate  # noqa: E402
from inspection.board_identifier import (  # noqa: E402
    DesignProfile,
    IdentificationSettings,
    aspect_tolerance,
    identify,
    profile_from_references,
    score_candidate,
)
from inspection.golden_reference import (  # noqa: E402
    GoldenAnalysis,
    GoldenImageError,
    analyse_golden,
    board_at,
    machine_measured,
    reference_px_per_mm,
    region_references,
)
from inspection.defect_detection import DetectionSettings  # noqa: E402
from inspection.overview_scanner import (  # noqa: E402
    OverviewSettings,
    build_overview,
    plan_overview,
)
from inspection.inspection import inspect_regions  # noqa: E402
from inspection.preprocess import resize_to_px_per_mm  # noqa: E402
from inspection.scan_plan import (  # noqa: E402
    CameraConfig,
    ScanPlan,
    ScanPlanError,
    actual_overlap,
    bbox_iou,
    image_px_per_mm,
    merge_overlapping_defects,
    plan_scan,
    region_bbox_to_board_mm
)

CONFIG_PATH = Path(
    os.environ.get(
        "INSPECTRA_CONFIG",
        PROJECT_ROOT / "config" / "machine.yaml"
    )
)


def load_config(path: Path) -> dict:

    if not path.exists():
        logger.warning("Config file %s not found, using defaults", path)
        return {}

    with open(path, "r", encoding="utf-8") as config_file:
        return yaml.safe_load(config_file) or {}


CONFIG = load_config(CONFIG_PATH)

# Camera calibration. The number of regions is NOT global: each board
# gets its own scan plan from its size (see inspection/scan_plan.py).
CAMERA = CameraConfig.from_config(CONFIG)

MAX_FILE_SIZE = int(
    CONFIG.get("upload", {}).get("max_file_size_mb", 15)
) * 1024 * 1024

ALLOWED_EXTENSIONS = {
    extension.lower()
    for extension in CONFIG.get("upload", {}).get(
        "allowed_extensions",
        [".jpg", ".jpeg", ".png", ".webp"]
    )
}

FAIL_CONFIDENCE = float(
    CONFIG.get("decision", {}).get("fail_confidence", 0.5)
)

# AI detections below this are ignored as noise (0 = keep all).
MIN_CONFIDENCE = float(
    CONFIG.get("decision", {}).get("min_confidence", 0.0)
)

# Per-class fail_confidence overrides, e.g. {"short": 0.4}.
CLASS_FAIL_CONFIDENCE = {
    str(name): float(value)
    for name, value in (
        CONFIG.get("decision", {}).get("class_fail_confidence") or {}
    ).items()
}

if not 0 <= MIN_CONFIDENCE <= FAIL_CONFIDENCE <= 1:
    raise RuntimeError(
        "machine.yaml: need 0 <= decision.min_confidence <= "
        "decision.fail_confidence <= 1"
    )

# OpenCV detection settings (the cv section of machine.yaml).
CV_SETTINGS = DetectionSettings.from_config(CONFIG)

# Identification of unknown boards (overview and identification
# sections). The overview plan is fixed by the calibration, not by any
# board, so it is worked out once.
OVERVIEW_SETTINGS = OverviewSettings.from_config(CONFIG)
OVERVIEW_PLAN = plan_overview(CAMERA, OVERVIEW_SETTINGS)
ID_SETTINGS = IdentificationSettings.from_config(CONFIG)

# Repeatability of one X move, used in the measured size's uncertainty.
X_REPEATABILITY_MM = float(
    CONFIG.get("camera", {}).get("x_repeatability_mm", 0.1)
)

MOCK_SEED = CONFIG.get("mock", {}).get("seed")

MOCK_DECISION = CONFIG.get("mock", {}).get("decision")

# Canonical defect class names. All modules must use these.
DEFECT_CLASSES = (
    "open",
    "short",
    "mousebite",
    "spur",
    "spurious_copper",
    "pin_hole"
)

DefectClass = Literal[
    "open",
    "short",
    "mousebite",
    "spur",
    "spurious_copper",
    "pin_hole"
]


# ============================================================
# 2. APPLICATION SETUP
# ============================================================

app = FastAPI(
    title="Inspectra API",
    description="Backend API for the Inspectra PCB Inspection System",
    version="1.0.0"
)

# Allow the Next.js frontend to communicate with FastAPI.
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:3000",
        "http://127.0.0.1:3000"
    ],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"]
)


# ============================================================
# 3. LOCAL STORAGE CONFIGURATION
# ============================================================

# Storage keys (e.g. "inspections/INS-1/region_1.jpg") are paths
# relative to STORAGE_ROOT, mirroring the future S3 key layout.
STORAGE_ROOT = Path(
    os.environ.get(
        "INSPECTRA_STORAGE_DIR",
        PROJECT_ROOT / "storage"
    )
)

(STORAGE_ROOT / "inspections").mkdir(parents=True, exist_ok=True)
(STORAGE_ROOT / "references").mkdir(parents=True, exist_ok=True)
(STORAGE_ROOT / "identifications").mkdir(parents=True, exist_ok=True)

FILES_URL_PREFIX = "/files"

# Serve stored images so the dashboard can display them.
app.mount(
    FILES_URL_PREFIX,
    StaticFiles(directory=STORAGE_ROOT),
    name="files"
)


# ============================================================
# 4. TEMPORARY IN-MEMORY DATABASE
# ============================================================

# These dictionaries temporarily replace DynamoDB.
# Data will be lost when the server restarts.

boards = {}

inspections = {}

# Overview sweeps of unknown boards and what they were identified as.
identifications = {}

# Guards inspection status transitions (upload / run / sort),
# since sync endpoints and background tasks run in a thread pool.
STATE_LOCK = threading.Lock()


# ============================================================
# 5. COMMON HELPER FUNCTIONS
# ============================================================

def current_time() -> str:
    """UTC timestamp in the contract format: 2026-12-04T10:00:00Z."""

    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def generate_inspection_id() -> str:
    return f"INS-{uuid4().hex[:8].upper()}"


def generate_board_id() -> str:
    """Next free PCB-NNNN. Call with STATE_LOCK held."""

    number = len(boards) + 1

    while f"PCB-{number:04d}" in boards:
        number += 1

    return f"PCB-{number:04d}"


def file_url(storage_key: str) -> str:
    return f"{FILES_URL_PREFIX}/{storage_key}"


def load_stored_image(storage_key: str) -> np.ndarray:
    """
    Loads an image from local storage and returns an OpenCV image.
    """

    image_path = STORAGE_ROOT / storage_key

    if not image_path.exists():
        raise FileNotFoundError(
            f"Image not found in storage: {storage_key}"
        )

    image_bytes = np.frombuffer(
        image_path.read_bytes(),
        dtype=np.uint8
    )

    image = cv2.imdecode(
        image_bytes,
        cv2.IMREAD_COLOR
    )

    if image is None:
        raise ValueError(
            f"Could not decode image: {storage_key}"
        )

    return image


def load_reference_image(board: dict, region_no: int) -> np.ndarray:
    """A board's golden reference for one region, at canonical px/mm."""

    reference = board["references"].get(region_no)

    if reference is None:
        raise ValueError(
            f"Golden reference not found for region {region_no}"
        )

    image = load_stored_image(reference["s3_key"])

    normalized_reference = resize_to_px_per_mm(
        image=image,
        source_px_per_mm=reference["px_per_mm"],
        target_px_per_mm=CAMERA.canonical_px_per_mm,
        min_px_per_mm=CAMERA.min_px_per_mm,
    )

    return normalized_reference


def get_inspection_or_404(inspection_id: str) -> dict:

    inspection = inspections.get(inspection_id)

    if inspection is None:
        raise HTTPException(
            status_code=404,
            detail="Inspection not found"
        )

    return inspection


def get_board_or_404(board_id: str) -> dict:

    board = boards.get(board_id)

    if board is None:
        raise HTTPException(
            status_code=404,
            detail="Registered PCB not found"
        )

    return board


def parse_query_datetime(value: str, end_of_day: bool) -> datetime:
    """
    Accepts a date ("2026-12-04") or an ISO date-time
    ("2026-12-04T10:00:00Z"). A bare date used as an upper
    bound covers the whole day.
    """

    try:

        if len(value) == 10:

            day = date.fromisoformat(value)

            moment = datetime.combine(day, time.min, tzinfo=timezone.utc)

            if end_of_day:
                moment += timedelta(days=1) - timedelta(microseconds=1)

            return moment

        moment = datetime.fromisoformat(value)

    except ValueError:

        raise HTTPException(
            status_code=400,
            detail=f"Invalid date/time: {value}"
        )

    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)

    return moment


def detect_image_extensions(contents: bytes) -> set:
    """Returns the extensions matching the file's actual content."""

    if contents.startswith(b"\xff\xd8\xff"):
        return {".jpg", ".jpeg"}

    if contents.startswith(b"\x89PNG\r\n\x1a\n"):
        return {".png"}

    if contents[:4] == b"RIFF" and contents[8:12] == b"WEBP":
        return {".webp"}

    return set()


def image_dimensions(contents: bytes) -> Optional[tuple]:
    """
    Reads (width, height) in pixels from a PNG, JPEG or WEBP header
    without decoding the image. Returns None if it cannot be read.
    """

    try:

        # PNG: width and height follow the IHDR chunk header.
        if contents.startswith(b"\x89PNG\r\n\x1a\n") and contents[12:16] == b"IHDR":
            return struct.unpack(">II", contents[16:24])

        # JPEG: walk the markers until a start-of-frame segment.
        if contents.startswith(b"\xff\xd8"):

            index = 2

            while index + 9 < len(contents):

                if contents[index] != 0xFF:
                    index += 1
                    continue

                marker = contents[index + 1]

                if marker == 0xFF:
                    index += 1
                    continue

                if marker in (0x01, 0xD8) or 0xD0 <= marker <= 0xD7:
                    index += 2
                    continue

                (length,) = struct.unpack(">H", contents[index + 2:index + 4])

                if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
                    height, width = struct.unpack(
                        ">HH", contents[index + 5:index + 9]
                    )
                    return width, height

                index += 2 + length

            return None

        # WEBP: lossy (VP8), lossless (VP8L) or extended (VP8X).
        if contents[:4] == b"RIFF" and contents[8:12] == b"WEBP":

            chunk = contents[12:16]

            if chunk == b"VP8 ":
                width, height = struct.unpack("<HH", contents[26:30])
                return width & 0x3FFF, height & 0x3FFF

            if chunk == b"VP8L":
                bits = int.from_bytes(contents[21:25], "little")
                return (bits & 0x3FFF) + 1, ((bits >> 14) & 0x3FFF) + 1

            if chunk == b"VP8X":
                width = int.from_bytes(contents[24:27], "little") + 1
                height = int.from_bytes(contents[27:30], "little") + 1
                return width, height

    except struct.error:
        return None

    return None


def board_plan(board: dict) -> Optional[ScanPlan]:
    """The scan plan stored with a registered board; None while its size
    is still to be measured by the machine (see size_from_machine)."""

    return board["plan"]


def size_known(board: dict) -> bool:
    return board["plan"] is not None


def check_neighbour_overlap(
    plan: ScanPlan,
    region_no: int,
    scan_x_mm: float,
    uploaded: dict
) -> None:
    """
    Neighbouring frames must overlap by at least camera.min_overlap at
    their ACTUAL positions, or the region images cannot be stitched.
    uploaded maps region_no -> stored region record (with scan_x_mm).
    """

    width = plan.region(region_no).width_mm

    pairs = []

    if region_no - 1 in uploaded:
        pairs.append((region_no - 1, uploaded[region_no - 1]["scan_x_mm"], scan_x_mm))

    if region_no + 1 in uploaded:
        pairs.append((region_no + 1, scan_x_mm, uploaded[region_no + 1]["scan_x_mm"]))

    for neighbour, left_x, right_x in pairs:

        overlap = actual_overlap(left_x, right_x, width)

        if overlap < CAMERA.min_overlap - 1e-6:

            raise HTTPException(
                status_code=422,
                detail=(
                    f"Region {region_no} at {scan_x_mm:g} mm overlaps region "
                    f"{neighbour} by only {overlap:.0%} (minimum "
                    f"{CAMERA.min_overlap:.0%}, needed for stitching). "
                    f"Retake the image closer to {plan.region(region_no).x_mm:g} mm."
                )
            )


def validate_region_upload(
    plan: ScanPlan,
    region_no: int,
    scan_x_mm: Optional[float],
    contents: bytes,
    uploaded: Optional[dict] = None
) -> dict:
    """
    Checks a region image against the board's scan plan and returns
    its geometry: planned and actual camera position, image size and
    resolution. Raises a 4xx error when it does not fit the plan, or
    when it would not overlap an already uploaded neighbour enough.
    """

    try:
        region = plan.region(region_no)
    except ScanPlanError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    if scan_x_mm is None:
        scan_x_mm = region.x_mm

    if not math.isfinite(scan_x_mm):
        raise HTTPException(status_code=400, detail="scan_x_mm must be a number")

    position_error = abs(scan_x_mm - region.x_mm)

    if position_error > CAMERA.max_position_error_mm:

        raise HTTPException(
            status_code=400,
            detail=(
                f"Region {region_no} was taken at {scan_x_mm:g} mm but is "
                f"planned at {region.x_mm:g} mm (more than "
                f"{CAMERA.max_position_error_mm:g} mm apart)"
            )
        )

    check_neighbour_overlap(plan, region_no, scan_x_mm, uploaded or {})

    dimensions = image_dimensions(contents)

    if dimensions is None:

        raise HTTPException(
            status_code=400,
            detail="Could not read the image size"
        )

    width_px, height_px = dimensions

    if width_px < region.min_width_px or height_px < region.min_height_px:

        raise HTTPException(
            status_code=422,
            detail=(
                f"Image is {width_px}x{height_px} px; region {region_no} "
                f"needs at least {region.min_width_px}x{region.min_height_px} px "
                f"({CAMERA.min_px_per_mm:g} px/mm over "
                f"{region.width_mm:g} x {plan.board_height_mm:g} mm)"
            )
        )

    return {
        "region_no": region_no,
        "planned_x_mm": region.x_mm,
        "scan_x_mm": round(scan_x_mm, 3),
        "width_px": width_px,
        "height_px": height_px,
        "px_per_mm": round(image_px_per_mm(width_px, region), 3)
    }


async def read_and_validate_image(file: UploadFile) -> tuple:
    """Returns (contents, extension) or raises a 4xx error."""

    extension = Path(file.filename or "").suffix.lower()

    if extension not in ALLOWED_EXTENSIONS:

        raise HTTPException(
            status_code=400,
            detail="Only JPG, JPEG, PNG and WEBP images are supported"
        )

    # Read at most one byte past the limit so large files are
    # rejected without loading them fully into memory.
    contents = await file.read(MAX_FILE_SIZE + 1)

    if not contents:

        raise HTTPException(
            status_code=400,
            detail="Uploaded file is empty"
        )

    if len(contents) > MAX_FILE_SIZE:

        raise HTTPException(
            status_code=413,
            detail=f"Image size exceeds {MAX_FILE_SIZE // (1024 * 1024)} MB"
        )

    if extension not in detect_image_extensions(contents):

        raise HTTPException(
            status_code=400,
            detail="File content is not a valid image of the given type"
        )

    return contents, extension


def save_region_file(
    folder: Path,
    region_no: int,
    extension: str,
    contents: bytes
) -> str:
    """Saves region_<n><ext> in folder and returns its file name."""

    folder.mkdir(parents=True, exist_ok=True)

    image_name = f"region_{region_no}{extension}"

    # Remove an earlier upload of this region with another extension.
    for old_file in folder.glob(f"region_{region_no}.*"):
        if old_file.name != image_name:
            old_file.unlink(missing_ok=True)

    with open(folder / image_name, "wb") as image_file:
        image_file.write(contents)

    return image_name



# ============================================================
# 6. PYDANTIC MODELS
# ============================================================

class BoardCreate(BaseModel):

    # Assigned by the backend (PCB-0001, PCB-0002, ...) when left out;
    # users never type it. Machines and tests may still give one.
    board_id: Optional[str] = Field(
        default=None, min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_-]+$"
    )
    board_name: str = Field(min_length=1)

    width_mm: float = Field(gt=0)
    height_mm: float = Field(gt=0)

    # Storage keys of the golden-reference images. Either empty
    # (upload later via POST /boards/{id}/references) or one per
    # region of the board's scan plan.
    reference_regions: list[str] = Field(
        default_factory=list
    )


class InspectionCreate(BaseModel):

    # Either the board's design, or the identification that found it
    # (POST /identifications): then the board is the identified one,
    # and board_id, if also given, must agree.
    board_id: Optional[str] = Field(default=None, min_length=1)
    identification_id: Optional[str] = Field(default=None, min_length=1)


class IdentificationResolve(BaseModel):

    # The registered design the operator says the board is.
    board_id: str = Field(min_length=1)


class SortingRequest(BaseModel):

    tray: Literal["PASS", "FAIL"]


class Defect(BaseModel):

    model_config = ConfigDict(populate_by_name=True)

    defect_class: DefectClass = Field(alias="class")

    # [x1, y1, x2, y2] in pixels of the region image.
    bbox: list[float] = Field(min_length=4, max_length=4)

    confidence: float = Field(ge=0, le=1)
    source: Literal["AI", "CV"]
    region_no: int = Field(ge=1)


class CVCandidate(BaseModel):
    """
    Raw visual-difference candidate produced by OpenCV.
    This is not yet a confirmed or classified PCB defect.
    """

    model_config = ConfigDict(populate_by_name=True)

    candidate_class: Literal["visual_difference"] = Field(
        default="visual_difference", alias="class"
    )

    # [x1, y1, x2, y2] in pixels of the region aligned to its reference,
    # at processing.px_per_mm (NOT pixels of the uploaded image).
    bbox_px: list[float] = Field(min_length=4, max_length=4)

    # [x1, y1, x2, y2] on the board in mm.
    bbox_mm: list[float] = Field(min_length=4, max_length=4)

    area_px: float = Field(ge=0)
    mean_difference: float = Field(ge=0, le=255)

    # mean_difference / 255: difference strength, not an AI confidence.
    confidence: float = Field(ge=0, le=1)

    region_no: int = Field(ge=1)
    source: Literal["CV"] = "CV"


def scan_plan_or_422(width_mm: float, height_mm: float) -> ScanPlan:

    try:
        return plan_scan(width_mm, height_mm, CAMERA)
    except ScanPlanError as exc:
        raise HTTPException(status_code=422, detail=str(exc))


# ============================================================
# 7. HOME, HEALTH AND CAMERA ENDPOINTS
# ============================================================

@app.get("/")
def home():

    return {
        "message": "Inspectra Backend Running",
        "status": "success",
        "version": "1.0.0"
    }


@app.get("/health")
def health():

    return {
        "status": "healthy",
        "service": "Inspectra API"
    }


@app.get("/camera")
def get_camera():
    """Camera calibration from config/machine.yaml."""

    return CAMERA.to_dict()


@app.get("/scan-plan")
def preview_scan_plan(
    width_mm: float = Query(gt=0),
    height_mm: float = Query(gt=0)
):
    """Scan plan a board of this size would get, without registering it."""

    return scan_plan_or_422(width_mm, height_mm).to_dict()


# ============================================================
# 8. REGISTER A NEW PCB
# POST /boards
# ============================================================

@app.post("/boards", status_code=201)
def create_board(board: BoardCreate):

    plan = scan_plan_or_422(board.width_mm, board.height_mm)

    if (
        board.reference_regions
        and len(board.reference_regions) != plan.total_regions
    ):

        raise HTTPException(
            status_code=400,
            detail=(
                f"reference_regions must contain {plan.total_regions} "
                f"entries (one per region of the scan plan)"
            )
        )

    record = add_board(
        board.board_id, board.board_name, board.width_mm, board.height_mm,
        plan, reference_regions=board.reference_regions,
    )

    return {
        "message": "Board registered successfully",
        "board_id": record["board_id"],
        "status": "registered",
        "total_regions": plan.total_regions,
        "scan_plan": plan.to_dict()
    }


def add_board(board_id: Optional[str], board_name: str, width_mm: Optional[float],
              height_mm: Optional[float], plan: Optional[ScanPlan], **extra) -> dict:
    """
    Stores a new board (its id assigned when None) and returns it. Size
    and plan are None for a design registered from a golden image of
    unknown scale, until the machine measures a board of it.
    """

    with STATE_LOCK:

        if board_id is None:
            board_id = generate_board_id()

        elif board_id in boards:

            raise HTTPException(
                status_code=409,
                detail="Board already registered"
            )

        record = {
            "board_id": board_id,
            "board_name": board_name,
            "width_mm": width_mm,
            "height_mm": height_mm,
            "plan": plan,
            "reference_regions": [],
            "references": {},
            # How the golden references arrived: region_images (one
            # upload per camera position) or golden_image (cut from
            # one whole-board image, POST /boards/golden).
            "registered_from": "region_images",
            "golden": None,
            "status": "registered",
            "created_at": current_time(),
            **extra,
        }

        boards[board_id] = record

    return record


# ============================================================
# 9. GET REGISTERED PCBS
# GET /boards, GET /boards/{id}, GET /boards/{id}/scan-plan
# ============================================================

def board_response(board: dict) -> dict:

    plan = board_plan(board)
    golden = board.get("golden")

    return {
        "board_id": board["board_id"],
        "board_name": board["board_name"],
        # None until the machine measures the first board of a design
        # registered from a golden image without a known size.
        "width_mm": board["width_mm"],
        "height_mm": board["height_mm"],
        "size_status": "known" if plan else "awaiting_machine",
        # user_dimensions | user_width | user_height | file_dpi | machine
        "size_source": (
            golden["analysis"]["scale_source"] if golden and plan else
            "user_dimensions" if plan else None
        ),
        "total_regions": plan.total_regions if plan else None,
        "reference_regions": board["reference_regions"],
        # All golden references in place: the design can be inspected.
        "references_complete": references_complete(board),
        # The design is compared with unknown boards.
        "identifiable": identifiable(board),
        "registered_from": board.get("registered_from", "region_images"),
        "golden": golden_response(golden),
        "status": board["status"],
        "created_at": board["created_at"],
        "scan_plan": plan.to_dict() if plan else None
    }


@app.get("/boards")
def get_boards():

    return {
        "boards": [board_response(board) for board in list(boards.values())],
        "total": len(boards)
    }


@app.get("/boards/{board_id}")
def get_board(board_id: str):

    return board_response(get_board_or_404(board_id))


@app.get("/boards/{board_id}/scan-plan")
def get_board_scan_plan(board_id: str):

    board = get_board_or_404(board_id)

    if not size_known(board):
        raise HTTPException(status_code=409, detail=not_sized_detail(board))

    return board_plan(board).to_dict()


# ============================================================
# 10. UPLOAD GOLDEN-REFERENCE REGION IMAGE
# POST /boards/{board_id}/references
# ============================================================

@app.post("/boards/{board_id}/references", status_code=201)
async def upload_reference(

    board_id: str,

    region_no: int = Form(...),

    # Camera position the image was taken at; defaults to the plan.
    scan_x_mm: Optional[float] = Form(default=None),

    file: UploadFile = File(...)

):

    board = get_board_or_404(board_id)

    if not size_known(board):
        raise HTTPException(status_code=409, detail=not_sized_detail(board))

    contents, extension = await read_and_validate_image(file)

    reference = store_reference(board, region_no, scan_x_mm, contents, extension)

    with STATE_LOCK:
        # A region replaced by hand: identification now follows the
        # region images, not the whole-board golden image.
        board["profile_source"] = "references"

    return {
        **reference,
        "image_url": file_url(reference["s3_key"]),
        "status": "uploaded"
    }


def store_reference(board: dict, region_no: int, scan_x_mm: Optional[float],
                    contents: bytes, extension: str) -> dict:
    """Validates and stores one region's golden reference."""

    board_id = board["board_id"]

    geometry = validate_region_upload(
        board_plan(board), region_no, scan_x_mm, contents,
        uploaded=dict(board["references"])
    )

    image_name = save_region_file(
        STORAGE_ROOT / "references" / board_id,
        region_no,
        extension,
        contents
    )

    reference = {
        "board_id": board_id,
        **geometry,
        "s3_key": f"references/{board_id}/{image_name}"
    }

    with STATE_LOCK:

        board["references"][region_no] = reference

        # Identification compares with these: rebuild its profile.
        board.pop("_profile", None)

        board["reference_regions"] = [
            board["references"][number]["s3_key"]
            for number in sorted(board["references"])
        ]

    return reference


# ============================================================
# 10a. REGISTER FROM ONE WHOLE-BOARD GOLDEN IMAGE
# POST /boards/golden/analyze, POST /boards/golden
# (inspection/golden_reference.py)
# ============================================================

# A design with fewer distinctive features than this may not be told
# apart from others by identification.
MIN_IDENTIFICATION_FEATURES = 40

# One machine measurement at a time sizes a design: two boards of a new
# design identified at once must not both cut its references.
SIZING_LOCK = threading.Lock()


def not_sized_detail(board: dict) -> str:
    golden = board.get("golden") or {}
    if golden.get("sizing_error"):
        return (
            f"{board['board_id']} cannot be inspected: {golden['sizing_error']}. "
            "Register the design again with a sharper golden image"
        )
    return (
        f"{board['board_id']}'s size is not measured yet: it is measured by the "
        "machine when the first board of this design is identified"
    )


def golden_response(golden: Optional[dict]) -> Optional[dict]:

    if not golden:
        return None

    return {
        "image_url": file_url(golden["image_key"]),
        "board_image_url": file_url(golden["board_key"]),
        "analysis": golden["analysis"],
        "features": golden["features"],
        # Largest board this image has detail enough for (golden
        # references need camera.min_px_per_mm), [width, height] mm.
        "max_inspectable_mm": golden.get("max_inspectable_mm"),
        "full_detail_mm": golden.get("full_detail_mm"),
        # The identification whose measurement sized the design.
        "sized_by_identification": golden.get("sized_by"),
        "sizing_error": golden.get("sizing_error"),
    }


async def analyse_upload(file: UploadFile, width_mm, height_mm):
    """(analysis, contents, extension) of an uploaded golden image."""

    contents, extension = await read_and_validate_image(file)

    image = cv2.imdecode(np.frombuffer(contents, dtype=np.uint8), cv2.IMREAD_COLOR)

    try:
        analysis = analyse_golden(
            image, contents, CAMERA, width_mm, height_mm,
            min_confidence=OVERVIEW_SETTINGS.min_boundary_confidence,
        )
    except GoldenImageError as exc:
        raise HTTPException(status_code=422, detail=str(exc))

    return analysis, contents, extension


def design_features(analysis: GoldenAnalysis) -> tuple[DesignProfile, dict]:
    """
    The identification profile of the golden board, and a summary. With
    the size unknown it is built at the board's proportions: appearance
    and layout are compared at the design's size, whatever it is.
    """

    width, height = analysis.provisional_size()

    profile = DesignProfile.from_image(
        "new", width, height, analysis.board_image, ID_SETTINGS,
        size_known=analysis.measured,
    )

    count = len(profile.keypoints)

    summary = {
        # ORB keypoints of the layout (pads, traces, fiducials): what
        # identification matches a new board's layout against.
        "layout_keypoints": count,
        # Grey-level appearance image compared by correlation.
        "appearance_px": [int(profile.image.shape[1]), int(profile.image.shape[0])],
        "identification_px_per_mm": ID_SETTINGS.px_per_mm,
        # Width / height, checked against every board identified as it.
        "aspect": round(analysis.aspect, 4),
        "distinctive": count >= MIN_IDENTIFICATION_FEATURES,
    }

    return profile, summary


def similar_designs(analysis: GoldenAnalysis, exclude: Optional[str] = None) -> list:
    """Registered designs the golden board resembles, best first."""

    width, height = analysis.provisional_size()

    boundary = BoundaryEstimate(
        "ok", width_mm=width, height_mm=height,
        width_uncertainty_mm=0.25, height_uncertainty_mm=0.25, confidence=1.0,
        board_image=analysis.board_image,
    )

    found = []

    for board in list(boards.values()):

        if board["board_id"] == exclude or not identifiable(board):
            continue

        candidate = score_candidate(
            analysis.board_image, analysis.board_px[0] / width, boundary,
            design_profile(board), ID_SETTINGS,
            boundary_size_known=analysis.measured,
        )

        if candidate.score >= ID_SETTINGS.unknown_score:
            found.append({
                "board_id": board["board_id"],
                "board_name": board["board_name"],
                "score": round(candidate.score, 3),
                # Same size, or same proportions when a size is unknown.
                "same_size": bool(candidate.dimensions_consistent),
                "likely_same_design": bool(
                    candidate.score >= ID_SETTINGS.match_score
                    and candidate.dimensions_consistent
                ),
            })

    return sorted(found, key=lambda item: -item["score"])


def board_preview(image: np.ndarray, max_width: int = 640) -> str:
    """Small JPEG data URL of the straightened board."""

    scale = min(1.0, max_width / image.shape[1])
    small = cv2.resize(image, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    ok, data = cv2.imencode(".jpg", small, [cv2.IMWRITE_JPEG_QUALITY, 85])

    return "data:image/jpeg;base64," + base64.b64encode(data.tobytes()).decode()


def golden_report(analysis: GoldenAnalysis) -> dict:
    """Everything the registration screen shows about a golden image."""

    report = {
        "analysis": analysis.to_dict(),
        "board_preview": board_preview(analysis.board_image),
        # known: from the typed size or the scanner dpi; awaiting_machine:
        # measured by the machine's calibrated camera on the first board
        # of this design it identifies.
        "size_status": "known" if analysis.measured else "awaiting_machine",
        # Largest board the image has detail enough for, and the largest
        # it shows in the full detail boards are compared at, [w, h] mm.
        "max_inspectable_mm": [round(v, 1) for v in analysis.max_inspectable_mm(CAMERA)],
        "full_detail_mm": [round(v, 1) for v in analysis.full_detail_mm(CAMERA)],
        "scan_plan": None,
        "plan_error": None,
        "features": None,
        "similar_designs": [],
        "warnings": list(analysis.warnings),
        "ready": False,
    }

    if analysis.measured:
        try:
            plan = plan_scan(analysis.width_mm, analysis.height_mm, CAMERA)
            report["scan_plan"] = plan.to_dict()
        except ScanPlanError as exc:
            report["plan_error"] = str(exc)
            return report

    _, report["features"] = design_features(analysis)
    report["similar_designs"] = similar_designs(analysis)

    if not report["features"]["distinctive"]:
        report["warnings"].append(
            f"Only {report['features']['layout_keypoints']} distinctive features "
            "found: identification may not tell this design apart from others"
        )

    for similar in report["similar_designs"]:
        if similar["likely_same_design"]:
            report["warnings"].append(
                f"Looks like the same design as {similar['board_id']} "
                f"({similar['board_name']}, score {similar['score']:.2f}). Two "
                "registrations of one design make identification UNCERTAIN"
            )

    report["ready"] = True
    return report


def save_png(path: Path, image: np.ndarray) -> None:
    ok, encoded = cv2.imencode(".png", image)
    if not ok:
        raise ValueError(f"Could not encode {path.name}")
    path.write_bytes(encoded.tobytes())


def store_golden_references(board: dict, analysis: GoldenAnalysis, plan: ScanPlan) -> None:
    """Cuts the per-region golden references from the golden board."""

    for region_no, scan_x_mm, image in region_references(analysis, plan, CAMERA):
        ok, encoded = cv2.imencode(".png", image)
        if not ok:
            raise ValueError(f"Could not encode region {region_no}")
        store_reference(board, region_no, scan_x_mm, encoded.tobytes(), ".png")


@app.post("/boards/golden/analyze")
async def analyze_golden(
    file: UploadFile = File(...),
    width_mm: Optional[float] = Form(default=None),
    height_mm: Optional[float] = Form(default=None),
):
    """
    Finds the board in a whole-board golden image of any pixel size,
    without registering anything: its size when the image can give it,
    otherwise that the machine will measure it; the scan plan; the
    features identification will use; and registered designs it
    resembles.
    """

    analysis, _, _ = await analyse_upload(file, width_mm, height_mm)

    return golden_report(analysis)


@app.post("/boards/golden", status_code=201)
async def register_from_golden(
    board_name: str = Form(..., min_length=1),
    file: UploadFile = File(...),
    width_mm: Optional[float] = Form(default=None),
    height_mm: Optional[float] = Form(default=None),
):
    """
    Registers a PCB design from one whole-board golden image. The PCB ID
    is assigned here and the identification profile is extracted. When
    the size is known (typed, or the scanner's dpi), the per-region
    golden references are cut from the image now; otherwise the machine
    measures the first board of the design it identifies, and they are
    cut then (size_from_machine).
    """

    board_name = board_name.strip()

    if not board_name:
        raise HTTPException(status_code=422, detail="Enter a PCB name")

    analysis, contents, extension = await analyse_upload(file, width_mm, height_mm)

    report = golden_report(analysis)

    if report["plan_error"]:
        raise HTTPException(status_code=422, detail=report["plan_error"])

    width = height = plan = None
    if analysis.measured:
        width, height = round(analysis.width_mm, 2), round(analysis.height_mm, 2)
        plan = plan_scan(width, height, CAMERA)

    board = add_board(
        None, board_name, width, height, plan,
        registered_from="golden_image", profile_source="golden",
    )
    board_id = board["board_id"]
    folder = STORAGE_ROOT / "references" / board_id

    try:
        folder.mkdir(parents=True, exist_ok=True)

        (folder / f"golden{extension}").write_bytes(contents)

        # The straightened board: at the references' resolution when the
        # size is known, else at the image's own, for the machine's
        # measurement to size later.
        save_png(
            folder / "golden_board.png",
            board_at(analysis, reference_px_per_mm(analysis, CAMERA))
            if analysis.measured else analysis.board_image,
        )

        if analysis.measured:
            store_golden_references(board, analysis, plan)

        profile, features = design_features(analysis)
        profile.board_id = board_id

        with STATE_LOCK:
            board["golden"] = {
                "image_key": f"references/{board_id}/golden{extension}",
                "board_key": f"references/{board_id}/golden_board.png",
                "analysis": analysis.to_dict(),
                "features": features,
                "provisional_mm": list(analysis.provisional_size()),
                "max_inspectable_mm": report["max_inspectable_mm"],
                "full_detail_mm": report["full_detail_mm"],
                "sized_by": None,
                "sizing_error": None,
            }
            board["_profile"] = profile

    except Exception:
        # All or nothing: no half-registered design.
        with STATE_LOCK:
            boards.pop(board_id, None)
        for path in folder.glob("*"):
            path.unlink(missing_ok=True)
        raise

    return {
        "message": "Board registered from its golden image",
        **board_response(board),
        "similar_designs": report["similar_designs"],
        "warnings": report["warnings"],
    }


def size_from_machine(board: dict, width_mm: Optional[float], height_mm: Optional[float],
                      identification_id: str) -> Optional[str]:
    """
    Sizes a design registered from a golden image of unknown scale, from
    the machine's measurement of a board identified as it (the overview
    camera is calibrated): the board's size and scan plan, its golden
    references cut from the golden image at that size, and its
    identification profile at the real size. Returns None when done (or
    done before), else why it could not be; the design then stays
    without a size and cannot be inspected.
    """

    with SIZING_LOCK:

        if size_known(board):
            return None

        golden = board["golden"]

        if not width_mm or not height_mm:
            return "the overview did not measure the board's size"

        width, height = round(width_mm, 2), round(height_mm, 2)

        try:
            analysis = machine_measured(
                load_stored_image(golden["board_key"]), width, height, CAMERA,
                located=golden["analysis"],
            )
            plan = plan_scan(width, height, CAMERA)
        except (GoldenImageError, ScanPlanError) as exc:
            with STATE_LOCK:
                golden["sizing_error"] = str(exc)
            return str(exc)

        with STATE_LOCK:
            board.update(width_mm=width, height_mm=height, plan=plan)

        try:
            store_golden_references(board, analysis, plan)
        except Exception:
            with STATE_LOCK:
                board.update(width_mm=None, height_mm=None, plan=None,
                             references={}, reference_regions=[])
            raise

        with STATE_LOCK:
            golden["analysis"] = analysis.to_dict()
            golden["sized_by"] = identification_id
            golden["sizing_error"] = None
            # Rebuilt at the real size, size checked in mm from now on.
            board.pop("_profile", None)

    logger.info("%s sized by the machine (%s): %.2f x %.2f mm",
                board["board_id"], identification_id, width, height)

    return None


# ============================================================
# 10b. IDENTIFY AN UNKNOWN BOARD
# POST /identifications, POST /identifications/{id}/frames,
# POST /identifications/{id}/run, GET /identifications/{id},
# POST /identifications/{id}/resolve
# ============================================================

def references_complete(board: dict) -> bool:
    plan = board_plan(board)
    return plan is not None and len(board["references"]) == plan.total_regions


def identifiable(board: dict) -> bool:
    """Compared with unknown boards: all golden references in place, or
    a golden image whose size the machine is still to measure."""

    if references_complete(board):
        return True

    return (
        not size_known(board)
        and bool(board.get("golden"))
        and board.get("profile_source") == "golden"
    )


def design_profile(board: dict) -> DesignProfile:
    """What identification compares with, built once from the board's
    golden references (cleared when a reference is replaced)."""

    profile = board.get("_profile")

    golden = board.get("golden")

    if profile is None and golden and board.get("profile_source") == "golden":

        # Straight from the whole-board golden image: no stitching. Until
        # the machine measures the design, at its proportions only.
        known = size_known(board)
        width, height = (
            (board["width_mm"], board["height_mm"]) if known
            else golden["provisional_mm"]
        )
        profile = DesignProfile.from_image(
            board["board_id"], width, height,
            load_stored_image(golden["board_key"]), ID_SETTINGS,
            size_known=known,
        )

        board["_profile"] = profile

    if profile is None:

        profile = profile_from_references(
            board["board_id"],
            board["width_mm"],
            board["height_mm"],
            [
                (
                    load_reference_image(board, region_no),
                    board["references"][region_no]["scan_x_mm"],
                    CAMERA.canonical_px_per_mm,
                )
                for region_no in sorted(board["references"])
            ],
            ID_SETTINGS,
        )

        board["_profile"] = profile

    return profile


def get_identification_or_404(identification_id: str) -> dict:

    identification = identifications.get(identification_id)

    if identification is None:
        raise HTTPException(status_code=404, detail="Identification not found")

    return identification


def validate_overview_frame(
    identification: dict,
    frame_no: int,
    camera_x_mm: float,
    contents: bytes
) -> dict:
    """
    An overview frame must span the camera's whole field of view, lie
    within the sweep's range and overlap its neighbours by at least
    camera.min_overlap (or it cannot be stitched reliably).
    """

    plan = OVERVIEW_PLAN
    tolerance = CAMERA.max_position_error_mm

    if not 1 <= frame_no <= plan.max_frames:
        raise HTTPException(
            status_code=400,
            detail=f"frame_no must be between 1 and {plan.max_frames}"
        )

    if not math.isfinite(camera_x_mm) or not (
        plan.start_x_mm - tolerance <= camera_x_mm <= plan.max_x_mm + tolerance
    ):
        raise HTTPException(
            status_code=400,
            detail=(
                f"camera_x_mm must be between {plan.start_x_mm - tolerance:g} "
                f"and {plan.max_x_mm + tolerance:g} mm (the sweep's range)"
            )
        )

    dimensions = image_dimensions(contents)

    if dimensions is None:
        raise HTTPException(status_code=400, detail="Could not read the image size")

    width_px, height_px = dimensions
    px_per_mm = width_px / plan.fov_width_mm
    expected_height = px_per_mm * plan.fov_height_mm

    if px_per_mm < CAMERA.min_px_per_mm or abs(height_px - expected_height) > 0.02 * expected_height:
        raise HTTPException(
            status_code=422,
            detail=(
                f"Overview frame is {width_px}x{height_px} px; it must be a whole "
                f"camera frame ({plan.fov_width_mm:.2f} x {plan.fov_height_mm:.2f} mm, "
                f"same aspect as {CAMERA.resolution_px[0]}x{CAMERA.resolution_px[1]}) "
                f"at {CAMERA.min_px_per_mm:g} px/mm or more"
            )
        )

    frames = identification["frames"]

    for neighbour, left, right in (
        (frame_no - 1, frames.get(frame_no - 1, {}).get("camera_x_mm"), camera_x_mm),
        (frame_no + 1, camera_x_mm, frames.get(frame_no + 1, {}).get("camera_x_mm")),
    ):
        if left is None or right is None:
            continue

        overlap = actual_overlap(left, right, plan.fov_width_mm)

        if right <= left or overlap < CAMERA.min_overlap - 1e-6:
            raise HTTPException(
                status_code=422,
                detail=(
                    f"Frame {frame_no} at {camera_x_mm:g} mm overlaps frame "
                    f"{neighbour} by {overlap:.0%} (minimum {CAMERA.min_overlap:.0%}): "
                    f"frames must advance by at most {plan.step_mm:.2f} mm"
                )
            )

    return {
        "frame_no": frame_no,
        "camera_x_mm": round(camera_x_mm, 3),
        "width_px": width_px,
        "height_px": height_px,
        "px_per_mm": round(px_per_mm, 3),
    }


def identification_response(identification: dict) -> dict:

    frames = [
        {**frame, "image_url": file_url(frame["s3_key"])}
        for _, frame in sorted(identification["frames"].items())
    ]

    return {
        "identification_id": identification["identification_id"],
        "status": identification["status"],
        "frames_received": len(frames),
        "frames": frames,
        "overview_plan": OVERVIEW_PLAN.to_dict(),
        "overview": identification["overview"],
        "overview_image_url": (
            file_url(identification["overview_key"])
            if identification["overview_key"] else None
        ),
        "board_image_url": (
            file_url(identification["board_key"])
            if identification["board_key"] else None
        ),
        "result": identification["result"],
        "matched_board": identification["matched_board"],
        "board_id": identified_board_id(identification),
        "resolved_board_id": identification["resolved_board_id"],
        "resolved_at": identification["resolved_at"],
        "skipped_boards": identification["skipped_boards"],
        "inspection_id": identification["inspection_id"],
        "timings": identification["timings"],
        "error": identification["error"],
        "created_at": identification["created_at"],
        "completed_at": identification["completed_at"],
    }


def save_overview_images(identification: dict, overview) -> None:
    """Stitched overview with the measured outline, and the board cut out."""

    folder = STORAGE_ROOT / "identifications" / identification["identification_id"]

    if overview.stitch is None:
        return

    image = overview.stitch.image.copy()
    corners = overview.boundary.corners_px

    if corners:
        cv2.polylines(
            image, [np.round(np.array(corners)).astype(np.int32)], True,
            (0, 200, 255), 2, cv2.LINE_AA
        )

    if cv2.imwrite(str(folder / "overview.png"), image):
        identification["overview_key"] = (
            f"identifications/{identification['identification_id']}/overview.png"
        )

    if overview.boundary.board_image is not None and cv2.imwrite(
        str(folder / "board.png"), overview.boundary.board_image
    ):
        identification["board_key"] = (
            f"identifications/{identification['identification_id']}/board.png"
        )


@app.post("/identifications", status_code=201)
def create_identification():
    """
    Starts identifying a board whose design and size are unknown. The
    response's overview_plan tells the camera where to start, how far
    it may step and where the gantry ends; the camera sweeps until the
    board's far edge is in a frame (inspection/overview_scanner.py) and
    uploads each frame to /identifications/{id}/frames.
    """

    identification_id = f"IDN-{uuid4().hex[:12].upper()}"

    identification = {
        "identification_id": identification_id,
        "status": "receiving",
        "frames": {},
        "overview": None,
        "overview_key": None,
        "board_key": None,
        "result": None,
        "matched_board": None,
        "resolved_board_id": None,
        "resolved_at": None,
        "skipped_boards": [],
        "inspection_id": None,
        "timings": {},
        "error": None,
        "created_at": current_time(),
        "completed_at": None,
    }

    with STATE_LOCK:
        identifications[identification_id] = identification

    return identification_response(identification)


@app.post("/identifications/{identification_id}/frames")
async def upload_overview_frame(

    identification_id: str,

    frame_no: int = Form(...),

    # Camera position the frame was taken at (encoder), machine mm
    # (0 = the stopper).
    camera_x_mm: float = Form(...),

    file: UploadFile = File(...)

):

    identification = get_identification_or_404(identification_id)

    if identification["status"] != "receiving":
        raise HTTPException(
            status_code=409,
            detail="Identification is no longer accepting frames"
        )

    contents, extension = await read_and_validate_image(file)

    geometry = validate_overview_frame(identification, frame_no, camera_x_mm, contents)

    folder = STORAGE_ROOT / "identifications" / identification_id
    folder.mkdir(parents=True, exist_ok=True)

    for old_file in folder.glob(f"frame_{frame_no}.*"):
        old_file.unlink(missing_ok=True)

    image_name = f"frame_{frame_no}{extension}"
    (folder / image_name).write_bytes(contents)

    frame = {
        **geometry,
        "s3_key": f"identifications/{identification_id}/{image_name}",
        "uploaded_at": current_time(),
    }

    with STATE_LOCK:

        if identification["status"] != "receiving":
            raise HTTPException(
                status_code=409,
                detail="Identification is no longer accepting frames"
            )

        identification["frames"][frame_no] = frame

        received = len(identification["frames"])

    return {
        "identification_id": identification_id,
        **frame,
        "image_url": file_url(frame["s3_key"]),
        "status": "uploaded",
        "frames_received": received,
    }


@app.post("/identifications/{identification_id}/run")
def run_identification(identification_id: str):
    """
    Stitches the frames, measures the board and compares it with every
    registered design that has all its golden references. Runs in the
    request (a second or so) and returns the result:
      MATCH      board_id and matched_board (registered size, scan plan,
                 golden references) are set: open the inspection with
                 POST /inspections {"identification_id": ...};
      UNCERTAIN  / UNKNOWN: no board is chosen; the operator resolves it
                 (POST /identifications/{id}/resolve) or registers it.
    """

    identification = get_identification_or_404(identification_id)

    with STATE_LOCK:

        if identification["status"] != "receiving":
            raise HTTPException(
                status_code=409,
                detail=f"Identification is already {identification['status']}"
            )

        frames = [frame for _, frame in sorted(identification["frames"].items())]
        numbers = [frame["frame_no"] for frame in frames]

        if not frames or numbers != list(range(1, len(frames) + 1)):
            raise HTTPException(
                status_code=422,
                detail=(
                    "Overview frames must be numbered 1..N without gaps; "
                    f"received {numbers or 'none'}"
                )
            )

        identification["status"] = "processing"

    started = time_module.perf_counter()

    try:

        overview = build_overview(
            [load_stored_image(frame["s3_key"]) for frame in frames],
            [frame["camera_x_mm"] for frame in frames],
            CAMERA,
            OVERVIEW_SETTINGS,
            position_uncertainty_mm=X_REPEATABILITY_MM,
        )

        overview_ms = int((time_module.perf_counter() - started) * 1000)

        candidates = [board for board in list(boards.values()) if identifiable(board)]
        skipped = sorted(
            board["board_id"] for board in list(boards.values())
            if not identifiable(board)
        )

        result = identify(
            overview.boundary,
            overview.stitch.px_per_mm if overview.stitch else OVERVIEW_SETTINGS.px_per_mm,
            [design_profile(board) for board in candidates],
            ID_SETTINGS,
        )

        save_overview_images(identification, overview)

        matched = None
        if result.result == "MATCH":
            board = boards[result.board_id]
            if not size_known(board):
                # First board of a design registered without a size: the
                # calibrated overview measured it, which sizes the design.
                problem = size_from_machine(
                    board, overview.boundary.width_mm, overview.boundary.height_mm,
                    identification_id,
                )
                if problem:
                    result.reasons.append(
                        f"{result.board_id} was registered without a size and "
                        f"cannot be inspected: {problem}"
                    )
                else:
                    result.reasons.append(
                        f"{result.board_id} was registered without a size: measured "
                        f"here as {board['width_mm']:.2f} x {board['height_mm']:.2f} mm, "
                        "which now sizes its golden references"
                    )
            matched = board_response(board)

        with STATE_LOCK:
            identification.update({
                "status": "done",
                "overview": overview.to_dict(),
                "result": result.to_dict(),
                "matched_board": matched,
                "skipped_boards": skipped,
                "timings": {
                    "overview_ms": overview_ms,
                    "identification_ms": int(
                        (time_module.perf_counter() - started) * 1000
                    ) - overview_ms,
                },
                "completed_at": current_time(),
            })

    except Exception as exc:

        logger.exception("Identification %s failed", identification_id)

        with STATE_LOCK:
            identification["status"] = "failed"
            identification["error"] = str(exc)
            identification["completed_at"] = current_time()

    return identification_response(identification)


@app.get("/identifications/{identification_id}")
def get_identification(identification_id: str):

    return identification_response(get_identification_or_404(identification_id))


@app.post("/identifications/{identification_id}/resolve")
def resolve_identification(identification_id: str, request: IdentificationResolve):
    """
    The operator's decision for a board identification did not settle
    (or got wrong): the board is this registered design. The design must
    have all its golden references.
    """

    identification = get_identification_or_404(identification_id)
    board = get_board_or_404(request.board_id)

    if not size_known(board) and identifiable(board):
        size_by_operator_choice(identification, board)

    if not references_complete(board):
        raise HTTPException(
            status_code=409,
            detail=f"{request.board_id} has no complete set of golden references"
        )

    with STATE_LOCK:

        if identification["status"] != "done":
            raise HTTPException(
                status_code=409,
                detail=f"Identification is {identification['status']}; run it first"
            )

        if identification["inspection_id"]:
            raise HTTPException(
                status_code=409,
                detail="Identification already used by an inspection"
            )

        identification["resolved_board_id"] = request.board_id
        identification["resolved_at"] = current_time()
        identification["matched_board"] = board_response(board)

    return identification_response(identification)


def size_by_operator_choice(identification: dict, board: dict) -> None:
    """
    The operator says the identified board is a design still without a
    size: size it from this board's measurement, if its proportions
    agree with the golden image's.
    """

    if identification["status"] != "done":
        raise HTTPException(
            status_code=409,
            detail=f"Identification is {identification['status']}; run it first"
        )

    measured = (identification.get("overview") or {}).get("boundary") or {}
    width, height = measured.get("width_mm"), measured.get("height_mm")

    if not width or not height:
        raise HTTPException(
            status_code=409,
            detail=(
                f"The overview did not measure this board, so it cannot size "
                f"{board['board_id']}"
            )
        )

    boundary = BoundaryEstimate(
        "ok", width_mm=width, height_mm=height,
        width_uncertainty_mm=measured.get("width_uncertainty_mm"),
        height_uncertainty_mm=measured.get("height_uncertainty_mm"),
    )
    golden_aspect = board["golden"]["analysis"]["aspect"]
    difference = (width / height) / golden_aspect - 1

    if abs(difference) > aspect_tolerance(boundary, ID_SETTINGS):
        raise HTTPException(
            status_code=409,
            detail=(
                f"This board ({width:.2f} x {height:.2f} mm) has different "
                f"proportions from {board['board_id']}'s golden image "
                f"({100 * abs(difference):.1f}% off): it is not that design, or "
                "it lies the other way round"
            )
        )

    problem = size_from_machine(board, width, height, identification["identification_id"])

    if problem:
        raise HTTPException(
            status_code=409,
            detail=f"{board['board_id']} cannot be inspected: {problem}"
        )


# ============================================================
# 11. CREATE A NEW INSPECTION
# POST /inspections
# ============================================================

def identified_board_id(identification: dict) -> Optional[str]:
    """The design an identification settled on, or None: a MATCH, or the
    operator's choice after UNCERTAIN / UNKNOWN. Never a best guess."""

    if identification.get("resolved_board_id"):
        return identification["resolved_board_id"]

    result = identification.get("result") or {}

    if result.get("result") == "MATCH":
        return result.get("board_id")

    return None


@app.post("/inspections", status_code=201)
def create_inspection(request: InspectionCreate):

    identification = None
    board_id = request.board_id

    if request.identification_id is not None:

        identification = identifications.get(request.identification_id)

        if identification is None:
            raise HTTPException(status_code=404, detail="Identification not found")

        identified = identified_board_id(identification)

        if identified is None:

            outcome = (identification.get("result") or {}).get("result")

            raise HTTPException(
                status_code=409,
                detail=(
                    f"Identification {request.identification_id} is "
                    f"{outcome or identification['status']}, not a match: no golden "
                    "reference is chosen automatically. An operator must select "
                    "the design (POST /identifications/{id}/resolve) or register it."
                )
            )

        if board_id is not None and board_id != identified:
            raise HTTPException(
                status_code=409,
                detail=(
                    f"The board was identified as {identified}, not {board_id}"
                )
            )

        if identification.get("inspection_id"):
            raise HTTPException(
                status_code=409,
                detail=(
                    f"Identification {request.identification_id} was already "
                    f"used by inspection {identification['inspection_id']}"
                )
            )

        board_id = identified

    if board_id is None:
        raise HTTPException(
            status_code=422,
            detail="Give board_id or identification_id"
        )

    board = get_board_or_404(board_id)

    if not size_known(board):
        raise HTTPException(status_code=409, detail=not_sized_detail(board))

    plan = board_plan(board)

    inspection_id = generate_inspection_id()

    # Where the board actually lies (measured in the overview), so the
    # camera can aim relative to it (scan_plan.camera_targets).
    board_offset_mm = None
    if identification is not None:
        board_offset_mm = (identification.get("overview") or {}).get(
            "boundary", {}
        ).get("x_start_mm")

    inspection_data = {
        "inspection_id": inspection_id,
        "board_id": board_id,
        "identification_id": request.identification_id,
        "board_offset_mm": board_offset_mm,
        "status": "receiving",
        "regions_received": 0,
        # The plan is copied so the inspection keeps it even if the
        # camera calibration changes later.
        "plan": plan,
        "total_regions": plan.total_regions,
        "regions": {},
        "decision": None,
        "review_reasons": [],
        "defects": [],
        "cv_candidates": [],
        "timings": {},
        "model_version": None,
        "annotated_images": [],
        "error": None,
        "created_at": current_time(),
        "completed_at": None,
        "sorted_tray": None,
        "sorted_at": None
    }

    with STATE_LOCK:

        if identification is not None:

            # Re-check: one identification is one board on the fixture.
            if identification.get("inspection_id"):
                raise HTTPException(
                    status_code=409,
                    detail="Identification already used by another inspection"
                )

            identification["inspection_id"] = inspection_id

        inspections[inspection_id] = inspection_data

    return {
        "inspection_id": inspection_id,
        "board_id": board_id,
        "identification_id": request.identification_id,
        "board_offset_mm": board_offset_mm,
        "status": "receiving",
        "regions_received": 0,
        "total_regions": plan.total_regions,
        "created_at": inspection_data["created_at"],
        "scan_plan": plan.to_dict()
    }


# ============================================================
# 12. UPLOAD CAMERA REGION IMAGE
# POST /inspections/{id}/regions
# ============================================================

@app.post("/inspections/{inspection_id}/regions")
async def upload_region(

    inspection_id: str,

    region_no: int = Form(...),

    # Camera position reported by the encoder; defaults to the plan.
    scan_x_mm: Optional[float] = Form(default=None),

    file: UploadFile = File(...)

):

    upload_start = time_module.perf_counter()

    inspection = get_inspection_or_404(inspection_id)

    if inspection["status"] != "receiving":

        raise HTTPException(
            status_code=409,
            detail="Inspection is no longer accepting images"
        )

    contents, extension = await read_and_validate_image(file)

    geometry = validate_region_upload(
        inspection["plan"], region_no, scan_x_mm, contents,
        uploaded=dict(inspection["regions"])
    )

    image_name = save_region_file(
        STORAGE_ROOT / "inspections" / inspection_id,
        region_no,
        extension,
        contents
    )

    storage_key = f"inspections/{inspection_id}/{image_name}"

    upload_ms = int((time_module.perf_counter() - upload_start) * 1000)

    region_data = {
        "inspection_id": inspection_id,
        **geometry,
        "s3_key": storage_key,
        "upload_ms": upload_ms,
        "uploaded_at": current_time()
    }

    with STATE_LOCK:

        # Re-check: the inspection may have started meanwhile.
        if inspection["status"] != "receiving":

            raise HTTPException(
                status_code=409,
                detail="Inspection is no longer accepting images"
            )

        # Re-uploading the same region replaces its metadata.
        inspection["regions"][region_no] = region_data

        inspection["regions_received"] = len(inspection["regions"])

        regions_received = inspection["regions_received"]

    return {
        "inspection_id": inspection_id,
        **geometry,
        "s3_key": storage_key,
        "status": "uploaded",
        "regions_received": regions_received,
        "total_regions": inspection["total_regions"]
    }


# ============================================================
# 13. TEMPORARY MOCK INSPECTION LOGIC
# ============================================================

# Separate RNG so a configured seed gives reproducible results.
mock_rng = random.Random(MOCK_SEED)



def cv_inspect(region_images: list[dict], board: dict) -> dict:
    """
    Compare inspection regions with the board's golden references using
    the shared pipeline in inspection/inspection.py.

    Returns its result: "defects" (CV candidates, duplicates from
    overlapping regions merged, bbox_mm from the planned position),
    "regions" (aligned image and transform per region) and
    "alignment_failures".
    """

    return inspect_regions(
        regions=[
            {
                "region_no": region["region_no"],
                # References sit at the planned position; alignment
                # removes the overshoot, so planned_x_mm locates defects.
                "scan_x_mm": region["planned_x_mm"],
                "actual_scan_x_mm": region["scan_x_mm"],
                "image": load_stored_image(region["s3_key"]),
                "reference": load_reference_image(board, region["region_no"]),
                "image_px_per_mm": region["px_per_mm"],
            }
            for region in region_images
        ],
        canonical_px_per_mm=CAMERA.canonical_px_per_mm,
        stitch=False,
        settings=CV_SETTINGS,
    )



def create_annotated_image(
    aligned_image: np.ndarray,
    alignment_transform: np.ndarray,
    region: dict,
    cv_candidates: list[dict],
    ai_defects: list[dict],
) -> np.ndarray:
    """
    Draw CV and AI bounding boxes on the canonical aligned image.

    Yellow: OpenCV candidates.
    Red: AI-classified defects.
    """

    annotated = aligned_image.copy()

    # Draw CV candidates (already in canonical aligned coordinates).
    for candidate in cv_candidates:
        if candidate["region_no"] != region["region_no"]:
            continue

        x1, y1, x2, y2 = [
            int(round(v)) for v in candidate["bbox_px"]
        ]

        cv2.rectangle(
            annotated, (x1, y1), (x2, y2),
            (0, 220, 255), 2
        )

        cv2.putText(
            annotated, "CV",
            (x1, max(20, y1 - 7)),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.5, (0, 220, 255), 2, cv2.LINE_AA
        )

    # Convert AI boxes from native pixels to canonical pixels,
    # then apply the geometric alignment transformation.
    scale = CAMERA.canonical_px_per_mm / region["px_per_mm"]

    for defect in ai_defects:
        if defect["region_no"] != region["region_no"]:
            continue

        x1, y1, x2, y2 = defect["bbox"]

        corners = np.array(
            [[
                [x1 * scale, y1 * scale],
                [x2 * scale, y1 * scale],
                [x2 * scale, y2 * scale],
                [x1 * scale, y2 * scale],
            ]],
            dtype=np.float32
        )

        transformed = cv2.transform(
            corners, alignment_transform
        )[0]

        left = int(round(transformed[:, 0].min()))
        top = int(round(transformed[:, 1].min()))
        right = int(round(transformed[:, 0].max()))
        bottom = int(round(transformed[:, 1].max()))

        cv2.rectangle(
            annotated, (left, top), (right, bottom),
            (0, 0, 255), 2
        )

        label = defect["class"].upper()

        cv2.putText(
            annotated, label,
            (left, max(20, top - 7)),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.5, (0, 0, 255), 2, cv2.LINE_AA
        )

    return annotated


def save_annotated_images(
    inspection_id: str,
    region_images: list[dict],
    cv_regions: dict,
    cv_candidates: list[dict],
    ai_defects: list[dict]
) -> list[str]:
    """
    Saves one annotated image per region as
    inspections/{id}/annotated/region_<n>.png and returns the storage
    keys (the contract's annotated_images). A region that could not be
    aligned is saved unannotated, at canonical scale.
    """

    folder = STORAGE_ROOT / "inspections" / inspection_id / "annotated"
    folder.mkdir(parents=True, exist_ok=True)

    keys = []

    for region in region_images:

        region_no = region["region_no"]
        cv_region = cv_regions.get(region_no, {})

        if cv_region.get("aligned"):
            annotated = create_annotated_image(
                aligned_image=cv_region["aligned_image"],
                alignment_transform=cv_region["alignment_transform"],
                region=region,
                cv_candidates=cv_candidates,
                ai_defects=ai_defects,
            )
        else:
            annotated = resize_to_px_per_mm(
                load_stored_image(region["s3_key"]),
                region["px_per_mm"],
                CAMERA.canonical_px_per_mm,
                CAMERA.min_px_per_mm
            )

        filename = f"region_{region_no}.png"

        if not cv2.imwrite(str(folder / filename), annotated):
            raise RuntimeError(
                f"Failed to save annotated image for region {region_no}"
            )

        keys.append(f"inspections/{inspection_id}/annotated/{filename}")

    return keys


def mock_ai_inspect(region_images: list) -> dict:
    """
    TEMPORARY MOCK. Replace with M2 YOLO inference.
    Must return {"defects": [...], "model_version": str}, bbox in
    pixels of the uploaded region image.
    """

    # mock.decision in machine.yaml forces an outcome; null means random
    # (reproducible when mock.seed is set).
    outcome = MOCK_DECISION or mock_rng.choice(["PASS", "FAIL", "REVIEW"])

    defects = []

    if outcome == "FAIL":

        defects.append({
            "class": "open",
            "bbox": [120, 240, 180, 300],
            "confidence": 0.92,
            "source": "AI",
            "region_no": region_images[0]["region_no"]
        })

    elif outcome == "REVIEW":

        defects.append({
            "class": "short",
            "bbox": [300, 420, 360, 480],
            "confidence": 0.45,
            "source": "AI",
            "region_no": region_images[-1]["region_no"]
        })

    return {
        "defects": defects,
        "model_version": "stub-v1"
    }


def unexplained_cv_candidates(cv_candidates: list, ai_defects: list) -> list:
    """CV candidates that no AI defect box overlaps on the board."""

    return [
        candidate
        for candidate in cv_candidates
        if not any(
            bbox_iou(candidate["bbox_mm"], defect["bbox_mm"]) > 0
            for defect in ai_defects
        )
    ]


def fail_threshold(defect_class: str) -> float:
    """Confidence at or above which an AI defect of this class FAILs."""

    return CLASS_FAIL_CONFIDENCE.get(defect_class, FAIL_CONFIDENCE)


def decide(
    ai_defects: list,
    cv_candidates: Optional[list] = None,
    alignment_failures: Optional[list] = None
) -> tuple[str, list[str]]:
    """
    Combines AI defects and CV candidates into PASS / FAIL / REVIEW,
    with the reasons for a REVIEW. Placeholder rule until M2 delivers
    the final decision logic. A board is never PASSed while the CV
    found something the AI did not explain, or a region could not be
    checked.

    - AI detections below decision.min_confidence are ignored as noise
    - an AI defect at or above its class's fail confidence
      (decision.class_fail_confidence, else fail_confidence) -> FAIL
    - otherwise any of: a low-confidence AI defect, a CV difference no
      AI defect overlaps, a region that could not be aligned -> REVIEW
    - otherwise -> PASS
    """

    ai_defects = [
        defect for defect in ai_defects
        if defect["confidence"] >= MIN_CONFIDENCE
    ]

    if any(
        defect["confidence"] >= fail_threshold(defect.get("class", ""))
        for defect in ai_defects
    ):
        return "FAIL", []

    reasons = [failure["reason"] for failure in alignment_failures or []]

    low_confidence = len(ai_defects)

    if low_confidence:
        thresholds = {fail_threshold(defect.get("class", "")) for defect in ai_defects}
        limit = (
            f"{thresholds.pop():g} confidence" if len(thresholds) == 1
            else "their class's fail confidence"
        )
        reasons.append(f"{low_confidence} AI defect(s) below {limit}")

    unexplained = unexplained_cv_candidates(cv_candidates or [], ai_defects)

    if unexplained:
        regions = sorted({candidate["region_no"] for candidate in unexplained})
        reasons.append(
            f"{len(unexplained)} visual difference(s) from the golden "
            f"reference not classified by the AI (region "
            f"{', '.join(str(number) for number in regions)})"
        )

    return ("REVIEW" if reasons else "PASS"), reasons


def locate_defects(defects: list, regions: dict) -> list:
    """
    Validates defects, adds each one's position on the board in mm
    ("bbox_mm") and merges duplicates seen in two overlapping regions.
    """

    located = []

    for raw in defects:

        defect = Defect.model_validate(raw).model_dump(by_alias=True)

        region = regions.get(defect["region_no"])

        if region is None:
            raise ValueError(f"Invalid defect region: {defect['region_no']}")

        defect["bbox_mm"] = region_bbox_to_board_mm(
            defect["bbox"],
            region["scan_x_mm"],
            region["px_per_mm"]
        )

        located.append(defect)

    return merge_overlapping_defects(located)


# ============================================================
# 14. START PCB INSPECTION
# POST /inspections/{id}/run
# ============================================================

def process_inspection(inspection_id: str):
    """Runs in the background after POST /run returns 202."""

    inspection = inspections[inspection_id]

    board = boards[inspection["board_id"]]

    region_images = [
        inspection["regions"][region_no]
        for region_no in inspection["plan"].region_numbers()
    ]

    try:

        total_start = time_module.perf_counter()

        cv_start = time_module.perf_counter()
        cv_result = cv_inspect(region_images, board)
        cv_ms = int((time_module.perf_counter() - cv_start) * 1000)

        ai_start = time_module.perf_counter()
        ai_result = mock_ai_inspect(region_images)
        ai_ms = int((time_module.perf_counter() - ai_start) * 1000)

        # Validate and locate AI-classified defects.
        ai_defects = locate_defects(
            ai_result["defects"],
            inspection["regions"]
        )

        # Raw OpenCV candidates are kept separate from classified defects.
        cv_candidates = [
            CVCandidate.model_validate(candidate).model_dump(by_alias=True)
            for candidate in cv_result["defects"]
        ]

        alignment_failures = cv_result["alignment_failures"]

        decision, review_reasons = decide(
            ai_defects, cv_candidates, alignment_failures
        )

        total_ms = int((time_module.perf_counter() - total_start) * 1000)

        annotated_images = save_annotated_images(
            inspection_id,
            region_images,
            {result["region_no"]: result for result in cv_result["regions"]},
            cv_candidates,
            ai_defects
        )

    except Exception as exc:

        logger.exception("Inspection %s failed", inspection_id)

        with STATE_LOCK:
            inspection["status"] = "error"
            inspection["error"] = str(exc)

        return

    upload_ms = sum(region["upload_ms"] for region in region_images)

    with STATE_LOCK:

        inspection["decision"] = decision
        inspection["review_reasons"] = review_reasons
        inspection["defects"] = ai_defects
        inspection["cv_candidates"] = cv_candidates
        inspection["model_version"] = ai_result["model_version"]
        inspection["timings"] = {
            "upload_ms": upload_ms,
            "cv_inspection_ms": cv_ms,
            "ai_inspection_ms": ai_ms,
            "total_inspection_ms": total_ms
        }
        inspection["annotated_images"] = annotated_images
        inspection["error"] = None
        inspection["status"] = "done"
        inspection["completed_at"] = current_time()


@app.post("/inspections/{inspection_id}/run", status_code=202)
def run_inspection(inspection_id: str, background_tasks: BackgroundTasks):

    with STATE_LOCK:

        inspection = get_inspection_or_404(inspection_id)

        total_regions = inspection["total_regions"]

        if inspection["status"] == "done":

            raise HTTPException(
                status_code=409,
                detail="Inspection has already completed"
            )

        if inspection["status"] == "inspecting":

            raise HTTPException(
                status_code=409,
                detail="Inspection is already running"
            )

        if inspection["regions_received"] != total_regions:

            raise HTTPException(
                status_code=400,
                detail=f"All {total_regions} camera-region images must be uploaded first"
            )

        # CV compares every region with its golden reference, so all
        # references must be there before the run starts.
        board = boards[inspection["board_id"]]

        missing = [
            region_no
            for region_no in inspection["plan"].region_numbers()
            if region_no not in board["references"]
        ]

        if missing:

            raise HTTPException(
                status_code=400,
                detail=(
                    f"Board {inspection['board_id']} has no golden reference "
                    f"for region(s) {', '.join(str(n) for n in missing)}; "
                    f"upload them via POST /boards/{inspection['board_id']}/references"
                )
            )

        # "receiving" or "error" (retry) -> "inspecting"
        inspection["status"] = "inspecting"
        inspection["error"] = None

    background_tasks.add_task(process_inspection, inspection_id)

    return {
        "inspection_id": inspection_id,
        "board_id": inspection["board_id"],
        "status": "inspecting",
        "message": "Inspection started",
        "regions_received": inspection["regions_received"],
        "total_regions": total_regions
    }


# ============================================================
# 15. GET INSPECTION DETAILS
# GET /inspections/{id}
# ============================================================

@app.get("/inspections/{inspection_id}")
def get_inspection(inspection_id: str):

    inspection = get_inspection_or_404(inspection_id)

    regions = [
        {
            "region_no": region["region_no"],
            "planned_x_mm": region["planned_x_mm"],
            "scan_x_mm": region["scan_x_mm"],
            "width_px": region["width_px"],
            "height_px": region["height_px"],
            "px_per_mm": region["px_per_mm"],
            "s3_key": region["s3_key"],
            "image_url": file_url(region["s3_key"]),
            "uploaded_at": region["uploaded_at"]
        }
        for _, region in sorted(inspection["regions"].items())
    ]

    return {
        "inspection_id": inspection["inspection_id"],
        "board_id": inspection["board_id"],
        "identification_id": inspection.get("identification_id"),
        "board_offset_mm": inspection.get("board_offset_mm"),
        "status": inspection["status"],
        "regions_received": inspection["regions_received"],
        "total_regions": inspection["total_regions"],
        "decision": inspection["decision"],
        "defects": inspection["defects"],
        "review_reasons": inspection["review_reasons"],
        "cv_candidates": inspection["cv_candidates"],
        "timings": inspection["timings"],
        "model_version": inspection["model_version"],
        "annotated_images": inspection["annotated_images"],
        "annotated_image_urls": [
            file_url(key) for key in inspection["annotated_images"]
        ],
        "regions": regions,
        "scan_plan": inspection["plan"].to_dict(),
        "error": inspection["error"],
        "sorted_tray": inspection["sorted_tray"],
        "created_at": inspection["created_at"],
        "completed_at": inspection["completed_at"],
        "sorted_at": inspection["sorted_at"]
    }


# ============================================================
# 16. GET INSPECTION HISTORY
# GET /inspections
# ============================================================

@app.get("/inspections")
def get_inspections(

    board_id: Optional[str] = Query(default=None),

    decision: Optional[
        Literal["PASS", "FAIL", "REVIEW"]
    ] = Query(default=None),

    from_date: Optional[str] = Query(
        default=None,
        alias="from"
    ),

    to_date: Optional[str] = Query(
        default=None,
        alias="to"
    )

):

    start = parse_query_datetime(from_date, end_of_day=False) if from_date else None

    end = parse_query_datetime(to_date, end_of_day=True) if to_date else None

    results = []

    for item in list(inspections.values()):

        if board_id and item["board_id"] != board_id:
            continue

        if decision and item["decision"] != decision:
            continue

        created = datetime.fromisoformat(item["created_at"])

        if start and created < start:
            continue

        if end and created > end:
            continue

        results.append(item)

    results.sort(
        key=lambda item: item["created_at"],
        reverse=True
    )

    history = [
        {
            "inspection_id": item["inspection_id"],
            "board_id": item["board_id"],
            "decision": item["decision"],
            "status": item["status"],
            "defect_count": len(item["defects"]),
            "model_version": item["model_version"],
            "created_at": item["created_at"]
        }
        for item in results
    ]

    return {
        "inspections": history,
        "total": len(history)
    }


# ============================================================
# 17. RECORD PCB SEGREGATION
# POST /inspections/{id}/sorted
# ============================================================

@app.post("/inspections/{inspection_id}/sorted")
def record_sorted(

    inspection_id: str,

    request: SortingRequest

):

    with STATE_LOCK:

        inspection = get_inspection_or_404(inspection_id)

        if inspection["status"] != "done":

            raise HTTPException(
                status_code=409,
                detail="Inspection must finish before sorting"
            )

        if inspection["sorted_tray"] is not None:

            raise HTTPException(
                status_code=409,
                detail=f"Already sorted into {inspection['sorted_tray']} tray"
            )

        # REVIEW boards go to the FAIL tray.
        expected_tray = (
            "PASS"
            if inspection["decision"] == "PASS"
            else "FAIL"
        )

        if request.tray != expected_tray:

            raise HTTPException(
                status_code=400,
                detail=f"Expected tray: {expected_tray}"
            )

        inspection["sorted_tray"] = request.tray

        inspection["sorted_at"] = current_time()

    return {
        "inspection_id": inspection_id,
        "decision": inspection["decision"],
        "sorted_tray": request.tray,
        "status": "sorting_recorded",
        "sorted_at": inspection["sorted_at"]
    }


# ============================================================
# 18. DASHBOARD STATISTICS
# GET /stats
# ============================================================

@app.get("/stats")
def get_stats():

    completed = [
        item for item in list(inspections.values())
        if item["status"] == "done"
    ]

    decision_counts = {"PASS": 0, "FAIL": 0, "REVIEW": 0}

    defects_by_class = {name: 0 for name in DEFECT_CLASSES}

    # Boards have different region counts: list regions 1..N for the
    # largest N among inspected boards.
    max_regions = max(
        (item["total_regions"] for item in completed),
        default=0
    )

    defects_by_region = {
        str(number): 0 for number in range(1, max_regions + 1)
    }

    for inspection in completed:

        decision_counts[inspection["decision"]] += 1

        for defect in inspection["defects"]:

            defects_by_class[defect["class"]] += 1

            region_key = str(defect["region_no"])

            defects_by_region[region_key] = (
                defects_by_region.get(region_key, 0) + 1
            )

    inspection_times = [
        item["timings"]["total_inspection_ms"]
        for item in completed
    ]

    average_time = (
        round(sum(inspection_times) / len(inspection_times), 2)
        if inspection_times
        else 0
    )

    return {
        "total_inspections": len(completed),
        "pass_count": decision_counts["PASS"],
        "fail_count": decision_counts["FAIL"],
        "review_count": decision_counts["REVIEW"],
        "defects_by_class": defects_by_class,
        "defects_by_region": defects_by_region,
        "average_inspection_time_ms": average_time
    }
