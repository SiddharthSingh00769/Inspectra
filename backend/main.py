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

from inspection.defect_detection import DetectionSettings  # noqa: E402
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


def board_plan(board: dict) -> ScanPlan:
    """The scan plan stored with a registered board."""

    return board["plan"]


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

BoardId = Field(
    min_length=1,
    max_length=64,
    pattern=r"^[A-Za-z0-9_-]+$"
)


class BoardCreate(BaseModel):

    board_id: str = BoardId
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

    with STATE_LOCK:

        if board.board_id in boards:

            raise HTTPException(
                status_code=409,
                detail="Board already registered"
            )

        boards[board.board_id] = {
            "board_id": board.board_id,
            "board_name": board.board_name,
            "width_mm": board.width_mm,
            "height_mm": board.height_mm,
            "plan": plan,
            "reference_regions": board.reference_regions,
            "references": {},
            "status": "registered",
            "created_at": current_time()
        }

    return {
        "message": "Board registered successfully",
        "board_id": board.board_id,
        "status": "registered",
        "total_regions": plan.total_regions,
        "scan_plan": plan.to_dict()
    }


# ============================================================
# 9. GET REGISTERED PCBS
# GET /boards, GET /boards/{id}, GET /boards/{id}/scan-plan
# ============================================================

def board_response(board: dict) -> dict:

    plan = board_plan(board)

    return {
        "board_id": board["board_id"],
        "board_name": board["board_name"],
        "width_mm": board["width_mm"],
        "height_mm": board["height_mm"],
        "total_regions": plan.total_regions,
        "reference_regions": board["reference_regions"],
        "status": board["status"],
        "created_at": board["created_at"],
        "scan_plan": plan.to_dict()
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

    return board_plan(get_board_or_404(board_id)).to_dict()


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

    contents, extension = await read_and_validate_image(file)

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

    storage_key = f"references/{board_id}/{image_name}"

    reference = {
        "board_id": board_id,
        **geometry,
        "s3_key": storage_key
    }

    with STATE_LOCK:

        board["references"][region_no] = reference

        board["reference_regions"] = [
            board["references"][number]["s3_key"]
            for number in sorted(board["references"])
        ]

    return {
        **reference,
        "image_url": file_url(storage_key),
        "status": "uploaded"
    }


# ============================================================
# 11. CREATE A NEW INSPECTION
# POST /inspections
# ============================================================

@app.post("/inspections", status_code=201)
def create_inspection(request: InspectionCreate):

    board = get_board_or_404(request.board_id)

    plan = board_plan(board)

    inspection_id = generate_inspection_id()

    inspection_data = {
        "inspection_id": inspection_id,
        "board_id": request.board_id,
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
        inspections[inspection_id] = inspection_data

    return {
        "inspection_id": inspection_id,
        "board_id": request.board_id,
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
