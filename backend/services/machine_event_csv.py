
import csv
import json
import logging
import os
import re
from pathlib import Path

from backend.aws.dynamodb_client import get_inspection_events

logger = logging.getLogger("inspectra.machine_events")

NODE_IDS = ["conveyor", "camera", "tray", "input"]

CSV_COLUMNS = [
    "timestamp",
    "event_id",
    "inspection_id",
    "node_id",
    "operation",
    "status",
    "details"
]

# Inspection IDs become folder and S3 key names: no "/" or "..".
SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$")


def check_inspection_id(inspection_id: str) -> None:
    if not inspection_id:
        raise ValueError("Inspection ID is required")
    if not SAFE_ID.match(inspection_id):
        raise ValueError(f"Invalid inspection ID: {inspection_id!r}")


def csv_row(event: dict) -> dict:
    return {
        "timestamp": event.get("timestamp", ""),
        "event_id": event.get("event_id", ""),
        "inspection_id": event.get("inspection_id", ""),
        "node_id": event.get("node_id", ""),
        "operation": event.get("operation", ""),
        "status": event.get("status", ""),
        "details": json.dumps(
            event.get("details") or {}, sort_keys=True, default=str
        )
    }


def generate_node_csvs(inspection_id: str, output_dir: str = "storage/machine_logs",
                       events: list | None = None):
    """
    Generate one CSV file for each machine node (input_log.csv,
    camera_log.csv, conveyor_log.csv, tray_log.csv) from the events
    stored in DynamoDB, or from `events` when the caller already read
    them. Every file has the header row, even when its node has no
    events: an empty file means no events, not a successful node.

    Returns {node_id: path}.
    """

    check_inspection_id(inspection_id)

    if events is None:
        events = get_inspection_events(inspection_id)

    # Only this inspection's events, oldest first.
    events = sorted(
        (event for event in events if event.get("inspection_id") == inspection_id),
        key=lambda event: (event.get("timestamp", ""), event.get("event_id", ""))
    )

    unknown = [event for event in events if event.get("node_id") not in NODE_IDS]
    if unknown:
        logger.warning(
            "%d event(s) of %s have no known node and are in no CSV: %s",
            len(unknown), inspection_id,
            sorted({str(event.get("node_id")) for event in unknown})
        )

    inspection_dir = Path(output_dir) / inspection_id
    inspection_dir.mkdir(parents=True, exist_ok=True)

    generated_files = {}

    for node_id in NODE_IDS:

        csv_path = inspection_dir / f"{node_id}_log.csv"

        # Written beside the target and swapped in, so a reader (or a
        # concurrent retry) never sees a half-written file.
        temp_path = csv_path.with_suffix(f".csv.{os.getpid()}.tmp")

        with open(temp_path, "w", newline="", encoding="utf-8") as file:

            writer = csv.DictWriter(file, fieldnames=CSV_COLUMNS)
            writer.writeheader()

            for event in events:
                if event.get("node_id") == node_id:
                    writer.writerow(csv_row(event))

        os.replace(temp_path, csv_path)

        generated_files[node_id] = str(csv_path)

    return generated_files
