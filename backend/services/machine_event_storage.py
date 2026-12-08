
"""
Builds an inspection's four node CSVs from DynamoDB and uploads them to

    s3://<bucket>/inspections/{inspection_id}/{node}_log.csv

Safe to run again: the files are rebuilt from DynamoDB each time and
overwrite the same keys, so a retry after a failed or partial upload
never duplicates or mixes data. Runs for the same inspection are
serialised.
"""

import logging
import threading
from collections import Counter
from pathlib import Path

from backend.aws import s3_client
from backend.aws.dynamodb_client import get_inspection_events
from backend.services import machine_event_recorder
from backend.services.machine_event_csv import (
    NODE_IDS,
    check_inspection_id,
    generate_node_csvs,
)

logger = logging.getLogger("inspectra.machine_events")

S3_LOG_PREFIX = "inspections"
DEFAULT_OUTPUT_DIR = "storage/machine_logs"

# The backend workflow events each node should have once a board has
# been inspected. Missing ones are reported, not invented. pcb_sorted
# (tray) is added only if the sort is recorded, so it is not required.
EXPECTED_OPERATIONS = {
    "input": ["inspection_created"],
    "camera": [
        "image_captured",
        "inspection_processing_started",
        "inspection_processing_completed",
    ],
    "conveyor": ["conveyor_started", "conveyor_stopped"],
    "tray": ["tray_assigned"],
}

_locks: dict[str, threading.Lock] = {}
_locks_guard = threading.Lock()


class MachineLogError(RuntimeError):
    """The logs could not be generated (events missing from DynamoDB)."""


def _inspection_lock(inspection_id: str) -> threading.Lock:
    with _locks_guard:
        return _locks.setdefault(inspection_id, threading.Lock())


def s3_key(inspection_id: str, node_id: str) -> str:
    return f"{S3_LOG_PREFIX}/{inspection_id}/{node_id}_log.csv"


def missing_operations(events: list) -> list:
    """Expected "node:operation" pairs that have no event."""

    present = {(event.get("node_id"), event.get("operation")) for event in events}

    return [
        f"{node_id}:{operation}"
        for node_id, operations in EXPECTED_OPERATIONS.items()
        for operation in operations
        if (node_id, operation) not in present
    ]


def generate_and_upload_machine_logs(inspection_id: str,
                                     output_dir: str = DEFAULT_OUTPUT_DIR):
    """
    Generate four node-wise CSV files and upload them to S3.

    Every file is attempted, so one failure does not hide the others.
    Returns:
      status          "uploaded"   all four files are in S3 and every
                                   expected event is present;
                      "incomplete" all four are in S3 but expected
                                   events are missing (listed);
                      "failed"     at least one upload failed (listed).
      uploaded_files  {node: {local_path, s3_key, s3_uri, events}} for
                      the files that really reached S3;
      failed_files    {node: error};
      total_files     len(uploaded_files);
      event_counts    {node: events in its CSV};
      missing_events  ["node:operation", ...].

    Raises MachineLogError when events of this inspection could not be
    saved to DynamoDB (nothing is generated: the CSVs would be missing
    them), and RuntimeError when DynamoDB cannot be read.
    """

    check_inspection_id(inspection_id)

    with _inspection_lock(inspection_id):

        # Every event must be in DynamoDB before the CSVs are built.
        unsaved = machine_event_recorder.flush_pending(inspection_id)
        if unsaved:
            raise MachineLogError(
                f"{unsaved} machine event(s) of {inspection_id} are not yet saved "
                "to DynamoDB; logs not generated"
            )

        events = get_inspection_events(inspection_id)

        generated_files = generate_node_csvs(inspection_id, output_dir, events=events)

        counts = Counter(event.get("node_id") for event in events)

        uploaded_files = {}
        failed_files = {}

        for node_id in NODE_IDS:

            local_path = Path(generated_files[node_id])
            key = s3_key(inspection_id, node_id)

            try:
                # Raises unless S3 accepted the object.
                s3_uri = s3_client.upload_file(str(local_path), key)
            except Exception as error:  # noqa: BLE001 - reported per file
                logger.error("Upload of %s failed: %s", key, error)
                failed_files[node_id] = str(error)
                continue

            uploaded_files[node_id] = {
                "local_path": str(local_path),
                "s3_key": key,
                "s3_uri": s3_uri,
                "events": counts.get(node_id, 0),
            }

        missing = missing_operations(events)

        if failed_files:
            status = "failed"
        elif missing:
            status = "incomplete"
        else:
            status = "uploaded"

        return {
            "inspection_id": inspection_id,
            "status": status,
            "total_files": len(uploaded_files),
            "uploaded_files": uploaded_files,
            "failed_files": failed_files,
            "event_counts": {node_id: counts.get(node_id, 0) for node_id in NODE_IDS},
            "missing_events": missing,
        }
