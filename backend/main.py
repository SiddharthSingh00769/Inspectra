from fastapi import (
    BackgroundTasks,
    Depends,
    FastAPI,
    File,
    Form,
    HTTPException,
    Query,
    Request,
    UploadFile
)
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, Response, StreamingResponse
from backend.inspection_report import inspection_pdf
from starlette.concurrency import run_in_threadpool
from dataclasses import replace
from pydantic import BaseModel, ConfigDict, Field
from typing import Literal, Optional
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4
import base64
import asyncio
import hashlib
import json
import logging
import math
import os
import re
from collections import deque
from contextlib import contextmanager
import struct
import sys
import threading
import time as time_module

import cv2
import numpy as np
import yaml
from backend.aws import dynamodb_client, s3_client
from backend.aws.dynamodb_client import AlreadyExists
from backend.aws.s3_client import upload_file
from backend.services import persistence
from backend.services import iot_mqtt
from backend.services.inspection_notifications import notifications


logger = logging.getLogger("inspectra")


# ============================================================
# 1. MACHINE CONFIGURATION (config/machine.yaml)
# ============================================================

PROJECT_ROOT = Path(__file__).resolve().parent.parent

# The shared scan planner and CV pipeline live in inspection/ at the
# project root, so it must be importable before they are imported.
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from backend.whole_board_cv import locate_photo, inspect_photo_grid  # noqa: E402
from backend.lab_refinement import background_hint  # noqa: E402
from backend.lab_tiles import comparison_scale  # noqa: E402
from inspection.board_boundary import BoundaryEstimate  # noqa: E402
from inspection.calibration import CalibrationError, load_calibration  # noqa: E402
from inspection.board_identifier import (  # noqa: E402
    DesignProfile,
    IdentificationSettings,
    identify,
    profile_from_references,
    score_candidate,
)
from inspection.golden_reference import (  # noqa: E402
    PROVISIONAL_LONG_SIDE_MM,
    GoldenAnalysis,
    GoldenImageError,
    resize_board,
    board_at,
)
from inspection.defect_detection import DetectionSettings  # noqa: E402
from inspection.overview_scanner import (  # noqa: E402
    SWEEP_STATUSES,
    OverviewSettings,
    assess_sweep,
    build_overview,
    plan_overview,
)
from inspection.inspection import inspect_regions  # noqa: E402
from inspection.onnx_detector import detect_board, load_detector  # noqa: E402
from inspection.stitch import stitch_regions  # noqa: E402
from inspection.preprocess import apply_transform, resize_to_px_per_mm  # noqa: E402
from inspection.scan_plan import (  # noqa: E402
    CameraConfig,
    ScanPlan,
    ScanRegion,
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
    CONFIG.get("decision", {}).get("fail_confidence", 0.65)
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

AI_SETTINGS = CONFIG.get("ai", {})
AI_MODEL_PATH = os.environ.get("INSPECTRA_ONNX_MODEL_PATH", str(PROJECT_ROOT / "models" / "best.onnx"))

# Canonical defect class names. All modules must use these.
DEFECT_CLASSES = (
    "open",
    "short",
    "mousebite",
    "spur",
    "spurious_copper",
    "missing_hole",
    "pin_hole"
)

DefectClass = Literal[
    "open",
    "short",
    "mousebite",
    "spur",
    "spurious_copper",
    "missing_hole",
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
# Local development origins, always allowed.
LOCAL_ORIGINS = ["http://localhost:3000", "http://127.0.0.1:3000"]

# The deployed dashboard's origin(s), from the environment, e.g. on Render:
#   INSPECTRA_CORS_ORIGINS=https://inspectra.vercel.app
# (comma-separated, scheme + host, no path or trailing slash). Optional
# INSPECTRA_CORS_ORIGIN_REGEX also allows matching origins, e.g. the
# project's Vercel preview deployments:
#   ^https://inspectra-[a-z0-9-]+-myteam\.vercel\.app$
# A wildcard "*" is refused: credentials are allowed.
CORS_ORIGINS = LOCAL_ORIGINS + [
    origin.strip().rstrip("/")
    for origin in os.environ.get("INSPECTRA_CORS_ORIGINS", "").split(",")
    if origin.strip()
]
CORS_ORIGIN_REGEX = os.environ.get("INSPECTRA_CORS_ORIGIN_REGEX", "").strip() or None

if "*" in CORS_ORIGINS:
    raise ValueError("INSPECTRA_CORS_ORIGINS must list origins, not '*'")

app.add_middleware(
    CORSMiddleware,
    allow_origins=CORS_ORIGINS,
    allow_origin_regex=CORS_ORIGIN_REGEX,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"]
)

logger.info("CORS origins: %s; regex: %s", CORS_ORIGINS, CORS_ORIGIN_REGEX)


# ============================================================
# 3. FILE STORAGE (S3, with a local cache)
# ============================================================

# Every file is stored in S3 under its storage key:
#   boards/{board_id}/golden/          golden image, straightened board
#   boards/{board_id}/references/      one golden reference per region
#   inspections/{id}/regions/          the camera's region images
#   inspections/{id}/annotated/        annotated results
#   inspections/{id}/*_log.csv         machine-node logs
#   identifications/{id}/              overview frames, photos
# STORAGE_ROOT holds a copy of each file under the same key. It is only a
# cache: a file missing there is downloaded from S3 when needed.
STORAGE_ROOT = Path(
    os.environ.get(
        "INSPECTRA_STORAGE_DIR",
        PROJECT_ROOT / "storage"
    )
)

STORAGE_ROOT.mkdir(parents=True, exist_ok=True)

FILES_URL_PREFIX = "/files"

# Top-level folders a storage key may start with.
STORAGE_PREFIXES = ("boards", "inspections", "identifications")


# ============================================================
# 4. RECORDS: DynamoDB, cached in memory
# ============================================================

# DynamoDB (services/persistence.py) is the source of truth: Boards,
# Inspections and InspectraIdentifications. These dictionaries are a
# cache of the records, rebuilt from DynamoDB at startup
# (recover_state); every change is written through to DynamoDB.

boards = {}

inspections = {}

# Overview sweeps of unknown boards and what they were identified as.
identifications = {}

# Guards inspection status transitions (upload / run / sort),
# since sync endpoints and background tasks run in a thread pool.
# Reentrant: records are copied for DynamoDB under it.
STATE_LOCK = threading.RLock()

# Let normal requests run concurrently, but never remove reference files
# during identification, registration or the start/retry of an inspection.
_board_users = 0
_deleting_board = False


def board_access():
    global _board_users
    with STATE_LOCK:
        if _deleting_board:
            raise HTTPException(409, "PCB deletion in progress. Please retry shortly.")
        _board_users += 1
    try:
        yield
    finally:
        with STATE_LOCK:
            _board_users -= 1


@contextmanager
def exclusive_board_access():
    global _deleting_board
    with STATE_LOCK:
        if _deleting_board or _board_users:
            raise HTTPException(409, "A board operation is in progress. Please retry shortly.")
        _deleting_board = True
    try:
        yield
    finally:
        with STATE_LOCK:
            _deleting_board = False

persistence.configure(STATE_LOCK)

# Whether the records were loaded from DynamoDB (GET /health).
STORAGE_STATUS = {"loaded": False, "error": None, "recovery": None}


# ============================================================
# 5. COMMON HELPER FUNCTIONS
# ============================================================

def current_time() -> str:
    """UTC timestamp in the contract format: 2026-12-04T10:00:00Z."""

    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

def stitched_image_key(inspection_id: str) -> str:
    return f"inspections/{inspection_id}/annotated_stitched.png"


def upload_stitched_image(inspection: dict) -> dict:
    """
    Stitches the inspection's annotated region images (aligned to the
    golden references, at canonical px/mm, placed at their planned
    positions) into one board image, saves it as
    inspections/{id}/annotated_stitched.png and uploads it to S3: the
    only file of an inspection that goes to S3. Runs when an inspection
    completes; a retry reuses the saved image. Never raises: the result
    does not depend on it. The outcome is kept on the inspection
    ("stitched_image").
    """

    inspection_id = inspection["inspection_id"]
    update_live_photo(inspection.get("_live_token"), "uploading", decision=inspection.get("decision"), error=None)
    key = stitched_image_key(inspection_id)
    path = STORAGE_ROOT / key
    previous = inspection.get("stitched_image") or {}
    waiting_for_verdict = bool(inspection.get("_live_token") and iot_mqtt.link.enabled and not previous)

    record = {
        "status": "failed",
        "content": "annotated",
        "s3_key": key,
        "s3_uri": None,
        "image_url": None,
        # Stitching quality: "ok", "low_quality" (a joint placed from camera
        # positions only) or "failed" (frames overlap too little).
        "stitching_status": previous.get("stitching_status"),
        "width_px": previous.get("width_px"),
        "height_px": previous.get("height_px"),
        "error": None,
        "attempted_at": current_time(),
    }

    try:
        if not path.is_file():
            # The annotated regions (local copies), in plan order.
            regions = [
                inspection["regions"][region_no]
                for region_no in inspection["plan"].region_numbers()
            ]
            result = stitch_regions(
                images=[load_stored_image(key) for key in inspection["annotated_images"]],
                scan_x_mm=[region["planned_x_mm"] for region in regions],
                px_per_mm=[CAMERA.canonical_px_per_mm] * len(regions),
                canonical_px_per_mm=CAMERA.canonical_px_per_mm,
                # Already aligned to the references at the plan.
                refine=False,
            )
            ok, encoded = cv2.imencode(".png", result.image)
            if not ok:
                raise ValueError("Could not encode the stitched image")
            record["stitching_status"] = result.status
            record["height_px"], record["width_px"] = result.image.shape[:2]
            stored = store_file(key, encoded.tobytes(), required=False)
        else:
            if inspection.get("comparison_mode") == "whole_board":
                dimensions = image_dimensions(path.read_bytes())
                if dimensions:
                    record["width_px"], record["height_px"] = dimensions
                record["stitching_status"] = "ok"
            stored = False

        if not stored:
            # The saved PNG: upload it (raises unless S3 accepted it).
            if waiting_for_verdict:
                # Leave time for the verdict within the station's 60 s wait.
                # Maintenance retries use the normal, longer S3 policy.
                upload_file(str(path), key, live=True)
            else:
                upload_file(str(path), key)

        record["image_url"] = file_url(key)
        record["s3_uri"] = f"s3://{s3_client.BUCKET_NAME}/{key}"
        record["status"] = "uploaded"

    except Exception as exc:  # noqa: BLE001 - reported, never fatal
        logger.exception("Stitched image of %s not uploaded", inspection_id)
        record["error"] = str(exc)
        if path.is_file():
            record["image_url"] = file_url(key)

    with STATE_LOCK:
        inspection["stitched_image"] = record

    saved = save_record("inspection", inspection)

    if record["status"] == "uploaded":
        update_live_photo(inspection.get("_live_token"), "done", decision=inspection.get("decision"), error=None)
    else:
        update_live_photo(inspection.get("_live_token"), "upload_failed",
                          decision=inspection.get("decision"), error=record.get("error"))

    # When the station is waiting, leave the extra DynamoDB and S3 reads
    # for the existing maintenance pass in retry_pending_work().
    if record["status"] == "uploaded" and saved and not waiting_for_verdict:
        cleanup_uploaded_inspection_input(inspection)

    return record

def save_record(kind: str, record: dict, strict: bool = False) -> bool:
    """
    Writes a changed board / inspection / identification to DynamoDB.
    Call it after the change, outside STATE_LOCK (it takes the lock only
    to copy the record, not for the network call). A failure is retried
    later (persistence.flush_dirty); strict=True also answers 503.
    """

    try:
        return persistence.save(kind, record, strict=strict)
    except persistence.PersistenceError as exc:
        raise HTTPException(
            status_code=503,
            detail=f"The {kind} could not be saved to DynamoDB; try again: {exc}",
        )


def create_record(kind: str, record: dict) -> None:
    """Stores a new record (never replacing one): 409 if its ID exists,
    503 if DynamoDB failed. Nothing is cached unless this succeeds."""

    try:
        persistence.create(kind, record)
    except AlreadyExists:
        raise HTTPException(status_code=409, detail=f"{kind.capitalize()} already exists")
    except persistence.PersistenceError as exc:
        raise HTTPException(
            status_code=503,
            detail=f"The {kind} could not be saved to DynamoDB; try again: {exc}",
        )


def local_path(storage_key: str) -> Path:
    """Where the cached copy of a storage key lives; refuses keys that
    would leave STORAGE_ROOT."""

    parts = Path(storage_key).parts

    if not parts or parts[0] not in STORAGE_PREFIXES or ".." in parts:
        raise FileNotFoundError(f"Not a storage key: {storage_key}")

    path = (STORAGE_ROOT / storage_key).resolve()

    if STORAGE_ROOT.resolve() not in path.parents:
        raise FileNotFoundError(f"Not a storage key: {storage_key}")

    return path


def goes_to_s3(storage_key: str) -> bool:
    """Only the golden references of registered boards and each
    inspection's annotated stitched image are stored in S3; the rest
    (photos, region images, per-region annotated images, overview
    frames) is kept on this machine only."""

    return storage_key.startswith("boards/") or storage_key.endswith("/annotated_stitched.png")


def store_file(storage_key: str, data: bytes, required: bool = True) -> bool:
    """
    Stores a file locally and, if it goes to S3 (goes_to_s3), in S3.
    required: a failed upload answers 503, nothing is recorded and the
    caller may send it again. Otherwise a failure returns False; the
    caller keeps the key in its record's pending_files and
    upload_pending_files sends it later.
    """

    path = local_path(storage_key)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)

    if not goes_to_s3(storage_key):
        return True

    try:
        upload_file(str(path), storage_key)
        return True
    except Exception as exc:  # noqa: BLE001 - reported below
        logger.error("Upload of %s to S3 failed: %s", storage_key, exc)
        if required:
            raise HTTPException(
                status_code=503,
                detail=f"Could not store {storage_key} in S3; send it again: {exc}",
            )
        return False


ANNOTATED_CACHE_TTL_S = 24 * 60 * 60
ANNOTATED_CACHE_SWEEP_INTERVAL_S = 60 * 60
_annotated_cache_lock = threading.Lock()
_golden_cache_locks = [threading.Lock() for _ in range(16)]
_verified_golden = {}


def golden_file(board: dict) -> Path:
    """Verify each registration's local copy once, including after a restart.

    A deleted PCB ID can be reused with exactly the same S3 key. Neither a
    matching path nor a matching image size proves this is the right design.
    """
    golden = board["golden"]
    key = golden["board_key"]
    path = local_path(key)
    version = (board["created_at"], board.get("record_version"), board["width_mm"],
               board["height_mm"], golden.get("analysis"))

    def stamp():
        stat = path.stat()
        return stat.st_mtime_ns, stat.st_size

    # Concurrent first reads of the same key share one refresh.
    with _golden_cache_locks[hash(path) % len(_golden_cache_locks)]:
        if path.is_file() and _verified_golden.get(path) == (version, stamp()):
            return path

        temporary = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
        try:
            # Single-part S3 objects commonly have an MD5 ETag. Opaque or
            # multipart tags simply trigger a fresh download on first use.
            client = s3_client.client()
            metadata = client.head_object(Bucket=s3_client.BUCKET_NAME, Key=key)
            etag = metadata["ETag"].strip('"')
            if (not path.is_file() or path.stat().st_size != metadata["ContentLength"]
                    or hashlib.md5(path.read_bytes(), usedforsecurity=False).hexdigest() != etag):
                # Pin the read to the object checked above. A concurrent
                # re-registration must not silently swap in another image.
                obj = client.get_object(Bucket=s3_client.BUCKET_NAME, Key=key, IfMatch=metadata["ETag"])
                with obj["Body"] as body:
                    data = body.read()
                if (len(data) != metadata["ContentLength"] or
                        cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR) is None):
                    raise ValueError("Invalid golden image in S3")
                path.parent.mkdir(parents=True, exist_ok=True)
                temporary.write_bytes(data)
                temporary.replace(path)
            _verified_golden[path] = (version, stamp())
            return path
        except Exception as exc:
            logger.warning("Could not verify golden image %s: %s", key, exc)
            raise HTTPException(status_code=503, detail=(
                f"Could not verify the golden image for {board['board_id']} in S3. Retry the photo."
            )) from exc
        finally:
            temporary.unlink(missing_ok=True)


def cached_file(storage_key: str) -> Path:
    """The local copy of a stored file, downloaded from S3 if missing.
    FileNotFoundError when it is in neither."""

    path = local_path(storage_key)

    with _annotated_cache_lock:
        if path.is_file():
            if storage_key.endswith("/annotated_stitched.png"):
                try:
                    os.utime(path, None)
                except OSError as exc:
                    logger.warning("Could not refresh image cache timestamp: %s", exc)
            return path

    try:
        s3_client.download_file(storage_key, str(path))
    except Exception as exc:  # noqa: BLE001 - S3 down or object missing
        raise FileNotFoundError(f"{storage_key} is not stored: {exc}") from exc

    return path


def cleanup_uploaded_inspection_input(inspection: dict) -> bool:
    """Remove this new whole-board input only after the final S3 image exists."""
    if not inspection.get("discard_input_image") or inspection.get("comparison_mode") != "whole_board":
        return False
    inspection_id = inspection["inspection_id"]
    expected_key = f"inspections/{inspection_id}/regions/region_1.png"
    region = (inspection.get("regions") or {}).get(1) or {}
    if region.get("s3_key") != expected_key:
        return False
    try:
        path = local_path(expected_key)
        if path.is_symlink() or not path.is_file():
            return False
        cloud = persistence.cloud_inspection(inspection_id)
        image = (cloud or {}).get("stitched_image") or {}
        key = stitched_image_key(inspection_id)
        if image.get("status") != "uploaded" or image.get("s3_key") != key:
            return False
        head = s3_client.client().head_object(Bucket=s3_client.BUCKET_NAME, Key=key)
        if head.get("ContentLength", 0) <= 0:
            return False
        path.unlink()
        return True
    except Exception as exc:  # noqa: BLE001 - keep inputs when storage cannot be verified
        logger.warning("Could not safely remove temporary input for %s: %s", inspection_id, exc)
        return False


def cleanup_annotated_image_cache(now: Optional[float] = None) -> int:
    """Expire idle final-image copies only after verifying the durable S3 copy."""
    cutoff = (time_module.time() if now is None else now) - ANNOTATED_CACHE_TTL_S
    root = STORAGE_ROOT / "inspections"
    if not root.is_dir() or root.is_symlink():
        return 0

    removed = 0
    for folder in root.iterdir():
        if folder.is_symlink() or not folder.is_dir():
            continue
        path = folder / "annotated_stitched.png"
        try:
            if path.is_symlink() or not path.is_file():
                continue
            before = path.stat()
            if before.st_mtime > cutoff:
                continue
            key = stitched_image_key(folder.name)
            # A failure or pending DynamoDB write must never discard the
            # only local image, even if an older object exists in S3.
            record = persistence.cloud_inspection(folder.name)
            image = (record or {}).get("stitched_image") or {}
            if image.get("status") != "uploaded" or image.get("s3_key") != key:
                continue
            head = s3_client.client().head_object(Bucket=s3_client.BUCKET_NAME, Key=key)
            if head.get("ContentLength") != before.st_size:
                continue
            with _annotated_cache_lock:
                if path.is_symlink():
                    continue
                after = path.stat()
                if (after.st_mtime_ns, after.st_size) != (before.st_mtime_ns, before.st_size):
                    continue
                path.unlink()
                removed += 1
        except FileNotFoundError:
            continue
        except Exception as exc:  # noqa: BLE001 - retain the copy if verification fails
            logger.warning("Could not verify cached image %s; keeping it: %s", folder.name, exc)
    return removed


def upload_pending_files(kind: str, record: dict) -> int:
    """Uploads the record's files whose upload failed earlier (from the
    local copy); returns how many are still pending."""

    pending = list(record.get("pending_files") or [])

    if not pending:
        return 0

    remaining = []

    for key in pending:
        if not goes_to_s3(key):
            # Kept locally only now.
            continue
        try:
            upload_file(str(local_path(key)), key)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Upload of %s still failing: %s", key, exc)
            remaining.append(key)

    with STATE_LOCK:
        record["pending_files"] = remaining

    save_record(kind, record)

    return len(remaining)


def generate_inspection_id() -> str:
    return f"INS-{uuid4().hex[:8].upper()}"


# IDs found taken in DynamoDB by records this process could not read.
TAKEN_BOARD_IDS = set()


def generate_board_id() -> str:
    """Next free PCB-NNNN. Call with STATE_LOCK held."""

    number = len(boards) + 1

    while f"PCB-{number:04d}" in boards or f"PCB-{number:04d}" in TAKEN_BOARD_IDS:
        number += 1

    return f"PCB-{number:04d}"


def file_url(storage_key: str) -> str:
    return f"{FILES_URL_PREFIX}/{storage_key}"


def load_stored_image(storage_key: str) -> np.ndarray:
    """
    Loads an image from local storage and returns an OpenCV image.
    """

    # From the local cache, or S3 after a restart on a clean machine.
    image_path = cached_file(storage_key)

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


def cached_record(kind: str, cache: dict, record_id: str) -> Optional[dict]:
    """A record from the cache, or from DynamoDB (then cached): another
    process may have stored it since this one loaded its cache."""

    record = cache.get(record_id)

    if record is None:
        record = persistence.fetch(kind, record_id)
        if record is not None:
            with STATE_LOCK:
                record = cache.setdefault(record_id, record)

    return record


def get_inspection_or_404(inspection_id: str) -> dict:

    inspection = cached_record("inspection", inspections, inspection_id)

    if inspection is None:
        raise HTTPException(
            status_code=404,
            detail="Inspection not found"
        )

    return inspection


def get_board_or_404(board_id: str) -> dict:

    board = cached_record("board", boards, board_id)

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
    """The scan plan stored with a registered board. Every design is
    registered with its width and height in mm, so it always has one."""

    return board["plan"]


def whole_board_plan(width: float, height: float) -> ScanPlan:
    """One virtual image spanning the complete board, independent of camera travel."""
    region = ScanRegion(
        region_no=1, x_mm=0, width_mm=width, overlap_with_previous=0,
        min_width_px=math.ceil(width * CAMERA.min_px_per_mm),
        min_height_px=math.ceil(height * CAMERA.min_px_per_mm),
        canonical_width_px=round(width * CAMERA.canonical_px_per_mm),
        canonical_height_px=round(height * CAMERA.canonical_px_per_mm),
    )
    return ScanPlan(width, height, 1, 0, 0, CAMERA, (region,))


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
    uploaded: Optional[dict] = None, *, photo_grid=False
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

    if not photo_grid and (width_px < region.min_width_px or height_px < region.min_height_px):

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
    folder_key: str,
    region_no: int,
    extension: str,
    contents: bytes
) -> str:
    """
    Stores region_<n><ext> under folder_key in S3 (and the local cache)
    and returns its storage key; 503 if S3 refuses it. A local copy of an
    earlier upload with another extension is removed (its S3 object is
    left: S3 data is never deleted, and no record points to it).
    """

    image_name = f"region_{region_no}{extension}"
    storage_key = f"{folder_key}/{image_name}"

    folder = local_path(storage_key).parent
    if folder.is_dir():
        for old_file in folder.glob(f"region_{region_no}.*"):
            if old_file.name != image_name:
                old_file.unlink(missing_ok=True)

    store_file(storage_key, contents)

    return storage_key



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


class SweepReport(BaseModel):
    """The machine's verdict on its overview sweep (OverviewScan)."""

    status: Literal[SWEEP_STATUSES]
    reason: Optional[str] = Field(default=None, max_length=1000)
    # Sweeps made for this board, including the reported one.
    attempts: int = Field(default=1, ge=1, le=10)


class IdentificationRun(BaseModel):

    # Optional: the backend checks the frames itself either way.
    sweep: Optional[SweepReport] = None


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
    # at the comparison scale, which can vary between whole-board photos.
    bbox_px: list[float] = Field(min_length=4, max_length=4)

    # [x1, y1, x2, y2] on the board in mm.
    bbox_mm: list[float] = Field(min_length=4, max_length=4)

    area_px: float = Field(ge=0)
    mean_difference: float = Field(ge=0, le=255)

    # mean_difference / 255: difference strength, not an AI confidence.
    confidence: float = Field(ge=0, le=1)

    region_no: int = Field(ge=1)
    source: Literal["CV"] = "CV"

    # Difference regions within cv.group_distance_mm joined into this
    # candidate (the fragments of one scratch or burn).
    fragments: int = Field(default=1, ge=1)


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


@app.get("/iot/status")
def iot_status():
    """AWS IoT Core MQTT link: enabled, connected, counts, last error."""
    return iot_mqtt.link.status()


@app.get("/iot/messages")
def iot_messages(inspection_id: Optional[str] = Query(default=None)):
    """Messages received back from AWS IoT Core (newest last), for one
    inspection when inspection_id is given."""
    return {
        "enabled": iot_mqtt.link.enabled,
        "messages": iot_mqtt.link.messages(inspection_id),
    }


@app.get("/health")
def health():

    return {
        "status": "healthy",
        "service": "Inspectra API",
        # Records loaded from DynamoDB at startup, and changes not yet
        # saved there (retried in the background).
        "storage": {
            "records_loaded": STORAGE_STATUS["loaded"],
            "error": STORAGE_STATUS["error"],
            "unsaved_changes": persistence.dirty_count(),
            # Kinds kept in memory only, with why (e.g. identifications
            # while their DynamoDB table does not exist).
            "memory_only": persistence.unavailable(),
            "recovery": STORAGE_STATUS["recovery"],
        },
    }


@app.get("/events/inspections")
async def inspection_events(request: Request):
    """Stream each photo stage, even when notification wakeups coalesce."""
    async def stream():
        subscription = notifications.subscribe()
        try:
            cursor = request.headers.get("last-event-id", "")
            changes = photo_changes(cursor)
            yield ": connected\n\n"
            while not await request.is_disconnected():
                if changes:
                    cursor = changes["cursor"]
                    if changes["reset"]:
                        yield f"id: {cursor}\nevent: photo-reset\ndata: {json.dumps(changes)}\n\n"
                    else:
                        for photo in changes["photos"]:
                            event_id = photo_cursor(photo["sequence"])
                            yield f"id: {event_id}\nevent: photo-stage\ndata: {json.dumps(photo)}\n\n"
                    changes = None
                try:
                    events = await asyncio.wait_for(subscription[1].get(), timeout=20)
                    if "photo-progress-updated" in events:
                        changes = photo_changes(cursor)
                    for event in events:
                        yield f"event: {event}\ndata: changed\n\n"
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"
        finally:
            notifications.unsubscribe(subscription)

    return StreamingResponse(
        stream(), media_type="text/event-stream",
        headers={"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"},
    )


@app.get(FILES_URL_PREFIX + "/{storage_key:path}", dependencies=[Depends(board_access)])
def get_stored_file(storage_key: str):
    """A stored file (image, CSV) by its storage key, from the local
    cache or S3."""

    try:
        if storage_key.startswith("boards/") and storage_key.endswith("/golden/golden_board.png"):
            board = current_designs().get(storage_key.split("/")[1])
            if not board or (board.get("golden") or {}).get("board_key") != storage_key:
                raise HTTPException(status_code=404, detail="Golden reference not found")
            return FileResponse(golden_file(board))
        return FileResponse(cached_file(storage_key))
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="File not found")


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

@app.post("/boards", status_code=201, dependencies=[Depends(board_access)])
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


def add_board(board_id: Optional[str], board_name: str, width_mm: float,
              height_mm: float, plan: ScanPlan, **extra) -> dict:
    """
    Stores a new board (its id assigned when None) and returns it, with
    its physical size and scan plan: no design is stored without them.
    """

    def new_record(board_id: str) -> dict:
        return {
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
            "description": None,
            "status": "registered",
            "created_at": current_time(),
            # Files whose S3 upload is still to be retried.
            "pending_files": [],
            **extra,
        }

    automatic = board_id is None

    # The ID is taken only once DynamoDB has stored the record, and never
    # from an existing one (also one this process has not seen).
    for _ in range(1000):

        with STATE_LOCK:
            if automatic:
                board_id = generate_board_id()
            elif board_id in boards or board_id in TAKEN_BOARD_IDS:
                raise HTTPException(status_code=409, detail="Board ID already in use")
            record = new_record(board_id)

        try:
            persistence.create("board", record)
        except AlreadyExists:
            if not automatic:
                raise HTTPException(status_code=409, detail="Board already registered")
            # Taken by a record not in the cache: cache it, try the next.
            stored = persistence.fetch("board", board_id)
            with STATE_LOCK:
                TAKEN_BOARD_IDS.add(board_id)
                if stored is not None:
                    boards.setdefault(board_id, stored)
            continue
        except persistence.PersistenceError as exc:
            raise HTTPException(
                status_code=503,
                detail=f"The board could not be saved to DynamoDB; try again: {exc}",
            )

        with STATE_LOCK:
            boards[board_id] = record

        return record

    raise HTTPException(status_code=503, detail="No free board ID")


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
        "record_version": board.get("record_version"),
        "description": board.get("description"),
        # The operator's physical size, always known.
        "width_mm": board["width_mm"],
        "height_mm": board["height_mm"],
        "total_regions": plan.total_regions,
        "reference_regions": board["reference_regions"],
        # All golden references in place: the design can be inspected.
        "references_complete": references_complete(board),
        # The design is compared with unknown boards.
        "identifiable": identifiable(board),
        "registered_from": board.get("registered_from", "region_images"),
        "golden": golden_response(golden),
        "status": board["status"],
        # Registration time.
        "created_at": board["created_at"],
        "scan_plan": plan.to_dict()
    }


@app.get("/boards")
def get_boards(
    # Optional paging; total is always the number of all boards.
    limit: Optional[int] = Query(default=None, ge=1, le=1000),
    offset: int = Query(default=0, ge=0),
    source: Literal["cache", "cloud"] = "cache",
):

    if source == "cloud":
        try:
            records = persistence.cloud_boards()
        except RuntimeError as exc:
            logger.exception("Could not read boards from cloud")
            raise HTTPException(status_code=503, detail="Could not read boards from cloud") from exc
    else:
        records = boards

    every = sorted(list(records.values()), key=lambda board: board["created_at"])
    page = every[offset:offset + limit if limit else None]

    return {
        "boards": [board_response(board) for board in page],
        "total": len(every)
    }


@app.get("/boards/{board_id}")
def get_board(board_id: str):

    return board_response(get_board_or_404(board_id))


class DeleteBoard(BaseModel):
    board_name: str = Field(min_length=1)
    created_at: str = Field(min_length=1)
    record_version: int | None
    delete_inspections: Literal[True]


def registration_files(board_id: str):
    """Inventory only files owned by the design, never arbitrary reference URLs."""
    keys, paths = [], []
    root = STORAGE_ROOT.resolve()
    for folder in ("golden", "references", "record"):
        prefix = f"boards/{board_id}/{folder}/"
        directory = root / prefix
        if directory.resolve() != directory:
            raise OSError("Unexpected board cache location")
        if directory.exists():
            for path in directory.iterdir():
                if path.is_symlink() or not path.is_file():
                    raise OSError("Unexpected board cache entry")
                paths.append(path)
        for key in s3_client.list_files(prefix):
            if not key.startswith(prefix):
                raise OSError("Unexpected board object")
            keys.append(key)
    return keys, paths


def inspection_files(identifier: str):
    """Inventory only the validated inspection directory, including region images and records."""
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", identifier):
        raise OSError("Invalid inspection ID")
    prefix = f"inspections/{identifier}/"
    directory = STORAGE_ROOT.resolve() / prefix
    paths = []

    def visit(path):
        if path.is_symlink() or path.resolve() != path:
            raise OSError("Unexpected inspection cache location")
        if path.is_dir():
            for child in path.iterdir():
                visit(child)
        elif not path.is_file():
            raise OSError("Unexpected inspection cache entry")
        paths.append(path)

    if directory.exists() or directory.is_symlink():
        visit(directory)
    keys = s3_client.list_files(prefix)
    if any(not key.startswith(prefix) for key in keys):
        raise OSError("Unexpected inspection object")
    return keys, paths


def remove_inventory(inventory):
    keys, paths = inventory
    failed = 0
    for key in keys:
        try:
            s3_client.delete_file(key)
        except RuntimeError:
            failed += 1
            logger.exception("Could not remove PCB object %s", key)
    for path in paths:
        try:
            if path.is_dir():
                path.rmdir()
            else:
                path.unlink(missing_ok=True)
                _verified_golden.pop(path, None)
        except OSError:
            failed += 1
            logger.exception("Could not remove PCB cache entry %s", path)
    return failed


def forget_inspections(identifiers):
    with STATE_LOCK:
        for identifier in identifiers:
            inspections.pop(identifier, None)
            _log_attempts.pop(identifier, None)
            persistence.forget("inspection", identifier)
            discard_photo_batch_item(identifier)
    with _photo_progress_lock:
        for token, progress in list(_photo_progress.items()):
            if progress.get("inspection_id") in identifiers:
                del _photo_progress[token]
    with _live_photo_lock:
        if _live_photo.get("inspection_id") in identifiers:
            _live_photo.clear()
        for token, photo in list(_overlapping_photos.items()):
            if photo.get("inspection_id") in identifiers:
                del _overlapping_photos[token]
        retained = [event for event in _photo_events if event.get("inspection_id") not in identifiers]
        _photo_events.clear()
        _photo_events.extend(retained)


def check_deletion_origin(request: Request):
    """Limit browser requests to the dashboard. Origin is not user authentication."""
    origins = request.headers.getlist("origin")
    host = request.headers.get("host", "")
    local = (request.client and request.client.host in {"127.0.0.1", "::1"}
             and request.url.hostname in {"localhost", "127.0.0.1", "::1"}
             and not any(h in request.headers for h in
                         ("forwarded", "x-forwarded-for", "x-forwarded-proto", "x-real-ip")))
    if len(origins) != 1 or not (
        (local and origins[0] in LOCAL_ORIGINS)
        or (host and origins[0] == f"{request.url.scheme}://{host}")
    ):
        raise HTTPException(403, "Delete a PCB from the Inspectra dashboard.")


@app.delete("/boards/{board_id}", dependencies=[Depends(check_deletion_origin)])
def delete_board(board_id: str, confirmation: DeleteBoard):
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", board_id):
        raise HTTPException(422, "Invalid PCB ID.")

    with exclusive_board_access():
        if not STORAGE_STATUS["loaded"] or persistence.dirty_count():
            raise HTTPException(409, "Wait for storage to finish loading and saving before deleting.")
        try:
            board = dynamodb_client.get_record(
                dynamodb_client.BOARDS_TABLE, {"board_id": board_id}, consistent_read=True
            )
            if not board:
                raise HTTPException(404, "PCB no longer registered.")
            if any(board.get(k) != v for k, v in confirmation.model_dump(exclude={"delete_inspections"}).items()):
                raise HTTPException(409, "PCB details changed. Refresh and confirm again.")
            with STATE_LOCK:
                local = dict(inspections)
                cached = boards.get(board_id) or {}
                if cached.get("pending_files") or board.get("pending_files"):
                    raise HTTPException(409, "Reference uploads are still pending.")

            cloud = persistence.cloud_inspections()
            related = set()
            for source in (local, cloud):
                for identifier, row in source.items():
                    if row.get("board_id") != board_id:
                        continue
                    if row.get("status") not in ("done", "error"):
                        raise HTTPException(409, "This PCB has an unfinished inspection. Finish it before deleting.")
                    if any(identifier in other and other[identifier].get("board_id") != board_id
                           for other in (local, cloud)):
                        raise HTTPException(409, "Inspection ownership changed. Refresh and retry.")
                    related.add(identifier)

            registration = registration_files(board_id)
            ids = sorted(related)
            failed = 0
            with ThreadPoolExecutor(max_workers=8) as pool:
                # Finish all storage checks before the first destructive operation.
                inventories = dict(zip(ids, pool.map(inspection_files, ids)))
                # DynamoDB transactions allow 100 operations including the registration.
                for start in range(0, max(1, len(ids)), 99):
                    batch = ids[start:start + 99]
                    final = start + 99 >= len(ids)
                    dynamodb_client.delete_registration(
                        board_id, confirmation.board_name, confirmation.created_at, confirmation.record_version,
                        [identifier for identifier in batch if identifier in cloud], final=final,
                    )
                    forget_inspections(set(batch))
                    failed += sum(pool.map(remove_inventory, (inventories[i] for i in batch)))
        except AlreadyExists as exc:
            raise HTTPException(409, "Registration or inspection changed. Refresh and confirm again.") from exc
        except (OSError, RuntimeError) as exc:
            logger.exception("Could not delete PCB %s", board_id)
            raise HTTPException(503, "Storage check or deletion failed. Refresh to verify the PCB.") from exc

        with STATE_LOCK:
            TAKEN_BOARD_IDS.add(board_id)
            boards.pop(board_id, None)
        persistence.forget("board", board_id)
        failed += remove_inventory(registration)
        notify_live_photo()
        logger.info("Deleted PCB %s, file cleanup failures: %d", board_id, failed)
        return {"board_id": board_id, "files_failed": failed}


@app.get("/boards/{board_id}/scan-plan")
def get_board_scan_plan(board_id: str):

    return board_plan(get_board_or_404(board_id)).to_dict()


# ============================================================
# 10. UPLOAD GOLDEN-REFERENCE REGION IMAGE
# POST /boards/{board_id}/references
# ============================================================

@app.post("/boards/{board_id}/references", status_code=201, dependencies=[Depends(board_access)])
async def upload_reference(

    board_id: str,

    region_no: int = Form(...),

    # Camera position the image was taken at; defaults to the plan.
    scan_x_mm: Optional[float] = Form(default=None),

    file: UploadFile = File(...)

):

    board = get_board_or_404(board_id)

    contents, extension = await read_and_validate_image(file)

    reference = store_reference(board, region_no, scan_x_mm, contents, extension)

    with STATE_LOCK:
        # A region replaced by hand: identification now follows the
        # region images, not the whole-board golden image.
        board["profile_source"] = "references"

    save_record("board", board)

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

    # Stored in S3 first: only a stored image is recorded.
    storage_key = save_region_file(
        f"boards/{board_id}/references", region_no, extension, contents
    )

    reference = {
        "board_id": board_id,
        **geometry,
        "s3_key": storage_key
    }

    with STATE_LOCK:

        board["references"][region_no] = reference

        # Identification compares with these: rebuild its profile.
        board.pop("_profile", None)

        board["reference_regions"] = [
            board["references"][number]["s3_key"]
            for number in sorted(board["references"])
        ]

    save_record("board", board)

    return reference


# ============================================================
# 10a. REGISTER FROM ONE WHOLE-BOARD GOLDEN IMAGE
# POST /boards/golden/analyze, POST /boards/golden
# (inspection/golden_reference.py)
# ============================================================

# A design with fewer distinctive features than this may not be told
# apart from others by identification.
MIN_IDENTIFICATION_FEATURES = 40

def golden_response(golden: Optional[dict]) -> Optional[dict]:

    if not golden:
        return None

    return {
        "image_url": file_url(golden["image_key"]) if golden.get("image_key") else None,
        "board_image_url": file_url(golden["board_key"]),
        "analysis": golden["analysis"],
        "features": golden["features"],
        # Largest board at the recommended detail, [width, height] mm.
        "max_inspectable_mm": golden.get("max_inspectable_mm"),
        "full_detail_mm": golden.get("full_detail_mm"),
        # The board as found in the image, [width, height] px, and the
        # image's detail at the registered size along each axis.
        "detected_px": golden["analysis"]["board_px"],
        "px_per_mm": {
            "width": golden["analysis"]["px_per_mm_x"],
            "height": golden["analysis"]["px_per_mm_y"],
        },
    }


async def analyse_upload(file: UploadFile, width_mm, height_mm, *, allow_turns=False,
                         design_aspect=None):
    """(analysis, contents, extension) of an uploaded golden image or
    inspection photo. The size, when given, is validated here
    (resolve_scale): positive, finite, and matching the board's
    proportions in the image."""

    contents, extension = await read_and_validate_image(file)

    # Large camera photos must not block the server's event loop.
    analysis = await run_in_threadpool(_analyse_image, contents, width_mm, height_mm,
                                       allow_turns, design_aspect)
    return analysis, contents, extension


def _analyse_image(contents, width_mm, height_mm, allow_turns, design_aspect=None):
    image = cv2.imdecode(np.frombuffer(contents, dtype=np.uint8), cv2.IMREAD_COLOR)

    try:
        calibration = load_calibration(CONFIG_PATH.with_name("camera_calibration.yaml"))
    except (OSError, CalibrationError) as exc:
        raise HTTPException(status_code=503, detail=f"Camera calibration unavailable: {exc}") from exc

    try:
        analysis = locate_photo(image, CAMERA, width_mm, height_mm,
                                OVERVIEW_SETTINGS.min_boundary_confidence,
                                calibration, allow_turns, design_aspect)
        hint = background_hint(image, analysis)
        if hint is not None:
            analysis.background_hint = [hint[0].tolist(), float(hint[1])]
        analysis.source_jpeg = contents[:2] == b"\xff\xd8"
        return analysis
    except GoldenImageError as exc:
        # "from exc" keeps exc.code readable by callers (size_mismatch).
        raise HTTPException(status_code=422, detail=str(exc)) from exc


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


# How well a board's proportions are known from an image (perspective,
# lens), per side in mm of its (provisional) size.
IMAGE_SIZE_UNCERTAINTY_MM = 0.25


def image_boundary(analysis: GoldenAnalysis) -> BoundaryEstimate:
    """The board found in an image, as identification compares it: its
    size in mm when known, else provisional (proportions only)."""

    width, height = analysis.provisional_size()

    return BoundaryEstimate(
        "ok", width_mm=width, height_mm=height,
        width_uncertainty_mm=IMAGE_SIZE_UNCERTAINTY_MM,
        height_uncertainty_mm=IMAGE_SIZE_UNCERTAINTY_MM, confidence=1.0,
        board_image=analysis.board_image,
    )


def _same_design(cached: dict, board: dict) -> bool:
    return all(cached.get(key) == board.get(key) for key in (
        "record_version", "created_at", "width_mm", "height_mm", "profile_source", "golden", "references"
    ))


def current_designs() -> dict:
    """Read current cloud designs without removing boards used by active work."""
    try:
        current = persistence.cloud_boards()
    except RuntimeError as exc:
        logger.exception("Could not read board designs from cloud")
        raise HTTPException(status_code=503, detail="Could not read board designs from cloud") from exc

    # Keep the expensive in-memory image profile only when its persisted
    # design inputs still match the cloud snapshot. Never add cached-only
    # boards to the snapshot or replace an active inspection's board.
    with STATE_LOCK:
        for board_id, board in current.items():
            cached = boards.get(board_id)
            if cached and cached.get("_profile") is not None and _same_design(cached, board):
                board["_profile"] = cached["_profile"]
                board["_golden_stamp"] = cached.get("_golden_stamp")
    return current


def ensure_working_board(board: dict) -> None:
    """Make a newly discovered cloud design available to the inspection worker."""
    with STATE_LOCK:
        boards.setdefault(board["board_id"], board)


def similar_designs(analysis: GoldenAnalysis, exclude: Optional[str] = None) -> list:
    """Registered designs the golden board resembles, best first."""

    width, _ = analysis.provisional_size()
    boundary = image_boundary(analysis)

    found = []

    for board in current_designs().values():

        if board["board_id"] == exclude or not identifiable(board):
            continue

        candidate = score_candidate(
            analysis.board_image, analysis.board_px[0] / width, boundary,
            design_profile(board), ID_SETTINGS,
            boundary_size_known=analysis.measured,
            allow_turns=True,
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


def golden_report(analysis: GoldenAnalysis, *, registration_features: Optional[dict] = None) -> dict:
    """Everything the registration screen shows about a golden image."""

    report = {
        "analysis": analysis.to_dict(),
        "board_preview": board_preview(analysis.board_image) if registration_features is None else None,
        # Legacy detail estimates for clients. Neither limits registration.
        "max_inspectable_mm": [round(v, 1) for v in analysis.max_inspectable_mm(CAMERA)],
        "full_detail_mm": [round(v, 1) for v in analysis.full_detail_mm(CAMERA)],
        "scan_plan": None,
        "plan_error": None,
        "features": None,
        "similar_designs": [],
        "warnings": list(analysis.warnings),
        "ready": False,
    }

    try:
        plan = whole_board_plan(analysis.width_mm, analysis.height_mm)
        report["scan_plan"] = plan.to_dict()
    except ScanPlanError as exc:
        report["plan_error"] = str(exc)
        return report

    report["features"] = registration_features if registration_features is not None else design_features(analysis)[1]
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


@app.post("/boards/golden/analyze", dependencies=[Depends(board_access)])
async def analyze_golden(
    file: UploadFile = File(...),
    # The board's physical size: required (pixels have no size).
    width_mm: float = Form(...),
    height_mm: float = Form(...),
):
    """
    Finds the board in a whole-board golden image of any pixel size and
    checks it against the operator's width and height, without
    registering anything: the board's outline (corners in the image) and
    pixel size, its proportions against the typed size (3 % allowed),
    its measured px/mm along each axis, the scan plan, the
    features identification will use, and registered designs it
    resembles. A problem with the image or the size is a 422 with what
    to fix; the registration screen shows the rest for the operator to
    confirm before POST /boards/golden.
    """

    analysis, _, _ = await analyse_upload(file, width_mm, height_mm)

    return await run_in_threadpool(golden_report, analysis)


@app.post("/boards/golden", status_code=201, dependencies=[Depends(board_access)])
async def register_from_golden(
    board_name: str = Form(..., min_length=1),
    file: UploadFile = File(...),
    width_mm: float = Form(...),
    height_mm: float = Form(...),
    description: Optional[str] = Form(default=None, max_length=500),
):
    """
    Registers a PCB design from one whole-board golden image and its
    width and height in mm, after the same checks as
    /boards/golden/analyze. The golden board is stored straightened at
    its native resolution, and the identification profile is extracted.
    Nothing is stored when any step fails.
    """

    board_name = board_name.strip()

    if not board_name:
        raise HTTPException(status_code=422, detail="Enter a PCB name")

    analysis, _, _ = await analyse_upload(file, width_mm, height_mm)
    return await run_in_threadpool(_register_golden, analysis, board_name, description)


def _register_golden(analysis: GoldenAnalysis, board_name: str, description: Optional[str]):
    """Keep duplicate checks, PNG encoding and cloud writes off the API loop."""
    if not analysis.measured or analysis.scale_source != "user_dimensions":
        raise HTTPException(status_code=422, detail="Enter the board's width and height in mm")

    profile, features = design_features(analysis)
    report = golden_report(analysis, registration_features=features)

    if report["plan_error"]:
        raise HTTPException(status_code=422, detail=report["plan_error"])

    description = (description or "").strip() or None
    width, height = round(analysis.width_mm, 2), round(analysis.height_mm, 2)
    plan = whole_board_plan(width, height)

    board = add_board(
        None, board_name, width, height, plan,
        registered_from="golden_image", profile_source="golden",
        description=description,
    )
    board_id = board["board_id"]
    golden_folder = f"boards/{board_id}/golden"

    try:
        # Save the native rectified crop, avoiding a second resample during comparison.
        ok, encoded = cv2.imencode(".png", analysis.board_image)
        if not ok:
            raise ValueError("Could not encode golden_board.png")
        store_file(f"{golden_folder}/golden_board.png", encoded.tobytes())

        profile.board_id = board_id

        with STATE_LOCK:
            board["golden"] = {
                "board_key": f"{golden_folder}/golden_board.png",
                "analysis": analysis.to_dict(),
                "background_hint": analysis.background_hint,
                "source_jpeg": analysis.source_jpeg,
                "native_ppm": analysis.px_per_mm,
                "features": features,
                "max_inspectable_mm": report["max_inspectable_mm"],
                "full_detail_mm": report["full_detail_mm"],
            }
            board["_profile"] = profile

        # The completed registration must be stored to count.
        save_record("board", board, strict=True)

    except Exception:
        # All or nothing: no half-registered design. The record this
        # request created is removed, with the files it stored locally
        # and in S3. Only this request wrote under this ID (the record
        # was created with a conditional write), so nothing else is lost.
        with STATE_LOCK:
            boards.pop(board_id, None)
        try:
            persistence.delete("board", board_id)
        except RuntimeError:
            logger.exception("Could not remove the failed registration %s", board_id)
        remove_board_files(board_id)
        raise

    return {
        "message": "Board registered from its golden image",
        **board_response(board),
        "similar_designs": report["similar_designs"],
        "warnings": report["warnings"],
    }


# ============================================================
# 10b. IDENTIFY AN UNKNOWN BOARD
# POST /identifications, POST /identifications/{id}/frames,
# POST /identifications/{id}/run, GET /identifications/{id},
# POST /identifications/{id}/resolve
# ============================================================

def remove_board_files(board_id: str) -> None:
    """Deletes the golden and reference files of a registration that
    failed, locally and in S3. Best effort: what cannot be deleted is
    logged; nothing refers to it, and a later design given this ID
    overwrites it."""

    for folder in (f"boards/{board_id}/golden", f"boards/{board_id}/references"):
        for path in local_path(folder).glob("*") if local_path(folder).is_dir() else []:
            path.unlink(missing_ok=True)
        try:
            for key in s3_client.list_files(folder + "/"):
                s3_client.delete_file(key)
        except Exception as exc:  # noqa: BLE001 - logged, never hides the real error
            logger.warning("Could not delete S3 files of failed registration %s: %s", board_id, exc)


def references_complete(board: dict) -> bool:
    plan = board_plan(board)
    return bool((board.get("golden") or {}).get("board_key")) or (plan is not None and len(board["references"]) == plan.total_regions)


def identifiable(board: dict) -> bool:
    """Compared with unknown boards: all golden references in place."""

    return references_complete(board)


def design_profile(board: dict) -> DesignProfile:
    """What identification compares with, built once from the board's
    golden references (cleared when a reference is replaced)."""

    profile = board.get("_profile")

    golden = board.get("golden")

    if golden and board.get("profile_source") == "golden":
        path = golden_file(board)
        stamp = path.stat()
        if board.get("_golden_stamp") != (stamp.st_mtime_ns, stamp.st_size):
            profile = None
        board["_golden_stamp"] = (stamp.st_mtime_ns, stamp.st_size)

    if profile is None and golden and board.get("profile_source") == "golden":
        # Straight from the whole-board golden image: no stitching.
        profile = DesignProfile.from_image(
            board["board_id"], board["width_mm"], board["height_mm"],
            load_stored_image(golden["board_key"]), ID_SETTINGS,
        )

        board["_profile"] = profile
        # Cloud snapshots are discarded after each request. Keep the
        # extracted features only for an unchanged working design.
        with STATE_LOCK:
            cached = boards.get(board["board_id"])
            if cached is not None and cached is not board and _same_design(cached, board):
                cached["_profile"] = profile
                cached["_golden_stamp"] = board["_golden_stamp"]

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

    identification = cached_record("identification", identifications, identification_id)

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

    if not 1 <= frame_no <= plan.max_frames:
        raise HTTPException(
            status_code=400,
            detail=f"frame_no must be between 1 and {plan.max_frames}"
        )

    # The axis's range (camera.x_min_mm .. x_min_mm + x_travel_mm), give
    # or take the accepted deviation of a reported position.
    try:
        CAMERA.check_travel(
            camera_x_mm, "camera_x_mm",
            tolerance_mm=OVERVIEW_SETTINGS.max_position_deviation_mm,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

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
        # overview: the machine's sweep; photo: POST /inspections/from-photo.
        "source": identification.get("source", "overview"),
        "photo_url": (
            file_url(identification["photo_key"])
            if identification.get("photo_key") else None
        ),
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
        # The overview sweep: status, reason, attempts, verified_by_backend.
        "sweep": identification.get("sweep"),
        "timings": identification["timings"],
        "error": identification["error"],
        "created_at": identification["created_at"],
        "completed_at": identification["completed_at"],
    }


def save_overview_images(identification: dict, overview) -> None:
    """Stitched overview with the measured outline, and the board cut out."""

    folder_key = f"identifications/{identification['identification_id']}"

    if overview.stitch is None:
        return

    image = overview.stitch.image.copy()
    corners = overview.boundary.corners_px

    if corners:
        cv2.polylines(
            image, [np.round(np.array(corners)).astype(np.int32)], True,
            (0, 200, 255), 2, cv2.LINE_AA
        )

    for name, picture, field in (
        ("overview.png", image, "overview_key"),
        ("board.png", overview.boundary.board_image, "board_key"),
    ):
        if picture is None:
            continue
        ok, encoded = cv2.imencode(".png", picture)
        if not ok:
            continue
        key = f"{folder_key}/{name}"
        # Made by the backend: a failed upload is retried later.
        if not store_file(key, encoded.tobytes(), required=False):
            identification.setdefault("pending_files", []).append(key)
        identification[field] = key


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
        # The overview sweep's status, as checked at run time.
        "sweep": None,
        "timings": {},
        "error": None,
        "created_at": current_time(),
        "completed_at": None,
        "pending_files": [],
    }

    create_record("identification", identification)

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

    file: UploadFile = File(...),

    # Where camera_x_mm comes from: "encoder" (a real axis) or
    # "simulated" (the simulator). Recorded, not trusted differently.
    position_source: Optional[Literal["encoder", "simulated"]] = Form(default=None),

):

    identification = get_identification_or_404(identification_id)

    if identification["status"] != "receiving":
        raise HTTPException(
            status_code=409,
            detail="Identification is no longer accepting frames"
        )

    contents, extension = await read_and_validate_image(file)

    geometry = validate_overview_frame(identification, frame_no, camera_x_mm, contents)

    image_name = f"frame_{frame_no}{extension}"
    frame_key = f"identifications/{identification_id}/{image_name}"

    folder = local_path(frame_key).parent
    if folder.is_dir():
        for old_file in folder.glob(f"frame_{frame_no}.*"):
            old_file.unlink(missing_ok=True)

    # In S3 before it is recorded (503 otherwise: send it again).
    store_file(frame_key, contents)

    frame = {
        **geometry,
        "position_source": position_source,
        "s3_key": frame_key,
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

    save_record("identification", identification)

    return {
        "identification_id": identification_id,
        **frame,
        "image_url": file_url(frame["s3_key"]),
        "status": "uploaded",
        "frames_received": received,
    }


@app.post("/identifications/{identification_id}/run", dependencies=[Depends(board_access)])
def run_identification(identification_id: str, request: Optional[IdentificationRun] = None):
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
    cloud_designs = current_designs()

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

    save_record("identification", identification)

    started = time_module.perf_counter()

    images = [load_stored_image(frame["s3_key"]) for frame in frames]
    positions = [frame["camera_x_mm"] for frame in frames]

    # Only a complete sweep is identified. The machine's verdict is
    # taken when it reports a failure, and the frames are checked here
    # either way (the same rules, inspection/overview_scanner.py): a
    # board cut off, never reaching its far edge, or frames that do not
    # overlap must not be measured or matched.
    reported = request.sweep if request is not None else None
    assessed = assess_sweep(images, positions, CAMERA, OVERVIEW_SETTINGS)
    attempts = reported.attempts if reported is not None else 1

    if reported is not None and reported.status != "complete":
        failure = (reported.status, reported.reason or "reported by the machine", "machine")
    elif not assessed.complete:
        failure = (assessed.status, assessed.reason, "backend")
    else:
        failure = None

    if failure is not None:
        status, reason, found_by = failure
        with STATE_LOCK:
            identification.update({
                "status": "sweep_failed",
                "sweep": {
                    "status": status,
                    "reason": reason,
                    "attempts": attempts,
                    "found_by": found_by,
                    "verified_by_backend": found_by == "backend",
                },
                "error": f"Overview sweep {status}: {reason}",
                "completed_at": current_time(),
            })
        save_record("identification", identification)
        raise HTTPException(
            status_code=422,
            detail=(
                f"Overview sweep {status} ({found_by}): {reason}. The board was not "
                "identified; sweep it again or hold it for the operator"
            ),
        )

    with STATE_LOCK:
        identification["sweep"] = {
            "status": "complete",
            "reason": assessed.reason,
            "attempts": attempts,
            "found_by": "backend",
            "verified_by_backend": True,
        }

    try:

        overview = build_overview(
            images,
            positions,
            CAMERA,
            OVERVIEW_SETTINGS,
            position_uncertainty_mm=X_REPEATABILITY_MM,
        )

        overview_ms = int((time_module.perf_counter() - started) * 1000)

        candidates = [board for board in cloud_designs.values() if identifiable(board)]
        skipped = sorted(
            board["board_id"] for board in cloud_designs.values()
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
            # The overview's measurement is checked against the design's
            # registered size (identify); it never changes it.
            matched_design = cloud_designs[result.board_id]
            ensure_working_board(matched_design)
            matched = board_response(matched_design)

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

    save_record("identification", identification)

    return identification_response(identification)


@app.get("/identifications/{identification_id}")
def get_identification(identification_id: str):

    return identification_response(get_identification_or_404(identification_id))


@app.post("/identifications/{identification_id}/resolve", dependencies=[Depends(board_access)])
def resolve_identification(identification_id: str, request: IdentificationResolve):
    """
    The operator's decision for a board identification did not settle
    (or got wrong): the board is this registered design. The design must
    have all its golden references.
    """

    identification = get_identification_or_404(identification_id)
    board = get_board_or_404(request.board_id)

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

        # The board the machine measured must have the chosen design's
        # registered size (or proportions, for a photo without a size).
        candidate = next(
            (item for item in (identification.get("result") or {}).get("candidates", [])
             if item["board_id"] == request.board_id),
            None,
        )
        if candidate is not None and candidate.get("dimensions_consistent") is False:
            what = "proportions" if candidate.get("size_checked_by") == "proportions" else "size"
            raise HTTPException(
                status_code=409,
                detail=(
                    f"The measured board's {what} do not match {request.board_id} "
                    f"({board['width_mm']:g} x {board['height_mm']:g} mm): it is not "
                    "that design, or it lies the other way round"
                )
            )

        identification["resolved_board_id"] = request.board_id
        identification["resolved_at"] = current_time()
        identification["matched_board"] = board_response(board)

    save_record("identification", identification, strict=True)

    return identification_response(identification)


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


@app.post("/inspections", status_code=201, dependencies=[Depends(board_access)])
def create_inspection(request: InspectionCreate):
    return _create_inspection(request)


def _create_inspection(request: InspectionCreate, whole_board: bool = False, *, selected_design=None):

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

    board = selected_design if selected_design is not None else get_board_or_404(board_id)

    plan = whole_board_plan(board["width_mm"], board["height_mm"]) if whole_board else board_plan(board)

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
        "comparison_mode": "whole_board" if whole_board else "regions",
        "discard_input_image": whole_board,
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
        "failure_reasons": [],
        "defects": [],
        "cv_candidates": [],
        "timings": {},
        "model_version": None,
        "annotated_images": [],
        "error": None,
        "created_at": current_time(),
        "completed_at": None,
        "sorted_tray": None,
        "sorted_at": None,
        # Retained for compatibility with older inspection records.
        "machine_logs": None,
        # Outcome of the stitched input image upload (inspections/{id}/stitched.png).
        "stitched_image": None,
        # Files whose S3 upload is still to be retried (annotated images).
        "pending_files": []
    }
    if selected_design is not None:
        # The worker must compare against the same design used in stage 2.
        # Private fields stay in memory and are omitted from DynamoDB.
        inspection_data["_selected_design"] = selected_design

    with STATE_LOCK:

        if identification is not None:

            # Re-check: one identification is one board on the fixture.
            if identification.get("inspection_id"):
                raise HTTPException(
                    status_code=409,
                    detail="Identification already used by another inspection"
                )

            # Reserved now; released again if the record is not stored.
            identification["inspection_id"] = inspection_id

    try:
        create_record("inspection", inspection_data)
    except HTTPException:
        if identification is not None:
            with STATE_LOCK:
                identification["inspection_id"] = None
        raise

    with STATE_LOCK:
        inspections[inspection_id] = inspection_data

    if identification is not None:
        save_record("identification", identification)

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

@app.post("/inspections/{inspection_id}/regions", dependencies=[Depends(board_access)])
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

    region_data, regions_received = add_region_image(
        inspection, region_no, scan_x_mm, contents, extension, upload_start
    )

    return {
        "inspection_id": inspection_id,
        # The geometry read from the image, as before.
        **{key: value for key, value in region_data.items()
           if key not in ("inspection_id", "s3_key", "upload_ms", "uploaded_at")},
        "s3_key": region_data["s3_key"],
        "status": "uploaded",
        "regions_received": regions_received,
        "total_regions": inspection["total_regions"]
    }


def add_region_image(inspection: dict, region_no: int, scan_x_mm: Optional[float],
                     contents: bytes, extension: str, upload_start: float, *,
                     photo_metadata=None) -> tuple[dict, int]:
    """Validates and stores one region image of an inspection; returns
    its record and how many regions have arrived."""

    inspection_id = inspection["inspection_id"]

    geometry = validate_region_upload(
        inspection["plan"], region_no, scan_x_mm, contents,
        uploaded=dict(inspection["regions"]), photo_grid=bool(photo_metadata)
    )
    if photo_metadata:
        geometry.update(photo_metadata, px_per_mm=photo_metadata["comparison_ppm"])

    # In S3 before it is recorded (503 otherwise: send it again).
    storage_key = save_region_file(
        f"inspections/{inspection_id}/regions", region_no, extension, contents
    )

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

    save_record("inspection", inspection)

    return region_data, regions_received


# ============================================================
# 13. INSPECTION LOGIC
# ============================================================

def cv_inspect(region_images: list[dict], board: dict, whole_board: bool = False) -> dict:
    """
    Compare inspection regions with the board's golden references using
    the shared pipeline in inspection/inspection.py.

    Returns its result: "defects" (CV candidates, duplicates from
    overlapping regions merged, bbox_mm from the planned position),
    "regions" (aligned image and transform per region) and
    "alignment_failures".
    """

    golden_image = load_stored_image(board["golden"]["board_key"]) if whole_board else None
    if whole_board and board.get("_golden_stamp"):
        current = local_path(board["golden"]["board_key"]).stat()
        if (current.st_mtime_ns, current.st_size) != board["_golden_stamp"]:
            raise ValueError("The golden reference changed during inspection. Resubmit the photo.")

    if whole_board and "comparison_ppm" in region_images[0]:
        photo = region_images[0]
        reference = resize_board(golden_image, board["width_mm"], board["height_mm"],
                                 photo["comparison_ppm"])
        return inspect_photo_grid(reference, load_stored_image(photo["s3_key"]),
                                  board["golden"], photo, CAMERA.canonical_px_per_mm, CV_SETTINGS)

    return inspect_regions(
        regions=[
            {
                "region_no": region["region_no"],
                # References sit at the planned position; alignment
                # removes the overshoot, so planned_x_mm locates defects.
                "scan_x_mm": region["planned_x_mm"],
                "actual_scan_x_mm": region["scan_x_mm"],
                "image": load_stored_image(region["s3_key"]),
                "reference": golden_image if whole_board else load_reference_image(board, region["region_no"]),
                "image_px_per_mm": region["px_per_mm"],
            }
            for region in region_images
        ],
        canonical_px_per_mm=CAMERA.canonical_px_per_mm,
        stitch=False,
        settings=CV_SETTINGS,
        whole_board=whole_board,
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
    scale = region.get("comparison_ppm", CAMERA.canonical_px_per_mm) / region["px_per_mm"]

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

        # 2x3 affine or 3x3 homography (preprocess.align).
        transformed = apply_transform(corners.reshape(-1, 2), alignment_transform)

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
    Saves the whole-board annotation directly to the final local image;
    legacy region inspections retain their per-region image layout. A
    failed alignment is saved unannotated at the comparison scale.
    """

    keys = []
    pending = []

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
        elif "comparison_ppm" in region:
            annotated = load_stored_image(region["s3_key"])
        else:
            annotated = resize_to_px_per_mm(
                load_stored_image(region["s3_key"]),
                region["px_per_mm"],
                CAMERA.canonical_px_per_mm,
                CAMERA.min_px_per_mm
            )

        whole_board = inspections[inspection_id].get("comparison_mode") == "whole_board"
        key = stitched_image_key(inspection_id) if whole_board else f"inspections/{inspection_id}/annotated/region_{region_no}.png"

        ok, encoded = cv2.imencode(".png", annotated)
        if not ok:
            raise RuntimeError(
                f"Failed to save annotated image for region {region_no}"
            )

        # A failed upload does not lose the result: the local copy is
        # served and the upload retried (pending_files).
        if whole_board:
            # This complete annotated image is both the early local preview
            # and the final file uploaded to S3 after the decision is saved.
            path = local_path(key)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(encoded.tobytes())
        elif not store_file(key, encoded.tobytes(), required=False):
            pending.append(key)

        keys.append(key)

    with STATE_LOCK:
        inspections[inspection_id]["pending_files"] = pending

    return keys


def ai_inspect(region_images: list[dict]) -> dict:
    """Run the actual detector against each captured image."""
    session, classes, model_version = load_detector(AI_MODEL_PATH)
    defects = []
    for region in region_images:
        defects.extend(detect_board(
            session, classes, load_stored_image(region["s3_key"]), region["region_no"],
            confidence=float(AI_SETTINGS.get("min_confidence", 0.65)),
            nms_iou=float(AI_SETTINGS.get("nms_iou", 0.45)),
        ))
    return {"defects": defects, "model_version": model_version}


def unexplained_cv_candidates(cv_candidates: list, ai_defects: list) -> list:
    """CV candidates with no nearby AI defect in the aligned board frame."""

    return [
        candidate
        for candidate in cv_candidates
        if not any(
            cv_ai_match(candidate, defect)
            for defect in ai_defects
        )
    ]


def cv_ai_match(candidate: dict, defect: dict) -> bool:
    """Allow a small positional tolerance for differently sized detections."""
    x1, y1, x2, y2 = defect["bbox_mm"]
    tolerance_mm = 0.25
    return bbox_iou(candidate["bbox_mm"], [
        x1 - tolerance_mm, y1 - tolerance_mm,
        x2 + tolerance_mm, y2 + tolerance_mm,
    ]) > 0


def aligned_ai_for_matching(ai_defects: list, regions: dict, cv_regions: list) -> list:
    """Map AI boxes into the reference coordinate system used by OpenCV."""
    aligned_regions = {item["region_no"]: item for item in cv_regions if item.get("aligned")}
    matched_coordinates = []
    for defect in ai_defects:
        region = regions[defect["region_no"]]
        aligned = aligned_regions.get(defect["region_no"])
        if not aligned:
            continue
        x1, y1, x2, y2 = defect["bbox"]
        scale = region.get("comparison_ppm", CAMERA.canonical_px_per_mm) / region["px_per_mm"]
        corners = np.array([[x1, y1], [x2, y1], [x2, y2], [x1, y2]], dtype=np.float32) * scale
        transformed = apply_transform(corners, aligned["alignment_transform"])
        bbox = [transformed[:, 0].min(), transformed[:, 1].min(),
                transformed[:, 0].max(), transformed[:, 1].max()]
        matched_coordinates.append((defect, {**defect, "bbox_mm": region_bbox_to_board_mm(
            bbox, region["planned_x_mm"], region.get("comparison_ppm", CAMERA.canonical_px_per_mm),
        )}))
    return matched_coordinates


def fail_threshold(defect_class: str) -> float:
    """Confidence at or above which an AI defect of this class FAILs."""

    return CLASS_FAIL_CONFIDENCE.get(defect_class, FAIL_CONFIDENCE)


def decide(
    ai_defects: list,
    cv_candidates: Optional[list] = None,
    alignment_failures: Optional[list] = None,
    reference_mismatches: Optional[list] = None,
) -> tuple[str, list[str]]:
    """
    Pass only a conclusive comparison with no detected or suspected defect.
    A failed comparison is recorded separately from a confirmed AI detection.
    """

    ai_defects = [
        defect for defect in ai_defects
        if defect["confidence"] >= MIN_CONFIDENCE
    ]

    classes = sorted({defect["class"].replace("_", " ") for defect in ai_defects
                      if defect.get("class") and defect["confidence"] >= fail_threshold(defect["class"])})
    reasons = ["AI detected " + ", ".join(classes) + "."] if classes else []
    reasons.extend(failure["reason"] for failure in alignment_failures or [])
    reasons.extend(mismatch["reason"] for mismatch in reference_mismatches or [])

    for defect in ai_defects:
        name = defect.get("class") or "defect"
        confidence = defect["confidence"]
        limit = fail_threshold(name)
        if confidence < limit:
            reasons.append(
                f"AI flagged a possible {name.replace('_', ' ')} at {confidence:.1%} confidence, "
                f"below the {limit:.1%} confirmation threshold. The PCB could not be cleared."
            )
        elif not defect.get("class"):
            reasons.append("AI detected an unclassified defect.")

    unexplained = unexplained_cv_candidates(cv_candidates or [], ai_defects)

    if unexplained:
        regions = sorted({candidate["region_no"] for candidate in unexplained})
        reasons.append(
            f"OpenCV found {len(unexplained)} visual difference(s) from the golden "
            f"reference not classified by the AI (region "
            f"{', '.join(str(number) for number in regions)})"
        )

    return ("FAIL" if reasons else "PASS"), list(dict.fromkeys(reasons))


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

def comparison_preview(region: dict, matched_ai: list, ppm: float) -> dict:
    """A bounded preview of the original thresholded signal, before candidate filtering."""
    if not region.get("aligned"):
        return {"aligned": False}
    preview = {
        "aligned": True,
        "ai_boxes": [[round(float(v) * ppm, 2) for v in item["bbox_mm"]] for item in matched_ai],
    }
    diff, mask = region.get("difference_image"), region.get("threshold_image")
    if diff is None or mask is None:
        return preview
    # Max pooling preserves fine lines, including along the last partial block.
    h, w = mask.shape
    step = max(1, math.ceil(max(h, w) / 192))
    strength = cv2.bitwise_and(diff, diff, mask=mask)
    pooled = np.maximum.reduceat(strength, np.arange(0, h, step), axis=0)
    pooled = np.maximum.reduceat(pooled, np.arange(0, w, step), axis=1)
    ok, encoded = cv2.imencode(".png", pooled)
    if ok:
        preview.update(heatmap_png=base64.b64encode(encoded).decode("ascii"), step=step)
    return preview


def failure_details(inspection: dict) -> dict:
    """Use the recorded cause first, then reconstruct older failures from evidence."""
    if inspection.get("decision") != "FAIL":
        return {}
    if inspection.get("failure_reason"):
        return {"failure_stage": inspection["failure_stage"], "failure_reason": inspection["failure_reason"]}

    reasons = inspection.get("failure_reasons") or []
    if reasons and reasons[0].startswith(("Selected PCB type ", "PCB could not be identified", "Photo rejected at stage 1")):
        return {"failure_stage": "identification", "failure_reason": reasons[0]}

    classes = sorted({defect["class"].replace("_", " ") for defect in inspection.get("defects", [])
                      if defect.get("class") and defect.get("confidence", 0) >= fail_threshold(defect["class"])})
    if reasons:
        reason = reasons[0]
    elif classes:
        reason = "AI detected " + ", ".join(classes) + "."
    elif inspection.get("cv_candidates"):
        reason = "OpenCV found differences from the golden reference that the AI could not classify."
    else:
        return {}
    return {"failure_stage": "comparison", "failure_reason": reason}


def display_failure(inspection: dict) -> dict:
    """Dashboard and PDF wording only. Preserve the recorded diagnostics for other consumers."""
    details = failure_details(inspection)
    if inspection.get("decision") != "FAIL":
        return details
    if details.get("failure_stage") == "identification":
        return {**details, "display_reason": "Unable to identify the PCB type."}

    cv = inspection.get("cv_candidates") or []
    ai = inspection.get("defects") or []
    reasons = inspection.get("failure_reasons") or [details.get("failure_reason") or ""]
    # AI detections in the inspection record have already been matched to OpenCV evidence.
    confirmed = any(reason.startswith("AI detected ") for reason in reasons)
    unclassified = any(reason.startswith("OpenCV found ") and "not classified" in reason
                       for reason in reasons)
    messages = []
    if cv and ai and confirmed:
        messages.append("Defect detected by both OpenCV and AI.")
    if cv and (not ai or unclassified):
        messages.append("Defect detected by OpenCV but could not be classified by AI.")
    return {**details, "display_reason": " ".join(messages)} if messages else details


def process_inspection(inspection_id: str):
    """Runs in the background after POST /run returns 202."""

    inspection = inspections[inspection_id]
    live_token = inspection.get("_live_token")

    region_images = [
        inspection["regions"][region_no]
        for region_no in inspection["plan"].region_numbers()
    ]

    try:

        total_start = time_module.perf_counter()

        cv_start = time_module.perf_counter()
        # Stage 1 FAIL (fail_unconfirmed_photo): the PCB type is not
        # confirmed, so there is nothing to compare. With no CV result the
        # AI stage is skipped too, and the decision is FAIL below.
        identity_failure = inspection.get("_identity_failure")
        if inspection.get("failure_stage") == "identification":
            identity_failure = inspection["failure_reason"]
        if identity_failure:
            cv_result = {"defects": [], "regions": [], "alignment_failures": []}
        else:
            update_live_photo(live_token, "comparing")
            board = inspection.get("_selected_design") or boards[inspection["board_id"]]
            cv_result = cv_inspect(region_images, board, inspection.get("comparison_mode") == "whole_board")
        cv_ms = int((time_module.perf_counter() - cv_start) * 1000)

        # Raw OpenCV candidates are kept separate from classified defects.
        cv_candidates = [
            CVCandidate.model_validate(candidate).model_dump(by_alias=True)
            for candidate in cv_result["defects"]
        ]

        alignment_failures = cv_result["alignment_failures"]

        ai_result = {"defects": [], "model_version": None}
        ai_ms = 0
        ai_defects = []
        matching_ai = []
        ai_evidence = cv_result.get("raw_candidates", cv_candidates)
        if ai_evidence:
            ai_start = time_module.perf_counter()
            ai_result = ai_inspect(region_images)
            ai_ms = int((time_module.perf_counter() - ai_start) * 1000)
            located = locate_defects(ai_result["defects"], inspection["regions"])
            aligned = aligned_ai_for_matching(located, inspection["regions"], cv_result["regions"])
            for original, aligned_defect in aligned:
                if any(cv_ai_match(candidate, aligned_defect) for candidate in ai_evidence):
                    ai_defects.append(original)
                    matching_ai.append(aligned_defect)

        update_live_photo(live_token, "deciding")
        decision, failure_reasons = decide(
            matching_ai, cv_candidates, alignment_failures,
            cv_result.get("reference_mismatches"),
        )
        if identity_failure:
            decision, failure_reasons = "FAIL", [identity_failure]

        if inspection.get("comparison_mode") == "whole_board" and cv_result["regions"]:
            try:
                inspection["comparison_preview"] = comparison_preview(
                    cv_result["regions"][0], matching_ai,
                    region_images[0].get("comparison_ppm", CAMERA.canonical_px_per_mm),
                )
            except (cv2.error, ValueError, MemoryError, KeyError):
                logger.warning("Comparison preview unavailable for %s", inspection_id, exc_info=True)

        total_ms = int((time_module.perf_counter() - total_start) * 1000)

        failure = ({"failure_stage": "identification", "failure_reason": identity_failure}
                   if identity_failure else failure_details({
                       "decision": decision, "failure_reasons": failure_reasons,
                   }))
        live_details = display_failure({
            **failure, "decision": decision, "failure_reasons": failure_reasons,
            "cv_candidates": cv_candidates, "defects": ai_defects,
        })
        update_live_photo(live_token, "annotating", decision=decision, **live_details)
        annotation_start = time_module.perf_counter()
        annotated_images = save_annotated_images(
            inspection_id,
            region_images,
            {result["region_no"]: result for result in cv_result["regions"]},
            cv_candidates,
            ai_defects
        )
        logger.info("Inspection %s: annotated image prepared in %.2fs", inspection_id,
                    time_module.perf_counter() - annotation_start)

        # The complete board image is available on this backend as soon as
        # annotation finishes. Keep this transient until the durable S3
        # image is ready; cloud records remain the source of truth.
        if inspection.get("comparison_mode") == "whole_board" and annotated_images:
            with STATE_LOCK:
                inspection["_annotated_preview_key"] = annotated_images[0]

    except Exception as exc:

        logger.exception("Inspection %s failed", inspection_id)

        update_live_photo(live_token, "error", error=str(exc))

        discard_photo_batch_item(inspection_id)

        with STATE_LOCK:
            inspection["status"] = "error"
            inspection["error"] = str(exc)

        save_record("inspection", inspection)

        return

    upload_ms = sum(region["upload_ms"] for region in region_images)

    with STATE_LOCK:

        inspection["decision"] = decision
        inspection.update(failure)
        inspection["failure_reasons"] = failure_reasons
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

    # Notify dashboards only once the completed result is in DynamoDB.
    # The periodic refresh remains the fallback if a write or event fails.
    update_live_photo(live_token, "saving_result", decision=decision)
    save_start = time_module.perf_counter()
    result_saved = save_record("inspection", inspection)
    logger.info("Inspection %s: result save finished in %.2fs (saved=%s)", inspection_id,
                time_module.perf_counter() - save_start, result_saved)
    if result_saved:
        try:
            notifications.publish()
        except Exception:  # noqa: BLE001 - notifications never change inspection results
            logger.exception("Could not notify dashboards of inspection completion")

    # Every completed inspection gets its annotated stitched image in S3,
    # with no operator action. Never raises: the result stays as it is.
    upload_stitched_image(inspection)

    # The batch counts this PCB only now, once its result is saved and its
    # annotated image upload has finished (uploaded or failed).
    complete_photo_batch_item(inspection_id)

    # Release the machine only after the initial upload has a recorded
    # outcome. Storage failure does not change the verdict. Background
    # retries must never publish a second sorting command.
    iot_mqtt.link.publish_result(inspection)


def tray_for(decision: str) -> str:
    """Only a confirmed pass can use the PASS tray."""

    return "PASS" if decision == "PASS" else "FAIL"


@app.post("/inspections/{inspection_id}/run", status_code=202, dependencies=[Depends(board_access)])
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
        # A stage 1 FAIL (_identity_failure) may have no registered design.
        if (inspection["board_id"] not in boards and not inspection.get("_identity_failure")
                and inspection.get("failure_stage") != "identification"):
            raise HTTPException(409, "The PCB registration is no longer available.")
        board = inspection.get("_selected_design") or boards.get(inspection["board_id"])

        missing = [] if inspection.get("comparison_mode") == "whole_board" else [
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
        inspection.pop("_annotated_preview_key", None)

    save_record("inspection", inspection)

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
# 14a. INSPECT A BOARD FROM A PHOTO
# POST /inspections/from-photo
# ============================================================

def whole_board_photo(photo: GoldenAnalysis, board: dict, orientation=None, *, metadata=None) -> tuple[np.ndarray, list]:
    """Map the complete photographed board to the registered physical size."""

    width, height = board["width_mm"], board["height_mm"]
    if orientation is None:
        # A manually selected design still needs an orientation. Compare
        # only with that design, never substitute a different PCB.
        orientation = score_candidate(
            photo.board_image, photo.board_px[0] / photo.provisional_size()[0],
            image_boundary(photo), design_profile(board), ID_SETTINGS,
            boundary_size_known=photo.measured, allow_turns=True,
        )
    degrees = orientation.rotation_deg
    if orientation.rotation_margin < ID_SETTINGS.min_margin or orientation.score < ID_SETTINGS.unknown_score:
        raise HTTPException(status_code=422, detail=(
            "Cannot determine board orientation reliably. Check the selected PCB, "
            "focus and lighting, then retake the photo."
        ))
    oriented = np.ascontiguousarray(np.rot90(photo.board_image, -(degrees // 90)))
    mapped = replace(
        photo, width_mm=width, height_mm=height,
        board_image=oriented, board_px=oriented.shape[1::-1],
        px_per_mm_x=oriented.shape[1] / width, px_per_mm_y=oriented.shape[0] / height,
        scale_source="design", warnings=[],
    )
    if degrees:
        mapped.warnings.append(f"Rotated photo {degrees} degrees clockwise to match the golden board")

    golden = board.get("golden") or {}
    # Legacy PNGs are already resampled to the canonical grid. Preserve that
    # grid so an identical upload takes the same single interpolation step.
    native = golden.get("native_ppm")
    jpeg = photo.source_jpeg or golden.get("source_jpeg", False)
    ppm = comparison_scale(native or CAMERA.canonical_px_per_mm, mapped.px_per_mm,
                           CAMERA.canonical_px_per_mm, jpeg=bool(native and jpeg))
    if metadata is not None:
        metadata.update(comparison_ppm=ppm, native_ppm=mapped.px_per_mm, source_jpeg=photo.source_jpeg,
                        background_hint=photo.background_hint)
    return board_at(mapped, ppm), mapped.warnings


_photo_progress = {}
_photo_progress_lock = threading.Lock()

# Transient, shared live activity. The newest submitted photo owns the view;
# older operations cannot overwrite a newer one when they finish later.
_live_photo: dict = {}
_live_photo_lock = threading.Lock()
_overlapping_photos: dict[str, dict] = {}
_terminal_phases = {"done", "upload_failed", "error", "not_identified"}
_photo_stream = uuid4().hex
_photo_sequence = 0
_photo_events: deque[dict] = deque(maxlen=512)


def photo_cursor(sequence: int) -> str:
    return f"{_photo_stream}:{sequence}"


def record_photo_event(photo: dict):
    """Called under _live_photo_lock. Each entry is a complete, immutable snapshot."""
    global _photo_sequence
    _photo_sequence += 1
    _photo_events.append({**photo, "sequence": _photo_sequence})


@app.get("/photo-progress/live/events")
def photo_changes(after: str = ""):
    """Replay missed stages. A fresh page or expired cursor starts at the current PCB."""
    with _live_photo_lock:
        cursor = photo_cursor(_photo_sequence)
        stream, _, number = after.partition(":")
        sequence = int(number) if re.fullmatch(r"[0-9]{1,18}", number) else -1
        oldest = _photo_events[0]["sequence"] if _photo_events else _photo_sequence + 1
        reset = stream != _photo_stream or not oldest - 1 <= sequence <= _photo_sequence
        if reset:
            photos = [dict(_live_photo)] if _live_photo else []
        else:
            # Deleted inspections may leave gaps in the sequence.
            photos = [event for event in _photo_events if event["sequence"] > sequence]
        return {"cursor": cursor, "reset": reset, "photos": photos}


def notify_live_photo():
    try:
        notifications.publish("photo-progress-updated")
    except Exception:  # noqa: BLE001 - live updates must not affect inspections
        logger.exception("Could not notify dashboards of live progress")


def begin_live_photo(token: str, board_id: Optional[str]):
    with _live_photo_lock:
        # Keep in-flight snapshots independently of the bounded replay log.
        if _live_photo and _live_photo["phase"] not in _terminal_phases:
            _overlapping_photos[_live_photo["token"]] = dict(_live_photo)
        _live_photo.clear()
        _live_photo.update({"token": token, "phase": "identifying",
                            "identification_method": "selected" if board_id else "automatic",
                            "board_id": board_id, "inspection_id": None,
                            "decision": None, "error": None})
        record_photo_event(_live_photo)
    notify_live_photo()


def update_live_photo(token: Optional[str], phase: str, **details):
    if not token:
        return
    with _live_photo_lock:
        photo = _live_photo
        if photo.get("token") != token:
            # A second submission can arrive before the first one finishes.
            # Finish its stream without replacing the newest snapshot.
            photo = _overlapping_photos.get(token)
            if photo is None:
                return
        if phase == "error":
            details.setdefault("error_phase", photo.get("phase"))
        photo.update(phase=phase, **details)
        record_photo_event(photo)
        if phase in _terminal_phases:
            _overlapping_photos.pop(token, None)
    notify_live_photo()


@app.get("/photo-progress/live/current")
def get_live_photo():
    with _live_photo_lock:
        return dict(_live_photo) if _live_photo else {"phase": "idle"}

# Batch counts are deliberately transient: images remain in the existing
# browser queue and completed inspection records remain in DynamoDB.
_photo_batches: dict[str, dict] = {}
_inspection_batches: dict[str, tuple[str, int]] = {}
_photo_batches_lock = threading.Lock()


class PhotoBatchCreate(BaseModel):
    total: int = Field(ge=1, le=10000)


def notify_photo_batch_changed():
    try:
        notifications.publish("photo-batch-updated")
    except Exception:  # noqa: BLE001 - notifications never change inspection results
        logger.exception("Could not notify dashboards of photo batch update")


@app.post("/photo-progress/batches")
def create_photo_batch(request: PhotoBatchCreate):
    batch_id = uuid4().hex
    with _photo_batches_lock:
        # Bound temporary state without evicting batches whose inspections
        # have been linked and are still running.
        if len(_photo_batches) >= 100:
            active = {batch for batch, _ in _inspection_batches.values()}
            for old_id in list(_photo_batches):
                if old_id not in active:
                    del _photo_batches[old_id]
                    break
        _photo_batches[batch_id] = {"total": request.total, "completed": set()}
    notify_photo_batch_changed()
    return {"batch_id": batch_id, "total": request.total, "completed": 0}


@app.get("/photo-progress/batches/current")
def current_photo_batch():
    with _photo_batches_lock:
        if not _photo_batches:
            return {"batch_id": None, "total": 0, "completed": 0}
        batch_id = next(reversed(_photo_batches))
        batch = _photo_batches[batch_id]
        return {"batch_id": batch_id, "total": batch["total"], "completed": len(batch["completed"])}


def link_photo_batch_item(inspection_id: str, batch_id: Optional[str], item: Optional[int]):
    with _photo_batches_lock:
        batch = _photo_batches.get(batch_id) if batch_id else None
        if batch and item is not None and 0 <= item < batch["total"]:
            _inspection_batches[inspection_id] = (batch_id, item)


def complete_photo_batch_item(inspection_id: str):
    changed = False
    with _photo_batches_lock:
        linked = _inspection_batches.pop(inspection_id, None)
        if linked:
            batch = _photo_batches.get(linked[0])
            if batch:
                changed = linked[1] not in batch["completed"]
                batch["completed"].add(linked[1])
    if changed:
        notify_photo_batch_changed()


def discard_photo_batch_item(inspection_id: str):
    with _photo_batches_lock:
        _inspection_batches.pop(inspection_id, None)


def set_photo_progress(token: Optional[str], phase: str, **details):
    if not token:
        return
    now = time_module.monotonic()
    with _photo_progress_lock:
        for key, value in list(_photo_progress.items()):
            if now - value["updated"] > 3600:
                del _photo_progress[key]
        _photo_progress[token] = {"phase": phase, "updated": now, **details}


@app.get("/photo-progress/{token}")
def get_photo_progress(token: str):
    with _photo_progress_lock:
        progress = _photo_progress.get(token)
        if progress is not None and time_module.monotonic() - progress["updated"] > 3600:
            del _photo_progress[token]
            progress = None
        if progress is None:
            raise HTTPException(status_code=404, detail="Photo preparation has not started")
        return {key: value for key, value in progress.items() if key != "updated"}


@app.post("/inspections/from-photo", dependencies=[Depends(board_access)])
async def inspect_from_photo(
    request: Request,
    background_tasks: BackgroundTasks,
    file: UploadFile = File(...),
    width_mm: Optional[float] = Form(default=None),
    height_mm: Optional[float] = Form(default=None),
    board_id: Optional[str] = Form(default=None),
    progress_token: Optional[str] = Form(default=None, max_length=256),
    batch_id: Optional[str] = Form(default=None, max_length=64),
    batch_item: Optional[int] = Form(default=None, ge=0),
):
    # Photo analysis and cloud calls are blocking. Run the existing work in
    # a worker so progress and other requests can be served concurrently.
    progress_token = progress_token or uuid4().hex
    begin_live_photo(progress_token, board_id)
    set_photo_progress(progress_token, "identifying")
    try:
        response = await run_in_threadpool(
            lambda: asyncio.run(_inspect_from_photo(
                background_tasks, file, width_mm, height_mm, board_id, progress_token, batch_id, batch_item
            ))
        )
        # This firmware requires a legacy acknowledgement to wait for MQTT.
        # For an accepted stage-1 FAIL the comparison was skipped. Preserve
        # the actual identification in storage and never report a false MATCH.
        if (board_id and request.headers.get("content-type") ==
                "multipart/form-data; boundary=----InspectraESP32Boundary"
                and response.get("board_id") == board_id and response.get("inspection_id")):
            result = response["result"]
            if (response.get("failure_stage") == "identification" and response.get("failure_reason")
                    and result.get("method") != "photo check"):
                response["result"] = {**result, "result": "SKIPPED", "verification": "FAILED",
                                      "identification_result": result["result"]}
            elif response.get("resolved_board_id") == board_id and result["result"] == "MATCH":
                response["result"] = {**result, "result": "SKIPPED", "verification": "MATCH"}
        return response
    except Exception as exc:
        set_photo_progress(progress_token, "error")
        update_live_photo(progress_token, "error", error=str(exc))
        raise


# board_id of an inspection whose board no registered design matched.
UNIDENTIFIED_BOARD_ID = "UNIDENTIFIED"


def fail_unconfirmed_photo(background_tasks: BackgroundTasks, identification: dict,
                           board_image: np.ndarray, size_mm: tuple, photo: dict, warnings: list,
                           result_dict: dict, selected: Optional[dict],
                           reason: str, progress_token: Optional[str],
                           batch_id: Optional[str], batch_item: Optional[int]) -> dict:
    """
    Stage 1 could not confirm the PCB type of a photo: the photo check
    rejected it, the board was not identified (selected None), or it is
    not the selected type. An inspection is created as usual, with
    board_image (the board as found, else the photo) as its image and
    size_mm as its size when no type is selected, and run_inspection
    takes it straight to the result
    stage as FAIL with the reason (process_inspection skips the
    comparison and the AI). Saving, notifications, the MQTT result and
    sorting then work as for any other FAIL.
    """

    if selected is not None:
        design = selected
    else:
        # No design: the plan follows the board's proportions in the photo.
        width, height = size_mm
        design = {"board_id": UNIDENTIFIED_BOARD_ID, "width_mm": width, "height_mm": height}

    created = _create_inspection(InspectionCreate(board_id=design["board_id"]),
                                 whole_board=True, selected_design=design)
    inspection_id = created["inspection_id"]
    inspection = inspections[inspection_id]
    failure = {"failure_stage": "identification", "failure_reason": reason}
    with STATE_LOCK:
        inspection["identification_id"] = identification["identification_id"]
        inspection["_identity_failure"] = reason
        inspection.update(failure)
        inspection["_live_token"] = progress_token
        identification["inspection_id"] = inspection_id
    save_record("identification", identification)

    ok, encoded = cv2.imencode(".png", board_image)
    if not ok:
        raise HTTPException(status_code=500, detail="Could not encode the board image")
    add_region_image(
        inspection, 1, 0, encoded.tobytes(), ".png", time_module.perf_counter(),
        photo_metadata={"comparison_ppm": board_image.shape[1] / design["width_mm"]},
    )

    set_photo_progress(progress_token, "starting_inspection", regions_received=1, total_regions=1, inspection_id=inspection_id)
    update_live_photo(progress_token, "starting_inspection", inspection_id=inspection_id,
                      identification_result=result_dict.get("result"), **failure)
    link_photo_batch_item(inspection_id, batch_id, batch_item)
    run_inspection(inspection_id, background_tasks)

    return {
        **identification_response(identification),
        **failure,
        "board_preview": board_preview(board_image),
        "photo": photo,
        "inspection_id": inspection_id,
        # The selected type; none for an unidentified board.
        "board_id": selected["board_id"] if selected is not None else None,
        "warnings": list(warnings),
    }


# Long side, px, of a rejected photo kept as its FAIL inspection's image.
REJECTED_PHOTO_MAX_PX = 1600


async def rejected_photo_image(file: UploadFile) -> Optional[np.ndarray]:
    """The uploaded photo, at most REJECTED_PHOTO_MAX_PX on its long side,
    for a photo the photo check rejected; None if it cannot be decoded."""

    await file.seek(0)
    contents, _ = await read_and_validate_image(file)
    image = cv2.imdecode(np.frombuffer(contents, dtype=np.uint8), cv2.IMREAD_COLOR)
    if image is None:
        return None
    scale = REJECTED_PHOTO_MAX_PX / max(image.shape[:2])
    if scale < 1:
        image = cv2.resize(image, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    return image


async def _inspect_from_photo(
    background_tasks: BackgroundTasks,
    file: UploadFile,
    # The board's size, when known: then checked in mm against the
    # design's registered size, otherwise only its proportions are.
    width_mm: Optional[float] = None,
    height_mm: Optional[float] = None,
    # The PCB type the operator selected: used once identification
    # confirms it (old: identification was skipped).
    board_id: Optional[str] = None,
    progress_token: Optional[str] = None,
    batch_id: Optional[str] = None,
    batch_item: Optional[int] = None,
):
    """
    Finds and identifies the board in one photo. On a MATCH (to the
    selected board_id, when one is given), the complete board is mapped to
    the design's size and compared with its whole golden image in the
    background: poll GET /inspections/{inspection_id}. UNCERTAIN / UNKNOWN,
    or a selected type identification does not confirm, give an inspection
    that ends as FAIL with the reason (fail_unconfirmed_photo).
    Old: UNCERTAIN / UNKNOWN started nothing (inspection_id null), and a
    selected board_id skipped identification.
    """

    started = time_module.perf_counter()

    cloud_designs = current_designs()
    supplied_size = (width_mm, height_mm)
    design_aspect = None
    if board_id is not None:
        if board_id not in cloud_designs:
            raise HTTPException(status_code=404, detail="Registered PCB not found")
        selected = cloud_designs[board_id]
        # A selected design can use registration geometry on the first pass.
        # Still validate any measurements supplied with the upload.
        if supplied_size == (None, None):
            width_mm, height_mm = selected["width_mm"], selected["height_mm"]
        else:
            design_aspect = selected["width_mm"] / selected["height_mm"]
        if not (selected.get("golden") or {}).get("board_key"):
            # Checked before identification, which cannot confirm a design
            # without a golden image (same 409 as below).
            raise HTTPException(
                status_code=409,
                detail=f"{board_id} has no whole-board golden image; register it from a golden photo",
            )
    size_mismatch = False
    # The photo check's reason when it rejected the photo (FAIL below).
    photo_rejection = None
    try:
        analysis, contents, _ = await analyse_upload(file, width_mm, height_mm, allow_turns=True,
                                                    design_aspect=design_aspect)
    except HTTPException as exc:
        cause = exc.__cause__
        # Not a photo problem (e.g. an invalid typed size): still a 4xx.
        if not isinstance(cause, GoldenImageError) or cause.code == "invalid_value":
            raise
        if cause.code == "size_mismatch":
            if not (board_id is not None
                    and (width_mm, height_mm) == (selected["width_mm"], selected["height_mm"])):
                # A typed width and height disagree with the photo.
                raise
            # The photo's proportions do not match the selected design's
            # registered size: the board is not that type (FAIL below, no
            # longer a 422). Find the board again without a size, for its image.
            size_mismatch = True
            await file.seek(0)
            try:
                analysis, contents, _ = await analyse_upload(file, None, None, allow_turns=True)
            except HTTPException as again:
                if not isinstance(again.__cause__, GoldenImageError):
                    raise
                photo_rejection = str(again.__cause__)
        else:
            photo_rejection = str(cause)
        if photo_rejection is not None:
            rejected_image = await rejected_photo_image(file)
            if rejected_image is None:
                raise

    # Old logic, kept for reference: a selected PCB type skipped
    # identification and was trusted as it was.
    # if board_id is not None:
    #     # The operator chose the design: identification is skipped.
    #     result = None
    #     result_dict = {
    #         "result": "SKIPPED",
    #         "board_id": board_id,
    #         "confidence": None,
    #         "method": "operator selection",
    #         "reasons": [f"{board_id} selected by the operator; identification skipped"],
    #         "candidates": [],
    #     }
    # else:

    if photo_rejection is not None:
        # Nothing to identify: the photo check rejected the photo.
        result = None
        result_dict = {
            "result": "UNKNOWN",
            "board_id": None,
            "confidence": 0.0,
            "method": "photo check",
            "reasons": [photo_rejection],
            "candidates": [],
        }
    else:
        # New: identification always runs. A selected PCB type is used only
        # when identification confirms it (a MATCH to that same design).
        candidates = [board for board in cloud_designs.values() if (board.get("golden") or {}).get("board_key")]
        result = identify(
            image_boundary(analysis),
            analysis.board_px[0] / analysis.provisional_size()[0],
            [design_profile(board) for board in candidates],
            ID_SETTINGS,
            # A size taken from the selected design was not measured: only
            # the board's proportions are compared, as for an unselected photo.
            boundary_size_known=analysis.measured and supplied_size != (None, None),
            allow_turns=True,
        )
        result_dict = result.to_dict()

    # Why stage 1 FAILs the board (None: it goes on to the comparison).
    identity_failure = None
    if photo_rejection is not None:
        identity_failure = f"Photo rejected at stage 1: {photo_rejection}"
    elif board_id is not None:
        if size_mismatch:
            identity_failure = f"The board's proportions differ from the selected PCB type {board_id}."
        elif result.result != "MATCH":
            identity_failure = f"The incoming PCB could not be matched to the selected type {board_id}."
        elif result.board_id != board_id:
            identity_failure = f"The incoming PCB matches {result.board_id} instead of the selected type {board_id}."
    elif result.result != "MATCH":
        identity_failure = ("No registered golden reference matched this PCB." if result.result == "UNKNOWN"
                            else "No registered golden reference matched this PCB with enough confidence.")
    confirmed = board_id is not None and identity_failure is None

    identification_id = f"IDN-{uuid4().hex[:12].upper()}"
    identification = {
        "identification_id": identification_id,
        "source": "photo",
        "status": "done",
        "frames": {},
        "overview": None,
        "overview_key": None,
        "board_key": None,
        "photo_key": None,
        "result": result_dict,
        "matched_board": None,
        # Old: "resolved_board_id": board_id, and "resolved_at" whenever a
        # type was selected. Now only a selection identification confirmed.
        "resolved_board_id": board_id if confirmed else None,
        "resolved_at": current_time() if confirmed else None,
        "skipped_boards": sorted(
            board["board_id"] for board in cloud_designs.values() if not identifiable(board)
        ),
        "inspection_id": None,
        "timings": {"identification_ms": int((time_module.perf_counter() - started) * 1000)},
        "error": None,
        "created_at": current_time(),
        "completed_at": current_time(),
        "pending_files": [],
    }

    create_record("identification", identification)

    with STATE_LOCK:
        identifications[identification_id] = identification

    # Old logic, kept for reference: a selected type was always chosen, and
    # an unidentified photo stopped here with no inspection (inspection_id
    # null) until the operator selected the type or registered the design.
    # chosen = board_id if board_id is not None else (
    #     result.board_id if result.result == "MATCH" else None
    # )
    #
    # if chosen is None:
    #     set_photo_progress(progress_token, "not_identified")
    #     update_live_photo(progress_token, "not_identified", identification_result=result_dict.get("result"))
    #     return {
    #         **identification_response(identification),
    #         "board_preview": board_preview(analysis.board_image),
    #         "photo": analysis.to_dict(),
    #         "inspection_id": None,
    #         "warnings": list(analysis.warnings),
    #     }

    # New: an unidentified board, or one that is not the selected type, is
    # inspected as FAIL with the reason (no comparison, no AI).
    if identity_failure is not None:
        selected = cloud_designs[board_id] if board_id is not None else None
        if photo_rejection is not None:
            height_px, width_px = rejected_image.shape[:2]
            scale = PROVISIONAL_LONG_SIDE_MM / max(width_px, height_px)
            return fail_unconfirmed_photo(
                background_tasks, identification, rejected_image,
                (width_px * scale, height_px * scale), None, [],
                result_dict, selected, identity_failure, progress_token, batch_id, batch_item,
            )
        return fail_unconfirmed_photo(
            background_tasks, identification, analysis.board_image, analysis.provisional_size(),
            analysis.to_dict(), analysis.warnings, result_dict, selected,
            identity_failure, progress_token, batch_id, batch_item,
        )

    chosen = board_id if board_id is not None else result.board_id

    board = cloud_designs[chosen]
    ensure_working_board(board)

    if not (board.get("golden") or {}).get("board_key"):
        raise HTTPException(
            status_code=409,
            detail=f"{chosen} has no whole-board golden image; register it from a golden photo",
        )

    set_photo_progress(progress_token, "preparing_image")
    update_live_photo(progress_token, "preparing_image", board_id=chosen, board_name=board.get("board_name"))
    registered_size = (board["width_mm"], board["height_mm"])
    orientation = result.candidates[0] if result is not None else None
    if (width_mm, height_mm) != registered_size:
        # The identification crop can include protruding connectors. Locate
        # the board again on the original upload using the golden dimensions.
        analysis = await run_in_threadpool(_analyse_image, contents, *registered_size, True)
        orientation = None  # Verify orientation on the final crop.
    if supplied_size != registered_size:
        analysis.scale_source = "design"
    photo_metadata = {}
    image, detail_warnings = whole_board_photo(analysis, board, orientation, metadata=photo_metadata)

    with STATE_LOCK:
        identification["matched_board"] = board_response(board)

    created = _create_inspection(InspectionCreate(identification_id=identification_id),
                                 whole_board=True, selected_design=board)
    inspection = inspections[created["inspection_id"]]
    inspection["_live_token"] = progress_token

    ok, encoded = cv2.imencode(".png", image)
    if not ok:
        raise HTTPException(status_code=500, detail="Could not encode the board image")
    add_region_image(
        inspection, 1, 0, encoded.tobytes(), ".png",
        time_module.perf_counter(), photo_metadata=photo_metadata,
    )

    set_photo_progress(progress_token, "starting_inspection", regions_received=1, total_regions=1, inspection_id=created["inspection_id"])
    update_live_photo(progress_token, "starting_inspection", inspection_id=created["inspection_id"])
    link_photo_batch_item(created["inspection_id"], batch_id, batch_item)
    run_inspection(created["inspection_id"], background_tasks)

    return {
        **identification_response(identification),
        "board_preview": board_preview(analysis.board_image),
        "photo": analysis.to_dict(),
        "inspection_id": created["inspection_id"],
        "board_id": chosen,
        "warnings": list(dict.fromkeys([*analysis.warnings, *detail_warnings])),
    }


# ============================================================
# 15. GET INSPECTION DETAILS
# GET /inspections/{id}
# ============================================================

@app.get("/inspections/{inspection_id}")
def get_inspection(inspection_id: str):

    try:
        inspection = persistence.cloud_inspection(inspection_id)
    except RuntimeError as exc:
        logger.exception("Could not read inspection from cloud")
        raise HTTPException(status_code=503, detail="Could not read inspection from cloud") from exc
    if inspection is None:
        raise HTTPException(status_code=404, detail="Inspection not found")

    with STATE_LOCK:
        active = inspections.get(inspection_id)
        preview_key = active.get("_annotated_preview_key") if active else None
    preview_url = file_url(preview_key) if preview_key and local_path(preview_key).is_file() else None

    regions = [
        {
            "region_no": region["region_no"],
            "planned_x_mm": region["planned_x_mm"],
            "scan_x_mm": region["scan_x_mm"],
            "width_px": region["width_px"],
            "height_px": region["height_px"],
            "px_per_mm": region["px_per_mm"],
            "s3_key": region["s3_key"],
            "image_url": None if inspection.get("discard_input_image") and (inspection.get("stitched_image") or {}).get("status") == "uploaded" else file_url(region["s3_key"]),
            "uploaded_at": region["uploaded_at"]
        }
        for _, region in sorted(inspection["regions"].items())
    ]

    return {
        "inspection_id": inspection["inspection_id"],
        "comparison_mode": inspection.get("comparison_mode", "regions"),
        "board_id": inspection["board_id"],
        "identification_id": inspection.get("identification_id"),
        "board_offset_mm": inspection.get("board_offset_mm"),
        "status": inspection["status"],
        "regions_received": inspection["regions_received"],
        "total_regions": inspection["total_regions"],
        "decision": inspection["decision"],
        **display_failure(inspection),
        "defects": inspection["defects"],
        "failure_reasons": inspection.get("failure_reasons", []),
        "cv_candidates": inspection["cv_candidates"],
        "timings": inspection["timings"],
        "model_version": inspection["model_version"],
        "annotated_images": inspection["annotated_images"],
        "annotated_image_urls": [
            file_url(key) for key in inspection["annotated_images"]
        ],
        "annotated_preview_url": preview_url,
        "comparison_preview": inspection.get("comparison_preview"),
        "regions": regions,
        "scan_plan": inspection["plan"].to_dict(),
        "error": inspection["error"],
        "sorted_tray": inspection["sorted_tray"],
        "created_at": inspection["created_at"],
        "completed_at": inspection["completed_at"],
        "sorted_at": inspection["sorted_at"],
        "machine_logs": inspection.get("machine_logs"),
        "stitched_image": inspection.get("stitched_image")
    }


class HistoryReportRequest(BaseModel):
    inspection_ids: list[str] = Field(min_length=1)


@app.post("/inspections/report.pdf", response_class=Response, dependencies=[Depends(board_access)])
def download_history_report(request: HistoryReportRequest):
    # Preserve the filtered order and selection as they were when Download was clicked.
    try:
        history = persistence.cloud_inspections()
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail="Could not read inspections from cloud") from exc

    records = []
    for identifier in dict.fromkeys(request.inspection_ids):
        item = history.get(identifier)
        if not item or item["status"] != "done" or item["decision"] not in ("PASS", "FAIL"):
            raise HTTPException(status_code=409, detail="History changed. Refresh and retry the download.")
        records.append({**item, **display_failure(item)})

    def image_path(key):
        return cached_file(key) if goes_to_s3(key) else local_path(key)

    return Response(inspection_pdf(records, image_path), media_type="application/pdf", headers={
        "Content-Disposition": 'attachment; filename="Inspectra-History.pdf"',
        "Cache-Control": "private, no-store",
    })


# ============================================================
# 16. GET INSPECTION HISTORY
# GET /inspections
# ============================================================

@app.get("/inspections")
def get_inspections(

    board_id: Optional[str] = Query(default=None),

    decision: Optional[
        Literal["PASS", "FAIL"]
    ] = Query(default=None),

    from_date: Optional[str] = Query(
        default=None,
        alias="from"
    ),

    to_date: Optional[str] = Query(
        default=None,
        alias="to"
    ),

    # Optional paging of the (newest first) results; total counts all
    # inspections that match the filters.
    limit: Optional[int] = Query(default=None, ge=1, le=1000),
    offset: int = Query(default=0, ge=0)

):

    start = parse_query_datetime(from_date, end_of_day=False) if from_date else None

    end = parse_query_datetime(to_date, end_of_day=True) if to_date else None

    results = []

    try:
        cloud_records = persistence.cloud_inspections()
    except RuntimeError as exc:
        logger.exception("Could not read inspections from cloud")
        raise HTTPException(status_code=503, detail="Could not read inspections from cloud") from exc

    for item in cloud_records.values():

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
            **display_failure(item),
            "status": item["status"],
            "defect_count": len(item["defects"]),
            "model_version": item["model_version"],
            "created_at": item["created_at"]
        }
        for item in results[offset:offset + limit if limit else None]
    ]

    return {
        "inspections": history,
        "total": len(results)
    }


# ============================================================
# 17. RECORD PCB SEGREGATION
# POST /inspections/{id}/sorted
# ============================================================


@app.post("/inspections/{inspection_id}/sorted", dependencies=[Depends(board_access)])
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
            # Sorting happens once; only the log upload can be retried.
            raise HTTPException(
                status_code=409,
                detail=(
                    f"Already sorted into {inspection['sorted_tray']} tray; "
                    f"retry a failed log upload with POST /inspections/{inspection_id}/machine-logs"
                )
            )

        expected_tray = tray_for(inspection["decision"])

        if request.tray != expected_tray:
            raise HTTPException(
                status_code=400,
                detail=f"Expected tray: {expected_tray}"
            )

        inspection["sorted_tray"] = request.tray
        inspection["sorted_at"] = current_time()

        sorted_at = inspection["sorted_at"]
        decision = inspection["decision"]

    save_record("inspection", inspection)

    return {
        "inspection_id": inspection_id,
        "decision": decision,
        "sorted_tray": request.tray,
        "status": "sorting_recorded",
        "sorted_at": sorted_at,
        # Node CSVs are no longer generated.
        "machine_logs": None
    }


@app.post("/inspections/{inspection_id}/machine-logs", dependencies=[Depends(board_access)])
def retry_machine_logs(inspection_id: str):
    """
    Uploads the annotated stitched image again if it is not in S3 (node
    CSVs are no longer generated; the path is kept for the dashboard).
    """

    with STATE_LOCK:
        inspection = get_inspection_or_404(inspection_id)

        if inspection["status"] != "done":
            raise HTTPException(
                status_code=409,
                detail="Machine logs are generated once the inspection is done"
            )

    # The stitched image too, unless it is already in S3.
    stitched = inspection.get("stitched_image") or {}
    if stitched.get("status") != "uploaded":
        stitched = upload_stitched_image(inspection)

    return {
        "inspection_id": inspection_id,
        "machine_logs": None,
        "stitched_image": stitched,
    }


# ============================================================
# 18. DASHBOARD STATISTICS
# GET /stats
# ============================================================

@app.get("/stats")
def get_stats():

    try:
        cloud_records = persistence.cloud_inspections()
    except RuntimeError as exc:
        logger.exception("Could not read inspection statistics from cloud")
        raise HTTPException(status_code=503, detail="Could not read inspection statistics from cloud") from exc

    completed = [
        item for item in cloud_records.values()
        if item["status"] == "done"
    ]

    decision_counts = {"PASS": 0, "FAIL": 0}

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
        "defects_by_class": defects_by_class,
        "defects_by_region": defects_by_region,
        "average_inspection_time_ms": average_time
    }


ANALYTICS_MAX_POINTS = 1500


@app.get("/analytics")
def get_analytics():
    """
    Read-only quality summary per PCB type, from the same completed
    inspection records as /stats: decisions, defect classes, where defects
    are on the board (box centres as fractions of the board's width and
    height) and average processing times.
    """

    try:
        cloud_records = persistence.cloud_inspections()
        cloud_board_records = persistence.cloud_boards()
    except RuntimeError as exc:
        logger.exception("Could not read analytics from cloud")
        raise HTTPException(status_code=503, detail="Could not read analytics from cloud") from exc

    summaries: dict = {}
    completed = sorted(
        (item for item in cloud_records.values() if item.get("status") == "done"),
        key=lambda item: item.get("created_at") or "", reverse=True,
    )

    for inspection in completed:
        board_id = inspection.get("board_id")
        board = cloud_board_records.get(board_id) or boards.get(board_id) or {}
        summary = summaries.setdefault(board_id, {
            "board_id": board_id,
            "board_name": board.get("board_name"),
            "width_mm": board.get("width_mm"),
            "height_mm": board.get("height_mm"),
            "inspected": 0, "pass": 0, "fail": 0, "defects": 0,
            "defects_by_class": {name: 0 for name in DEFECT_CLASSES},
            "timings_ms": {"comparison": 0.0, "ai": 0.0, "total": 0.0, "count": 0},
            "defect_points": [],
            "last_inspected_at": None,
        })
        summary["inspected"] += 1
        summary["last_inspected_at"] = summary["last_inspected_at"] or inspection.get("created_at")
        decision = inspection.get("decision")
        if decision in ("PASS", "FAIL"):
            summary[decision.lower()] += 1

        width, height = summary["width_mm"], summary["height_mm"]
        for defect in inspection.get("defects") or []:
            summary["defects"] += 1
            name = defect.get("class")
            if name in summary["defects_by_class"]:
                summary["defects_by_class"][name] += 1
            box = defect.get("bbox_mm")
            if box and width and height and len(summary["defect_points"]) < ANALYTICS_MAX_POINTS:
                x = (box[0] + box[2]) / 2 / width
                y = (box[1] + box[3]) / 2 / height
                if 0 <= x <= 1 and 0 <= y <= 1:
                    summary["defect_points"].append([round(x, 4), round(y, 4), name])

        timings = inspection.get("timings") or {}
        if timings.get("total_inspection_ms") is not None:
            totals = summary["timings_ms"]
            totals["comparison"] += timings.get("cv_inspection_ms") or 0
            totals["ai"] += timings.get("ai_inspection_ms") or 0
            totals["total"] += timings.get("total_inspection_ms") or 0
            totals["count"] += 1

    result = []
    for summary in summaries.values():
        totals = summary["timings_ms"]
        count = totals.pop("count")
        summary["timings_ms"] = {
            key: round(value / count, 1) if count else None for key, value in totals.items()
        }
        summary["timed_inspections"] = count
        result.append(summary)

    result.sort(key=lambda item: -item["inspected"])
    return {"boards": result, "total_inspections": len(completed)}


# ============================================================
# 19. STARTUP RECOVERY AND BACKGROUND RETRIES
# ============================================================

INTERRUPTED = (
    "Interrupted: the backend stopped while this {what} was being processed. "
    "Nothing was concluded from it."
)

# How long a failed automatic log upload waits before the next try.
LOG_RETRY_INTERVAL_S = 300
MAINTENANCE_INTERVAL_S = 30

_log_attempts: dict[str, float] = {}


def recover_state() -> dict:
    """
    Rebuilds the record cache from DynamoDB (boards, inspections,
    identifications; paginated scans) and settles what a crash or
    restart left unfinished:

    - inspections still "inspecting" become "error" with an explanation;
      they are not rerun automatically. A retry requires the input image
      to still be available on the backend.
    - identifications still "processing" become "failed" the same way.
    - failed annotated-image uploads and other pending files are retried
      by background maintenance.

    Records already in the cache are kept as they are (they may hold
    changes not yet saved). Raises RuntimeError if DynamoDB cannot be
    read.
    """

    loaded = {kind: persistence.load_all(kind) for kind in ("board", "inspection", "identification")}

    with STATE_LOCK:
        # A new design must not inherit a deleted design's history.
        TAKEN_BOARD_IDS.update(row["board_id"] for row in loaded["inspection"].values())
        for kind, cache in (("board", boards), ("inspection", inspections),
                            ("identification", identifications)):
            for record_id, record in loaded[kind].items():
                cache.setdefault(record_id, record)

    interrupted = []

    for inspection in list(inspections.values()):

        if inspection["status"] != "inspecting":
            continue

        inspection_id = inspection["inspection_id"]
        error = INTERRUPTED.format(what="inspection") + (
            f" Its region images are stored; run it again with POST /inspections/{inspection_id}/run."
        )

        with STATE_LOCK:
            inspection["status"] = "error"
            inspection["error"] = error

        save_record("inspection", inspection)

        interrupted.append(inspection_id)

    interrupted_identifications = []

    for identification in list(identifications.values()):

        if identification["status"] != "processing":
            continue

        with STATE_LOCK:
            identification["status"] = "failed"
            identification["error"] = INTERRUPTED.format(what="identification") + " Sweep the board again."
            identification["completed_at"] = current_time()

        save_record("identification", identification)
        interrupted_identifications.append(identification["identification_id"])

    summary = {
        "boards": len(boards),
        "inspections": len(inspections),
        "identifications": len(identifications),
        "interrupted_inspections": interrupted,
        "interrupted_identifications": interrupted_identifications,
        "memory_only": persistence.unavailable(),
        "pending_stitched_images": pending_stitched_images(),
        "records_with_pending_files": [
            record.get("inspection_id") or record.get("identification_id") or record.get("board_id")
            for record in records_with_pending_files()
        ],
        "recovered_at": current_time(),
    }

    STORAGE_STATUS.update({"loaded": True, "error": None, "recovery": summary})

    logger.info("Recovered from DynamoDB: %s", summary)

    return summary


def pending_stitched_images() -> list:
    """Completed inspections whose annotated stitched image is not in S3."""

    return sorted(
        inspection["inspection_id"]
        for inspection in list(inspections.values())
        if inspection["status"] == "done"
        and (inspection.get("stitched_image") or {}).get("content") == "annotated"
        and inspection["stitched_image"]["status"] == "failed"
    )


def records_with_pending_files() -> list:
    return [
        record
        for cache in (boards, inspections, identifications)
        for record in list(cache.values())
        if record.get("pending_files")
    ]


def retry_pending_work(force: bool = False) -> dict:
    # An upload retry must not re-create files or records during a deletion.
    with contextmanager(board_access)():
        return _retry_pending_work(force)


def _retry_pending_work(force: bool) -> dict:
    """
    One round of retries: unsaved record changes, file uploads and
    annotated stitched images (each inspection at most every
    LOG_RETRY_INTERVAL_S unless force). Safe to repeat: uploads overwrite
    the same S3 keys and records are written newest-version-wins.
    """

    unsaved = persistence.flush_dirty()

    # Retry cleanup after a temporary DynamoDB/S3 failure or process restart.
    for inspection in list(inspections.values()):
        if inspection.get("discard_input_image") and (inspection.get("stitched_image") or {}).get("status") == "uploaded":
            cleanup_uploaded_inspection_input(inspection)

    files = 0
    for record in records_with_pending_files():
        kind = (
            "inspection" if "inspection_id" in record and "plan" in record and "regions" in record
            else "identification" if "identification_id" in record
            else "board"
        )
        files += upload_pending_files(kind, record)

    retried = []
    now = time_module.monotonic()

    for inspection_id in pending_stitched_images():
        if not force and now - _log_attempts.get(inspection_id, -1e9) < LOG_RETRY_INTERVAL_S:
            continue
        _log_attempts[inspection_id] = now
        upload_stitched_image(inspections[inspection_id])
        retried.append(inspection_id)

    return {"unsaved_records": unsaved, "pending_files": files, "stitched_images_retried": retried}


def maintenance_loop(stop: threading.Event) -> None:
    """Loads the records if startup could not, then retries pending work."""

    last_cache_sweep = time_module.monotonic() - ANNOTATED_CACHE_SWEEP_INTERVAL_S
    while not stop.wait(MAINTENANCE_INTERVAL_S):
        try:
            if not STORAGE_STATUS["loaded"]:
                recover_state()
            try:
                retry_pending_work()
            except HTTPException as exc:
                if exc.status_code == 409:
                    continue  # Deletion owns storage until the next maintenance pass.
                raise
            now = time_module.monotonic()
            if STORAGE_STATUS["loaded"] and now - last_cache_sweep >= ANNOTATED_CACHE_SWEEP_INTERVAL_S:
                last_cache_sweep = now
                cleanup_annotated_image_cache()
        except Exception as exc:  # noqa: BLE001 - keep retrying
            STORAGE_STATUS["error"] = str(exc)
            logger.warning("Background storage maintenance failed: %s", exc)


_maintenance_stop = threading.Event()


def on_startup() -> None:
    """Recovery when the server starts (uvicorn; not in plain TestClient use)."""

    try:
        recover_state()
    except Exception as exc:  # noqa: BLE001 - the API still starts
        STORAGE_STATUS.update({"loaded": False, "error": str(exc)})
        logger.error("Could not load records from DynamoDB (retrying): %s", exc)

    # Previously pending uploads are retried at once, in the background.
    def first_round():
        try:
            retry_pending_work(force=True)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Retry of pending work failed: %s", exc)

    threading.Thread(target=first_round, name="inspectra-recovery", daemon=True).start()
    threading.Thread(
        target=maintenance_loop, args=(_maintenance_stop,),
        name="inspectra-maintenance", daemon=True,
    ).start()

    # AWS IoT Core MQTT (off unless INSPECTRA_IOT_ENABLED=1); connects in
    # the background, never blocks startup.
    iot_mqtt.link.start()


def on_shutdown() -> None:
    _maintenance_stop.set()
    iot_mqtt.link.stop()
    remaining = persistence.flush_dirty()
    if remaining:
        logger.error("%d record change(s) could not be saved to DynamoDB before shutdown", remaining)


app.router.on_startup.append(on_startup)
app.router.on_shutdown.append(on_shutdown)
