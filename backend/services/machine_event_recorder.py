"""
Builds machine-node events and saves them to DynamoDB without ever
breaking the inspection workflow.

These events describe backend workflow steps (an inspection accepted,
an image received, processing started...), not signals read from
sensors, cameras, motors or actuators. Every event the backend records
itself says so in its details ("source": "backend_workflow").

Reliability:
- Timestamps are UTC with microseconds and strictly increasing within
  the process, so event_key (timestamp#event_id) sorts in the order the
  events happened.
- A failed write is logged and kept in memory as pending. It is retried
  with the same event_id and event_key, and the conditional put in
  save_machine_event makes the retry idempotent: an event is never stored
  twice. Pending events live in memory only, so they are lost if the
  backend restarts before DynamoDB is reachable again (as are the
  in-memory inspections themselves).
"""

import logging
import threading
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from backend.aws import dynamodb_client

logger = logging.getLogger("inspectra.machine_events")

NODE_IDS = ("input", "camera", "conveyor", "tray")
STATUSES = ("STARTED", "SUCCESS", "FAILED")

_lock = threading.Lock()
_last_time = datetime.min.replace(tzinfo=timezone.utc)
_pending: dict[str, list[dict]] = {}


def utc_timestamp() -> str:
    """UTC now, e.g. 2026-12-09T10:31:00.123456Z, never repeating."""

    global _last_time

    with _lock:
        now = datetime.now(timezone.utc)
        if now <= _last_time:
            now = _last_time + timedelta(microseconds=1)
        _last_time = now

    return now.strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def build_event(inspection_id: str, node_id: str, operation: str,
                status: str, details: dict | None = None) -> dict:
    """A new event with its own event_id and timestamp."""

    if node_id not in NODE_IDS:
        raise ValueError(f"Invalid machine node ID: {node_id}")
    if status not in STATUSES:
        raise ValueError(f"Invalid event status: {status}")

    return {
        "inspection_id": inspection_id,
        "event_id": f"MEV-{uuid4().hex.upper()}",
        "node_id": node_id,
        "timestamp": utc_timestamp(),
        "operation": operation,
        "status": status,
        "details": dict(details or {}),
    }


def _save(event: dict) -> bool:
    """True once the event is in DynamoDB (now or by an earlier attempt)."""

    try:
        # False means an identical event_key exists: an earlier attempt
        # that timed out on the way back actually succeeded.
        dynamodb_client.save_machine_event(event)
        return True
    except Exception as error:  # noqa: BLE001 - logging must not break the workflow
        logger.error(
            "Machine event %s (%s/%s) for %s not saved: %s",
            event["event_id"], event["node_id"], event["operation"],
            event["inspection_id"], error,
        )
        return False


def record_event(inspection_id: str, node_id: str, operation: str,
                 status: str = "SUCCESS", details: dict | None = None) -> dict:
    """
    Records one backend workflow event. Never raises: on failure the event
    is kept as pending for flush_pending. Returns the event with "saved".
    """

    event = build_event(
        inspection_id, node_id, operation, status,
        {"source": "backend_workflow", **(details or {})},
    )

    # Earlier failures first, so DynamoDB keeps the events in order.
    flush_pending(inspection_id)

    saved = _save(event)

    if not saved:
        with _lock:
            _pending.setdefault(inspection_id, []).append(event)

    return {**event, "saved": saved}


def flush_pending(inspection_id: str) -> int:
    """Retries this inspection's unsaved events; returns how many remain."""

    with _lock:
        events = _pending.pop(inspection_id, [])

    remaining = [event for event in events if not _save(event)]

    if remaining:
        with _lock:
            # Events recorded meanwhile stay after the older ones.
            _pending[inspection_id] = remaining + _pending.get(inspection_id, [])

    with _lock:
        return len(_pending.get(inspection_id, []))


def pending_count(inspection_id: str) -> int:
    with _lock:
        return len(_pending.get(inspection_id, []))


def clear_pending() -> None:
    """Forgets every pending event (tests)."""

    with _lock:
        _pending.clear()
