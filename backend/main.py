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
import os
import random
import threading
import time as time_module

import yaml


logger = logging.getLogger("inspectra")


# ============================================================
# 1. MACHINE CONFIGURATION (config/machine.yaml)
# ============================================================

PROJECT_ROOT = Path(__file__).resolve().parent.parent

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

TOTAL_REGIONS = int(
    CONFIG.get("camera", {}).get("total_regions", 4)
)

REGION_NUMBERS = list(range(1, TOTAL_REGIONS + 1))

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


def validate_region_fields(region_no: int, overlap: float):

    if region_no not in REGION_NUMBERS:

        raise HTTPException(
            status_code=400,
            detail=f"Region number must be between 1 and {TOTAL_REGIONS}"
        )

    if overlap < 0 or overlap >= 1:

        raise HTTPException(
            status_code=400,
            detail="Overlap must be between 0 and 1"
        )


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
    # (upload later via POST /boards/{id}/references) or one per region.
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
    bbox: list[float] = Field(min_length=4, max_length=4)
    confidence: float = Field(ge=0, le=1)
    source: Literal["AI", "CV"]
    region_no: int


# ============================================================
# 7. HOME AND HEALTH ENDPOINTS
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


# ============================================================
# 8. REGISTER A NEW PCB
# POST /boards
# ============================================================

@app.post("/boards", status_code=201)
def create_board(board: BoardCreate):

    if board.reference_regions and len(board.reference_regions) != TOTAL_REGIONS:

        raise HTTPException(
            status_code=400,
            detail=f"reference_regions must contain {TOTAL_REGIONS} entries"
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
            "reference_regions": board.reference_regions,
            "references": {},
            "status": "registered",
            "created_at": current_time()
        }

    return {
        "message": "Board registered successfully",
        "board_id": board.board_id,
        "status": "registered"
    }


# ============================================================
# 9. GET ALL REGISTERED PCBS
# GET /boards
# ============================================================

def board_response(board: dict) -> dict:

    return {
        "board_id": board["board_id"],
        "board_name": board["board_name"],
        "width_mm": board["width_mm"],
        "height_mm": board["height_mm"],
        "reference_regions": board["reference_regions"],
        "status": board["status"],
        "created_at": board["created_at"]
    }


@app.get("/boards")
def get_boards():

    return {
        "boards": [board_response(board) for board in boards.values()],
        "total": len(boards)
    }


# ============================================================
# 10. UPLOAD GOLDEN-REFERENCE REGION IMAGE
# POST /boards/{board_id}/references
# ============================================================

@app.post("/boards/{board_id}/references", status_code=201)
async def upload_reference(

    board_id: str,

    region_no: int = Form(...),

    scan_x_mm: float = Form(...),

    overlap: float = Form(...),

    file: UploadFile = File(...)

):

    board = get_board_or_404(board_id)

    validate_region_fields(region_no, overlap)

    contents, extension = await read_and_validate_image(file)

    image_name = save_region_file(
        STORAGE_ROOT / "references" / board_id,
        region_no,
        extension,
        contents
    )

    storage_key = f"references/{board_id}/{image_name}"

    reference = {
        "board_id": board_id,
        "region_no": region_no,
        "s3_key": storage_key,
        "scan_x_mm": scan_x_mm,
        "overlap": overlap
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

    get_board_or_404(request.board_id)

    inspection_id = generate_inspection_id()

    inspection_data = {
        "inspection_id": inspection_id,
        "board_id": request.board_id,
        "status": "receiving",
        "regions_received": 0,
        "total_regions": TOTAL_REGIONS,
        "regions": {},
        "decision": None,
        "defects": [],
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
        "total_regions": TOTAL_REGIONS,
        "created_at": inspection_data["created_at"]
    }


# ============================================================
# 12. UPLOAD CAMERA REGION IMAGE
# POST /inspections/{id}/regions
# ============================================================

@app.post("/inspections/{inspection_id}/regions")
async def upload_region(

    inspection_id: str,

    region_no: int = Form(...),

    scan_x_mm: float = Form(...),

    overlap: float = Form(...),

    file: UploadFile = File(...)

):

    upload_start = time_module.perf_counter()

    inspection = get_inspection_or_404(inspection_id)

    if inspection["status"] != "receiving":

        raise HTTPException(
            status_code=409,
            detail="Inspection is no longer accepting images"
        )

    validate_region_fields(region_no, overlap)

    contents, extension = await read_and_validate_image(file)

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
        "region_no": region_no,
        "scan_x_mm": scan_x_mm,
        "overlap": overlap,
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
        "region_no": region_no,
        "scan_x_mm": scan_x_mm,
        "overlap": overlap,
        "s3_key": storage_key,
        "status": "uploaded",
        "regions_received": regions_received,
        "total_regions": TOTAL_REGIONS
    }


# ============================================================
# 13. TEMPORARY MOCK INSPECTION LOGIC
# ============================================================

# Separate RNG so a configured seed gives reproducible results.
mock_rng = random.Random(MOCK_SEED)


def mock_cv_inspect(region_images: list, board: dict) -> list:
    """
    TEMPORARY MOCK. Replace with M3 OpenCV comparison of each
    region image against the board's golden-reference image.
    Must return a list of Defect dicts with source "CV".
    """

    return []


def mock_ai_inspect(region_images: list) -> dict:
    """
    TEMPORARY MOCK. Replace with M2 YOLO inference.
    Must return {"defects": [...], "model_version": str}.
    """

    outcome = MOCK_DECISION or mock_rng.choice(["PASS", "FAIL", "REVIEW"])

    defects = []

    if outcome == "FAIL":

        defects.append({
            "class": "open",
            "bbox": [120, 240, 180, 300],
            "confidence": 0.92,
            "source": "AI",
            "region_no": 1
        })

    elif outcome == "REVIEW":

        defects.append({
            "class": "short",
            "bbox": [300, 420, 360, 480],
            "confidence": 0.45,
            "source": "AI",
            "region_no": 2
        })

    return {
        "defects": defects,
        "model_version": "stub-v1"
    }


def decide(defects: list) -> str:
    """
    Combines CV and AI detections into PASS / FAIL / REVIEW.
    Placeholder rule until M2 delivers the final decision logic.
    """

    if not defects:
        return "PASS"

    if any(defect["confidence"] >= FAIL_CONFIDENCE for defect in defects):
        return "FAIL"

    return "REVIEW"


def validate_defects(defects: list) -> list:

    return [
        Defect.model_validate(defect).model_dump(by_alias=True)
        for defect in defects
    ]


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
        for region_no in REGION_NUMBERS
    ]

    try:

        total_start = time_module.perf_counter()

        cv_start = time_module.perf_counter()
        cv_defects = mock_cv_inspect(region_images, board)
        cv_ms = int((time_module.perf_counter() - cv_start) * 1000)

        ai_start = time_module.perf_counter()
        ai_result = mock_ai_inspect(region_images)
        ai_ms = int((time_module.perf_counter() - ai_start) * 1000)

        defects = validate_defects(cv_defects + ai_result["defects"])

        for defect in defects:
            if defect["region_no"] not in REGION_NUMBERS:
                raise ValueError(f"Invalid defect region: {defect['region_no']}")

        decision = decide(defects)

        total_ms = int((time_module.perf_counter() - total_start) * 1000)

    except Exception as exc:

        logger.exception("Inspection %s failed", inspection_id)

        with STATE_LOCK:
            inspection["status"] = "error"
            inspection["error"] = str(exc)

        return

    upload_ms = sum(region["upload_ms"] for region in region_images)

    with STATE_LOCK:

        inspection["decision"] = decision
        inspection["defects"] = defects
        inspection["model_version"] = ai_result["model_version"]
        inspection["timings"] = {
            "upload_ms": upload_ms,
            "cv_inspection_ms": cv_ms,
            "ai_inspection_ms": ai_ms,
            "total_inspection_ms": total_ms
        }
        # Annotated images will be added when M3 integrates OpenCV.
        inspection["annotated_images"] = []
        inspection["error"] = None
        inspection["status"] = "done"
        inspection["completed_at"] = current_time()


@app.post("/inspections/{inspection_id}/run", status_code=202)
def run_inspection(inspection_id: str, background_tasks: BackgroundTasks):

    with STATE_LOCK:

        inspection = get_inspection_or_404(inspection_id)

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

        if inspection["regions_received"] != TOTAL_REGIONS:

            raise HTTPException(
                status_code=400,
                detail=f"All {TOTAL_REGIONS} camera-region images must be uploaded first"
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
        "total_regions": TOTAL_REGIONS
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
            "scan_x_mm": region["scan_x_mm"],
            "overlap": region["overlap"],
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
        "timings": inspection["timings"],
        "model_version": inspection["model_version"],
        "annotated_images": inspection["annotated_images"],
        "annotated_image_urls": [
            file_url(key) for key in inspection["annotated_images"]
        ],
        "regions": regions,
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

    defects_by_region = {str(number): 0 for number in REGION_NUMBERS}

    for inspection in completed:

        decision_counts[inspection["decision"]] += 1

        for defect in inspection["defects"]:

            defects_by_class[defect["class"]] += 1

            defects_by_region[str(defect["region_no"])] += 1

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
