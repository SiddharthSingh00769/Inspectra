"""
The common event schema and the CSV event logger: one schema for every
node, IST timestamps, valid JSON payloads, a known status vocabulary,
one header per file, and no lost or torn rows when several threads,
loggers or processes append to the same run.
"""

import csv
import json
import multiprocessing
import sys
import threading
from datetime import datetime, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from backend.event_logger.event_schema import (  # noqa: E402
    EVENT_FIELDS,
    SCHEMA_VERSION,
    STATUSES,
    create_event,
)
from backend.event_logger.event_service import EventLogger, RunEvents  # noqa: E402

AWKWARD = {"text": 'comma, "quote"\nnewline', "n": 1.5, "none": None}


def read(path):
    with open(path, newline="", encoding="utf-8") as f:
        return list(csv.reader(f))


def test_event_has_the_common_schema():
    event = create_event("R1", "camera", "scan_started", simulation=True,
                         input_data=AWKWARD, sample_id="PCB-001")

    assert list(event) == EVENT_FIELDS
    assert EVENT_FIELDS[:12] == [
        "timestamp", "event_id", "run_id", "inspection_id", "sample_id",
        "board_id", "node_id", "action", "input_data", "output_data",
        "status", "simulation"]
    stamp = datetime.fromisoformat(event["timestamp"])
    assert stamp.utcoffset() == timedelta(hours=5, minutes=30)
    assert json.loads(event["input_data"]) == AWKWARD
    assert json.loads(event["output_data"]) == {}
    assert event["schema_version"] == SCHEMA_VERSION
    assert event["device_id"] == "camera-sim-01"


def test_event_ids_are_unique_and_inputs_validated():
    ids = {create_event("R", "tray", "x", simulation=True)["event_id"] for _ in range(500)}
    assert len(ids) == 500

    with pytest.raises(ValueError):
        create_event("R", "servo", "x", simulation=True)
    with pytest.raises(ValueError):
        create_event("R", "tray", "x", simulation=True, status="REVIEW")
    with pytest.raises(TypeError):
        # A hardware node must state it is not simulated.
        create_event("R", "tray", "x")
    assert set(STATUSES) == {"SUCCESS", "FAILED", "HELD"}
    assert create_event("R", "tray", "x", simulation=False)["device_id"] == "tray-hw-01"


def test_logger_writes_each_node_to_its_file(tmp_path):
    events = RunEvents("RUN-1", tmp_path, simulation=True, clock=lambda: 12.3456)

    events.emit("pcb_input", "pcb_received", sample_id="PCB-001", output_data=AWKWARD)
    for _ in range(3):
        events.emit("conveyor", "board_loaded", sample_id="PCB-001")
    events.emit("camera", "scan_started", sample_id="PCB-001")
    events.emit("tray", "sorting_started", sample_id="PCB-001", status="HELD")

    counts = {}
    for name in EventLogger.FILES.values():
        rows = read(tmp_path / name)
        assert rows[0] == EVENT_FIELDS
        assert EVENT_FIELDS not in rows[1:]
        counts[name] = len(rows) - 1
        for row in rows[1:]:
            record = dict(zip(EVENT_FIELDS, row))
            assert record["run_id"] == "RUN-1"
            assert record["sim_time_s"] == "12.346"
            json.loads(record["input_data"])
            json.loads(record["output_data"])

    assert counts == {"pcb_input.csv": 1, "conveyor_node.csv": 3,
                      "camera_node.csv": 1, "tray_node.csv": 1}
    assert json.loads(dict(zip(EVENT_FIELDS, read(tmp_path / "pcb_input.csv")[1]))
                      ["output_data"]) == AWKWARD

    with pytest.raises(ValueError):
        EventLogger(tmp_path).log_node_event("pcb_input", {})


def append_many(run_dir, count, tag):
    logger = EventLogger(run_dir)
    for i in range(count):
        logger.log_node_event("camera", create_event(
            "R", "camera", "x", simulation=True, input_data={"i": i, "tag": tag, **AWKWARD}))


def assert_intact(path, expected):
    rows = read(path)
    assert rows[0] == EVENT_FIELDS
    body = rows[1:]
    assert EVENT_FIELDS not in body
    assert all(len(row) == len(EVENT_FIELDS) for row in body)
    assert len(body) == expected
    assert len({row[1] for row in body}) == expected


def test_concurrent_threads_and_loggers_lose_nothing(tmp_path):
    # Separate logger instances on separate threads, one folder.
    threads = [threading.Thread(target=append_many, args=(tmp_path, 200, k)) for k in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert_intact(tmp_path / "camera_node.csv", 1600)


def test_concurrent_processes_lose_nothing(tmp_path):
    context = multiprocessing.get_context("spawn")
    processes = [context.Process(target=append_many, args=(tmp_path, 150, k)) for k in range(4)]
    for process in processes:
        process.start()
    for process in processes:
        process.join(60)
        assert process.exitcode == 0

    assert_intact(tmp_path / "camera_node.csv", 600)
