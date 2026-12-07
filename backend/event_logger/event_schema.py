"""
The common event envelope written by every Inspectra node: simulated
today (sim/), physical later (Arduino conveyor, Raspberry Pi camera,
servo tray). A real node builds the same dict with create_event() and
only sets simulation=False and its own device_id.

Fields (CSV column order; the first twelve are the original schema):

    timestamp          ISO-8601, IST (+05:30), milliseconds: when the
                       event was recorded
    event_id           UUID4, unique per event
    run_id             one machine run (all four CSVs of a run share it)
    inspection_id      backend inspection, once one exists
    sample_id          the physical board on the belt
    board_id           the board design as the machine knows it at that
                       moment (blank before identification)
    node_id            node role: pcb_input, conveyor, camera, tray
    action             what happened (snake_case verb phrase)
    input_data         JSON object: what the node acted on
    output_data        JSON object: what it produced
    status             one of STATUSES
    simulation         True for simulated nodes
    identification_id  backend identification (overview sweep), if any
    device_id          the node instance, e.g. conveyor-sim-01
    sim_time_s         simulated machine clock, seconds (blank on
                       hardware)
    schema_version     SCHEMA_VERSION
"""

import json
from datetime import datetime, timedelta, timezone
from uuid import uuid4

# India has no daylight saving: a fixed offset is exact and needs no
# time zone database (zoneinfo needs the tzdata package on Windows).
IST = timezone(timedelta(hours=5, minutes=30), "IST")

SCHEMA_VERSION = "1.1"

EVENT_FIELDS = [
    "timestamp",
    "event_id",
    "run_id",
    "inspection_id",
    "sample_id",
    "board_id",
    "node_id",
    "action",
    "input_data",
    "output_data",
    "status",
    "simulation",
    "identification_id",
    "device_id",
    "sim_time_s",
    "schema_version",
]

# SUCCESS  the step happened as intended
# FAILED   the step was attempted and failed (or its result was wrong)
# HELD     the board was not identified: it is held for the operator,
#          not inspected
STATUSES = ("SUCCESS", "FAILED", "HELD")

NODES = ("pcb_input", "conveyor", "camera", "tray")


def now_ist() -> str:
    return datetime.now(IST).isoformat(timespec="milliseconds")


def create_event(
    run_id: str,
    node_id: str,
    action: str,
    *,
    simulation: bool,
    input_data=None,
    output_data=None,
    status: str = "SUCCESS",
    inspection_id=None,
    sample_id=None,
    board_id=None,
    identification_id=None,
    device_id=None,
    sim_time_s=None,
) -> dict:
    """
    Creates one timestamped event produced by an Inspectra node.
    simulation has no default: a hardware node must say it is not
    simulated, rather than inherit True by omission.
    """

    if node_id not in NODES:
        raise ValueError(f"Unknown node: {node_id}")

    if status not in STATUSES:
        raise ValueError(f"Unknown status {status!r}; use one of {STATUSES}")

    if not run_id or not action:
        raise ValueError("run_id and action are required")

    return {
        "timestamp": now_ist(),
        "event_id": str(uuid4()),
        "run_id": run_id,
        "inspection_id": inspection_id,
        "sample_id": sample_id,
        "board_id": board_id,
        "node_id": node_id,
        "action": action,
        "input_data": json.dumps(
            input_data if input_data is not None else {},
            default=str,
        ),
        "output_data": json.dumps(
            output_data if output_data is not None else {},
            default=str,
        ),
        "status": status,
        "simulation": bool(simulation),
        "identification_id": identification_id,
        "device_id": device_id or f"{node_id}-{'sim' if simulation else 'hw'}-01",
        "sim_time_s": None if sim_time_s is None else round(sim_time_s, 3),
        "schema_version": SCHEMA_VERSION,
    }
