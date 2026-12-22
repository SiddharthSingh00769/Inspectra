"""
DynamoDB is the source of truth for boards, inspections and
identifications. main.py keeps the records it works on in dictionaries,
but only as a cache: every change is written here, and the cache is
rebuilt from DynamoDB when the backend starts (load_all).

Writes:
- create() is for new records: conditional (never replaces an existing
  record with the same ID) and strict (raises, nothing is kept to retry),
  so the API can refuse what it could not store.
- save() is for changes to an existing record. A failed write is logged
  and the record is kept as "dirty"; flush_dirty() (called before every
  write and by a background thread) writes it again, always from its
  current state, so the newest version wins and nothing is duplicated.
  With strict=True the failure is also raised.
- Every write carries record_version, incremented per change. DynamoDB
  only accepts a version newer than the stored one, so a delayed retry
  can never overwrite a later change.
"""

import json
import logging
import os
import tempfile
import threading
from dataclasses import fields

from backend.aws import dynamodb_client, s3_client
from backend.aws.dynamodb_client import AlreadyExists, TableMissing, to_dynamodb
from backend.services.verdict import normalize_verdict
from inspection.scan_plan import CameraConfig, ScanPlan, ScanRegion


def plan_from_dict(data: dict) -> ScanPlan:
    """The scan plan exactly as ScanPlan.to_dict wrote it to the database,
    not planned again with today's camera calibration."""

    camera_fields = {field.name for field in fields(CameraConfig)}
    camera = {key: value for key, value in data["camera"].items() if key in camera_fields}
    camera["resolution_px"] = tuple(int(v) for v in camera["resolution_px"])

    return ScanPlan(
        board_width_mm=float(data["board_width_mm"]),
        board_height_mm=float(data["board_height_mm"]),
        total_regions=int(data["total_regions"]),
        step_mm=float(data["step_mm"]),
        overlap=float(data["overlap"]),
        camera=CameraConfig(**camera),
        regions=tuple(
            ScanRegion(
                region_no=int(region["region_no"]),
                x_mm=float(region["x_mm"]),
                width_mm=float(region["width_mm"]),
                overlap_with_previous=float(region["overlap_with_previous"]),
                min_width_px=int(region["min_width_px"]),
                min_height_px=int(region["min_height_px"]),
                canonical_width_px=int(region["canonical_width_px"]),
                canonical_height_px=int(region["canonical_height_px"]),
            )
            for region in data["regions"]
        ),
    )

logger = logging.getLogger("inspectra.persistence")

# kind -> (table attribute name in dynamodb_client, key, int-keyed maps)
KINDS = {
    "board": ("BOARDS_TABLE", "board_id", ("references",)),
    "inspection": ("INSPECTIONS_TABLE", "inspection_id", ("regions",)),
    "identification": ("IDENTIFICATIONS_TABLE", "identification_id", ("frames",)),
}

# Fields every stored record of a kind must have to be used after a restart.
REQUIRED = {
    "board": ("board_id", "board_name", "width_mm", "height_mm", "plan", "references",
              "status", "created_at"),
    "inspection": ("inspection_id", "board_id", "status", "plan", "regions",
                   "total_regions", "created_at"),
    "identification": ("identification_id", "status", "frames", "created_at"),
}


class PersistenceError(RuntimeError):
    """The record could not be written to DynamoDB."""


# Kinds that may run without a table: their records are then kept in
# memory only (reported by unavailable() and GET /health), never
# reported as saved. Boards and inspections always need theirs.
OPTIONAL_KINDS = {"identification"}

_unavailable: dict[str, str] = {}


def mark_unavailable(kind: str, reason: str) -> None:
    if kind not in OPTIONAL_KINDS:
        raise ValueError(f"{kind} records cannot run without DynamoDB")
    if kind not in _unavailable:
        logger.error("%s records are kept in memory only (not persisted): %s", kind, reason)
    _unavailable[kind] = reason
    with _lock:
        for key in [key for key in _dirty if key[0] == kind]:
            del _dirty[key]


def unavailable() -> dict:
    """{kind: reason} of the kinds kept in memory only."""
    return dict(_unavailable)


def reset_availability() -> None:
    """Forgets which kinds were unavailable (tests, or after the table is created)."""
    _unavailable.clear()


def _check_table(kind: str) -> bool:
    """False when this kind is memory-only (no table name configured, or
    the table was found missing)."""

    if kind in _unavailable:
        return False
    if kind in OPTIONAL_KINDS and not table_name(kind):
        mark_unavailable(kind, "no table configured")
        return False
    return True


def _missing(kind: str, exc: Exception) -> bool:
    """A TableMissing for an optional kind: switch it to memory-only."""

    if isinstance(exc, TableMissing) and kind in OPTIONAL_KINDS:
        mark_unavailable(kind, str(exc))
        return True
    return False


# Guards the records while they are copied (main.py passes STATE_LOCK).
_state_lock = threading.RLock()
_lock = threading.Lock()
_dirty: dict[tuple[str, str], dict] = {}


def configure(state_lock) -> None:
    global _state_lock
    _state_lock = state_lock


def table_name(kind: str) -> str:
    return getattr(dynamodb_client, KINDS[kind][0])


def key_name(kind: str) -> str:
    return KINDS[kind][1]


# ------------------------------------------------------------
# Record <-> item
# ------------------------------------------------------------

def to_item(kind: str, record: dict) -> dict:
    """The record as a DynamoDB item. Keys starting with "_" are caches
    rebuilt on demand (e.g. a board's identification profile)."""

    item = {}

    for name, value in record.items():

        if name.startswith("_"):
            continue

        if name == "plan" and isinstance(value, ScanPlan):
            value = value.to_dict()
        elif name in KINDS[kind][2] and isinstance(value, dict):
            value = {str(number): entry for number, entry in value.items()}

        item[name] = value

    return to_dynamodb(item)


# DynamoDB refuses items over 400 KB. Above this (with margin for the
# attribute names and number encoding) the largest fields are moved to
# S3 as JSON, {kind}s/{id}/record/{field}.json, and the item keeps
# {"__s3_json__": key} in their place.
ITEM_LIMIT_BYTES = 350_000
S3_REF = "__s3_json__"


def _plain(value):
    """Decimals back to int / float, for JSON."""
    return dynamodb_client.convert_decimals(value)


def item_size(item: dict) -> int:
    """Approximate stored size of an item, bytes (JSON of its values)."""
    return len(json.dumps(_plain(item), default=str).encode("utf-8"))


def _record_key(kind: str, record_id: str, field: str) -> str:
    return f"{kind}s/{record_id}/record/{field}.json"


def _upload_json(key: str, value) -> None:
    handle, path = tempfile.mkstemp(suffix=".json")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            json.dump(_plain(value), stream, default=str)
        s3_client.upload_file(path, key)
    finally:
        os.unlink(path)


def _download_json(key: str):
    handle, path = tempfile.mkstemp(suffix=".json")
    os.close(handle)
    try:
        s3_client.download_file(key, path)
        with open(path, encoding="utf-8") as stream:
            return json.load(stream)
    finally:
        os.unlink(path)


def offload_large_fields(kind: str, item: dict) -> dict:
    """
    The item, with its largest fields moved to S3 until it fits under
    ITEM_LIMIT_BYTES. Raises RuntimeError when an upload fails (the
    record is then not saved, and retried like any failed write).
    """

    if item_size(item) <= ITEM_LIMIT_BYTES:
        return item

    item = dict(item)
    record_id = item[key_name(kind)]
    fields = sorted(
        (name for name in item if name not in (key_name(kind), "record_version")),
        key=lambda name: -item_size({name: item[name]}),
    )

    for name in fields:
        if item_size(item) <= ITEM_LIMIT_BYTES:
            break
        key = _record_key(kind, record_id, name)
        try:
            _upload_json(key, item[name])
        except Exception as exc:  # noqa: BLE001 - reported as a failed write
            raise RuntimeError(f"Could not move {name} of {kind} {record_id} to S3: {exc}") from exc
        item[name] = {S3_REF: key}
        logger.info("%s %s: %s stored in S3 (%s), item too large for DynamoDB",
                    kind, record_id, name, key)

    if item_size(item) > ITEM_LIMIT_BYTES:
        raise RuntimeError(f"{kind} {record_id} is too large for DynamoDB even with its fields in S3")

    return item


def load_offloaded_fields(item: dict) -> dict:
    """The item with fields stored in S3 read back. Raises RuntimeError
    when S3 cannot be read (the load is then retried, never guessed)."""

    resolved = dict(item)
    for name, value in item.items():
        if isinstance(value, dict) and set(value) == {S3_REF}:
            try:
                resolved[name] = _download_json(value[S3_REF])
            except Exception as exc:  # noqa: BLE001
                raise RuntimeError(f"Could not read {value[S3_REF]} from S3: {exc}") from exc
    return resolved


def from_item(kind: str, item: dict):
    """The record from a stored item, or None if it is not a complete
    record of this kind (e.g. a test item someone wrote to the table).
    Fields moved to S3 (offload_large_fields) are read back; RuntimeError
    if S3 cannot be read."""

    item = load_offloaded_fields(item)

    missing = [name for name in REQUIRED[kind] if name not in item]

    if missing:
        logger.warning(
            "Skipping %s %s in %s: missing %s",
            kind, item.get(key_name(kind)), table_name(kind), ", ".join(missing),
        )
        return None

    record = dict(item)

    try:
        record["plan"] = plan_from_dict(item["plan"]) if item.get("plan") else None

        for name in KINDS[kind][2]:
            record[name] = {int(number): entry for number, entry in (item.get(name) or {}).items()}

    except (KeyError, TypeError, ValueError) as exc:
        logger.warning("Skipping %s %s: unreadable (%s)", kind, item.get(key_name(kind)), exc)
        return None

    return normalize_verdict(record) if kind == "inspection" else record


# ------------------------------------------------------------
# Writes
# ------------------------------------------------------------

def _snapshot(kind: str, record: dict) -> dict:
    with _state_lock:
        record["record_version"] = int(record.get("record_version") or 0) + 1
        item = to_item(kind, record)
    # Outside the lock: may upload large fields to S3.
    return offload_large_fields(kind, item)


def create(kind: str, record: dict) -> None:
    """
    Stores a new record. Raises AlreadyExists when a record with its ID
    is already stored, PersistenceError when DynamoDB failed.
    """

    if not _check_table(kind):
        return

    try:
        item = _snapshot(kind, record)
        dynamodb_client.put_record(
            table_name(kind), item, key_name(kind), only_if_new=True
        )
    except AlreadyExists:
        raise
    except RuntimeError as exc:
        if _missing(kind, exc):
            return
        raise PersistenceError(str(exc)) from exc


def _write(kind: str, record: dict) -> None:
    item = _snapshot(kind, record)
    try:
        dynamodb_client.put_record(
            table_name(kind), item, key_name(kind), newer_than_stored=True
        )
    except AlreadyExists:
        # A newer version is already stored: nothing to do.
        pass


def save(kind: str, record: dict, strict: bool = False) -> bool:
    """Writes a changed record; see the module docstring. True if stored."""

    flush_dirty()

    if not _check_table(kind):
        return False

    record_id = record[key_name(kind)]

    try:
        _write(kind, record)
    except RuntimeError as exc:
        if _missing(kind, exc):
            return False
        logger.error("%s %s not saved to DynamoDB (will retry): %s", kind, record_id, exc)
        with _lock:
            _dirty[(kind, record_id)] = record
        if strict:
            raise PersistenceError(str(exc)) from exc
        return False

    with _lock:
        _dirty.pop((kind, record_id), None)

    return True


def flush_dirty() -> int:
    """Writes every record whose last save failed; returns how many remain."""

    with _lock:
        pending = list(_dirty.items())

    for (kind, record_id), record in pending:
        try:
            _write(kind, record)
        except RuntimeError as exc:
            if _missing(kind, exc):
                continue
            logger.warning("Retry of %s %s failed: %s", kind, record_id, exc)
            continue
        with _lock:
            if _dirty.get((kind, record_id)) is record:
                del _dirty[(kind, record_id)]

    with _lock:
        return len(_dirty)


def dirty_count() -> int:
    with _lock:
        return len(_dirty)


def forget(kind: str, record_id: str) -> None:
    """Drops a record from the retry list (a create that was undone)."""

    with _lock:
        _dirty.pop((kind, record_id), None)


def clear_dirty() -> None:
    """Forgets every unsaved change (tests)."""

    with _lock:
        _dirty.clear()


def delete(kind: str, record_id: str) -> None:
    """Undoes a create of this request (e.g. a registration that failed
    half way). Never used on data created elsewhere."""

    forget(kind, record_id)
    if not _check_table(kind):
        return
    dynamodb_client.delete_record(table_name(kind), {key_name(kind): record_id})


# ------------------------------------------------------------
# Reads
# ------------------------------------------------------------

def load_all(kind: str) -> dict:
    """{id: record} of every usable stored record (paginated scan)."""

    records = {}

    if not _check_table(kind):
        return records

    try:
        items = dynamodb_client.scan_all(table_name(kind))
    except RuntimeError as exc:
        if _missing(kind, exc):
            return records
        raise

    for item in items:
        record = from_item(kind, item)
        if record is not None:
            records[record[key_name(kind)]] = record

    return records


def cloud_records(kind: str) -> dict:
    """Read board or inspection records independently of the working cache.

    A strongly consistent read makes externally deleted or updated items
    visible on subsequent reads. A scan is not a transactional snapshot.
    Storage errors propagate to the caller instead of serving stale data.
    """
    if kind not in ("board", "inspection"):
        raise ValueError("Unsupported cloud record kind")
    items = dynamodb_client.scan_all(table_name(kind), consistent_read=True)
    records = {}
    for item in items:
        record = from_item(kind, item)
        if record is not None:
            records[record[key_name(kind)]] = record
    return records


def cloud_inspections() -> dict:
    return cloud_records("inspection")


def cloud_boards() -> dict:
    return cloud_records("board")


def cloud_inspection(record_id: str):
    """Read one inspection from DynamoDB; None means it does not exist."""
    item = dynamodb_client.get_record(
        table_name("inspection"), {"inspection_id": record_id}, consistent_read=True
    )
    return from_item("inspection", item) if item is not None else None


def fetch(kind: str, record_id: str):
    """One stored record, or None (also when DynamoDB cannot be read)."""

    if not _check_table(kind):
        return None

    try:
        item = dynamodb_client.get_record(table_name(kind), {key_name(kind): record_id})
    except RuntimeError as exc:
        _missing(kind, exc)
        logger.error("Could not read %s %s: %s", kind, record_id, exc)
        return None

    if item is None:
        return None

    try:
        return from_item(kind, item)
    except RuntimeError as exc:
        logger.error("Could not read %s %s: %s", kind, record_id, exc)
        return None
