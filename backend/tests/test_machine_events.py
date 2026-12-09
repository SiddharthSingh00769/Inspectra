"""
Machine-node events, their four CSV logs and the S3 upload, through the
real helpers and the real API workflow. DynamoDB and S3 are the
in-memory fakes in fake_aws.py: nothing here touches AWS.

A  events for all four nodes saved and read back (POST/GET /machine-events)
B  four CSVs with the right rows, headers and JSON details
C  all four uploaded under inspections/{id}/{node}_log.csv
D  downloaded back with the same contents
E  create -> upload regions -> run through the API: every completed
   inspection uploads its four logs by itself; sorting stays optional
F  S3 / DynamoDB failures leave the inspection and sort intact, and the
   upload can be retried without duplicating anything
"""

import csv
import io
import re

import numpy as np
import pytest
from fastapi.testclient import TestClient

import main
from synthetic import stub_ai
import test_api  # noqa: F401 - sets INSPECTRA_STORAGE_DIR before use
from test_api import BOARD_REGIONS, ready_inspection
from fake_aws import FakeS3Client

import backend.aws.dynamodb_client as dynamodb_client
import backend.aws.s3_client as s3_client
from backend.services import machine_event_recorder
from backend.services.machine_event_csv import CSV_COLUMNS, generate_node_csvs
from backend.services.machine_event_storage import (
    EXPECTED_OPERATIONS,
    generate_and_upload_machine_logs,
)

# Taken before conftest's per-test stub replaces it.
REAL_UPLOAD = s3_client.upload_file

NODES = ("input", "camera", "conveyor", "tray")
TIMESTAMP = re.compile(r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{6}Z$")


@pytest.fixture(autouse=True)
def reset_state(monkeypatch):
    main.boards.clear()
    main.inspections.clear()
    stub_ai(monkeypatch, main, "FAIL")
    yield


@pytest.fixture
def client():
    return TestClient(main.app)


@pytest.fixture
def events_table(dynamodb_tables):
    from fake_aws import make_table

    return dynamodb_tables.setdefault(
        dynamodb_client.MACHINE_EVENTS_TABLE, make_table(dynamodb_client.MACHINE_EVENTS_TABLE)
    )


@pytest.fixture
def s3(monkeypatch):
    """The real s3_client helpers on an in-memory bucket."""

    fake = FakeS3Client()
    monkeypatch.setattr(s3_client, "upload_file", REAL_UPLOAD)
    monkeypatch.setattr(s3_client, "client", lambda: fake)
    return fake


def read_csv(text: str) -> list[dict]:
    return list(csv.DictReader(io.StringIO(text)))


def s3_rows(s3, inspection_id, node):
    key = (s3_client.BUCKET_NAME, f"inspections/{inspection_id}/{node}_log.csv")
    return read_csv(s3.objects[key].decode("utf-8"))


def operations(rows):
    return [row["operation"] for row in rows]


# ------------------------------------------------------------
# A. Individual node logging
# ------------------------------------------------------------

def test_a_events_for_every_node_are_saved_and_read_back(client, events_table):
    for node in NODES:
        response = client.post("/machine-events", json={
            "inspection_id": "INS-A1",
            "node_id": node,
            "operation": f"{node}_check",
            "status": "SUCCESS",
            "details": {"value": 1.25, "nested": {"n": [1, 2.5]}},
        })
        assert response.status_code == 201, response.text

    # Another inspection's event must never show up below.
    client.post("/machine-events", json={
        "inspection_id": "INS-OTHER", "node_id": "camera",
        "operation": "x", "status": "FAILED",
    })

    body = client.get("/machine-events/INS-A1").json()
    assert body["total_events"] == 4
    events = body["events"]
    assert [event["node_id"] for event in events] == list(NODES)   # in order
    assert len({event["event_id"] for event in events}) == 4
    for event in events:
        assert event["inspection_id"] == "INS-A1"
        assert TIMESTAMP.match(event["timestamp"])
        assert event["event_key"] == f"{event['timestamp']}#{event['event_id']}"
        # Floats survive the Decimal round trip.
        assert event["details"] == {"value": 1.25, "nested": {"n": [1, 2.5]}}

    camera = client.get("/machine-events/INS-A1", params={"node_id": "camera"}).json()
    assert camera["total_events"] == 1 and camera["events"][0]["node_id"] == "camera"


def test_a_invalid_events_are_refused(client):
    base = {"inspection_id": "INS-A2", "node_id": "camera", "operation": "x", "status": "SUCCESS"}
    assert client.post("/machine-events", json={**base, "node_id": "robot"}).status_code == 422
    assert client.post("/machine-events", json={**base, "status": "DONE"}).status_code == 422
    assert client.post("/machine-events", json={**base, "operation": ""}).status_code == 422
    assert client.get("/machine-events/INS-A2", params={"node_id": "robot"}).status_code == 422


def test_a_dynamodb_unavailable_is_503_not_500(client, events_table):
    events_table.available = False
    response = client.post("/machine-events", json={
        "inspection_id": "INS-A3", "node_id": "tray", "operation": "x", "status": "SUCCESS",
    })
    assert response.status_code == 503
    assert client.get("/machine-events/INS-A3").status_code == 503


def test_a_timestamps_never_repeat_and_sort_in_order(events_table):
    for index in range(50):
        machine_event_recorder.record_event("INS-A4", "camera", f"op_{index:02d}")
    events = dynamodb_client.get_inspection_events("INS-A4")   # paginated (page size 3)
    assert [event["operation"] for event in events] == [f"op_{i:02d}" for i in range(50)]
    assert len({event["timestamp"] for event in events}) == 50


def test_a_details_of_any_json_like_type_are_stored(events_table):
    saved = machine_event_recorder.record_event("INS-A5", "camera", "x", details={
        "score": np.float32(0.5), "count": np.int64(3), "nan": float("nan"),
        "box": (1.5, 2), "flag": True, "none": None,
    })
    assert saved["saved"]
    details = dynamodb_client.get_inspection_events("INS-A5")[0]["details"]
    assert details == {
        "score": 0.5, "count": 3, "nan": "nan", "box": [1.5, 2], "flag": True,
        "none": None, "source": "backend_workflow",
    }


# ------------------------------------------------------------
# B. CSV generation
# ------------------------------------------------------------

def test_b_four_csvs_with_rows_headers_and_json_details(tmp_path, events_table):
    record = machine_event_recorder.record_event
    record("INS-B1", "input", "inspection_created", details={"board_id": "PCB-1"})
    record("INS-B1", "camera", "image_captured", details={"region_no": 1})
    record("INS-B1", "camera", "image_captured", details={"region_no": 2})
    record("INS-B2", "camera", "image_captured")          # other inspection
    # No conveyor or tray events at all.

    files = generate_node_csvs("INS-B1", str(tmp_path))
    assert {node: path.split("\\")[-1].split("/")[-1] for node, path in files.items()} == {
        node: f"{node}_log.csv" for node in NODES
    }

    for node, path in files.items():
        text = open(path, encoding="utf-8").read()
        assert text.splitlines()[0] == ",".join(CSV_COLUMNS)   # header always there
        rows = read_csv(text)
        assert all(row["inspection_id"] == "INS-B1" and row["node_id"] == node for row in rows)

    camera = read_csv(open(files["camera"], encoding="utf-8").read())
    assert [json_region(row) for row in camera] == [1, 2]          # chronological
    assert read_csv(open(files["conveyor"], encoding="utf-8").read()) == []
    assert read_csv(open(files["tray"], encoding="utf-8").read()) == []
    assert not list(tmp_path.glob("INS-B1/*.tmp"))


def json_region(row):
    import json

    details = json.loads(row["details"])
    assert details["source"] == "backend_workflow"
    return details["region_no"]


def test_b_unsafe_inspection_ids_are_refused(tmp_path):
    for bad in ("", "../etc", "a/b", "INS 1"):
        with pytest.raises(ValueError):
            generate_node_csvs(bad, str(tmp_path), events=[])


# ------------------------------------------------------------
# C + D. S3 upload and download
# ------------------------------------------------------------

def test_c_d_all_four_uploaded_and_downloaded(tmp_path, events_table, s3):
    for node, operations_ in EXPECTED_OPERATIONS.items():
        for operation in operations_:
            machine_event_recorder.record_event("INS-C1", node, operation)

    result = generate_and_upload_machine_logs("INS-C1", str(tmp_path / "logs"))

    assert result["status"] == "uploaded"
    assert result["total_files"] == 4 and result["failed_files"] == {}
    assert result["missing_events"] == []
    bucket = s3_client.BUCKET_NAME
    for node in NODES:
        info = result["uploaded_files"][node]
        assert info["s3_key"] == f"inspections/INS-C1/{node}_log.csv"
        assert info["s3_uri"] == f"s3://{bucket}/inspections/INS-C1/{node}_log.csv"
        assert info["events"] == len(EXPECTED_OPERATIONS[node])

    # Exactly these four objects, under the inspection's own folder.
    assert s3_client.list_files("inspections/INS-C1/") == sorted(
        f"inspections/INS-C1/{node}_log.csv" for node in NODES
    )

    for node in NODES:
        local = tmp_path / "download" / f"{node}_log.csv"
        s3_client.download_file(f"inspections/INS-C1/{node}_log.csv", str(local))
        uploaded = open(result["uploaded_files"][node]["local_path"], encoding="utf-8").read()
        assert local.read_text(encoding="utf-8") == uploaded
        assert operations(read_csv(uploaded)) == EXPECTED_OPERATIONS[node]


def test_c_missing_expected_events_are_not_reported_as_complete(tmp_path, events_table, s3):
    machine_event_recorder.record_event("INS-C2", "input", "inspection_created")

    result = generate_and_upload_machine_logs("INS-C2", str(tmp_path))

    assert result["total_files"] == 4          # the files exist...
    assert result["status"] == "incomplete"    # ...but do not prove activity
    assert "tray:tray_assigned" in result["missing_events"]
    assert result["event_counts"] == {"conveyor": 0, "camera": 0, "tray": 0, "input": 1}


def test_c_download_of_missing_object_fails_clearly(tmp_path, s3):
    with pytest.raises(RuntimeError, match="S3 download failed"):
        s3_client.download_file("inspections/NONE/tray_log.csv", str(tmp_path / "x.csv"))


# ------------------------------------------------------------
# E. Complete inspection through the API: logs without sorting
# ------------------------------------------------------------

AUTO_WORKFLOW = (
    ["inspection_created"] + ["image_captured"] * BOARD_REGIONS
    + ["conveyor_started", "inspection_processing_started",
       "inspection_processing_completed", "conveyor_stopped", "tray_assigned"]
)


def run_inspection(client):
    """A fresh inspection run to completion; no tray is submitted."""

    inspection_id = test_api.new_inspection(client)
    test_api.upload_frames(client, inspection_id, test_api.synthetic.make_board(53, 27))
    assert client.post(f"/inspections/{inspection_id}/run").status_code == 202
    detail = client.get(f"/inspections/{inspection_id}").json()
    assert detail["status"] == "done", detail["error"]
    return inspection_id, detail


def sort_inspection(client, inspection_id):
    detail = client.get(f"/inspections/{inspection_id}").json()
    assert detail["status"] == "done", detail["error"]
    tray = "PASS" if detail["decision"] == "PASS" else "FAIL"
    return client.post(f"/inspections/{inspection_id}/sorted", json={"tray": tray})


def all_rows(s3, inspection_id):
    rows = {node: s3_rows(s3, inspection_id, node) for node in NODES}
    for node, node_rows in rows.items():
        assert all(row["inspection_id"] == inspection_id for row in node_rows)
        assert all(row["node_id"] == node for row in node_rows)
    return rows


def in_order(rows):
    return operations(sorted(
        (row for node_rows in rows.values() for row in node_rows),
        key=lambda row: row["timestamp"],
    ))


def test_e_completed_inspection_uploads_four_logs_without_sorting(client, events_table, s3):
    test_api.register_board(client)
    test_api.upload_references(client)
    inspection_id, detail = run_inspection(client)

    assert detail["sorted_tray"] is None                  # nobody sorted it
    logs = detail["machine_logs"]
    assert logs["status"] == "uploaded", logs
    assert logs["total_files"] == 4 and logs["error"] is None
    assert logs["missing_events"] == []
    assert sorted(info["s3_key"] for info in logs["uploaded_files"].values()) == sorted(
        f"inspections/{inspection_id}/{node}_log.csv" for node in NODES
    )

    rows = all_rows(s3, inspection_id)
    assert operations(rows["input"]) == ["inspection_created"]
    assert operations(rows["camera"]) == (
        ["image_captured"] * BOARD_REGIONS
        + ["inspection_processing_started", "inspection_processing_completed"]
    )
    assert operations(rows["conveyor"]) == ["conveyor_started", "conveyor_stopped"]
    assert operations(rows["tray"]) == ["tray_assigned"]
    tray = rows["tray"][0]["details"]
    assert '"tray": "FAIL"' in tray and '"decision": "FAIL"' in tray
    assert '"physical_sorting_confirmed": false' in tray
    assert '"source": "backend_workflow"' in tray
    assert in_order(rows) == list(AUTO_WORKFLOW)


def test_e_sorting_stays_optional_and_refreshes_the_logs(client, events_table, s3):
    test_api.register_board(client)
    test_api.upload_references(client)
    inspection_id, detail = run_inspection(client)
    assert detail["machine_logs"]["status"] == "uploaded"

    response = sort_inspection(client, inspection_id)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["sorted_tray"] == "FAIL" and body["status"] == "sorting_recorded"
    assert body["machine_logs"]["status"] == "uploaded"

    rows = all_rows(s3, inspection_id)
    assert operations(rows["tray"]) == ["tray_assigned", "pcb_sorted"]
    assert in_order(rows) == list(AUTO_WORKFLOW) + ["pcb_sorted"]
    # Same four objects, overwritten, not new ones.
    assert len(s3_client.list_files(f"inspections/{inspection_id}/")) == 4


def test_e_several_inspections_each_get_their_own_logs(client, events_table, s3, monkeypatch):
    test_api.register_board(client)
    test_api.upload_references(client)

    ids = []
    for _ in range(3):
        inspection_id, detail = run_inspection(client)
        assert detail["machine_logs"]["status"] == "uploaded"
        ids.append(inspection_id)

    # A PASS board as well: its tray event names the PASS tray.
    stub_ai(monkeypatch, main, "PASS")
    inspection_id, detail = run_inspection(client)
    assert detail["decision"] == "PASS" and detail["machine_logs"]["status"] == "uploaded"
    assert '"tray": "PASS"' in s3_rows(s3, inspection_id, "tray")[0]["details"]
    ids.append(inspection_id)

    assert len(set(ids)) == 4
    assert len(s3.objects) == 16                                   # 4 folders x 4 files
    for inspection_id in ids:
        assert s3_client.list_files(f"inspections/{inspection_id}/") == sorted(
            f"inspections/{inspection_id}/{node}_log.csv" for node in NODES
        )
        assert in_order(all_rows(s3, inspection_id)) == list(AUTO_WORKFLOW)


def test_e_uploaded_regions_are_logged_with_their_source(client, events_table):
    inspection_id = ready_inspection(client)
    events = dynamodb_client.get_node_events(inspection_id, "camera")
    assert [event["details"]["image_source"] for event in events] == (
        ["region_upload"] * BOARD_REGIONS
    )


# ------------------------------------------------------------
# F. Failure handling
# ------------------------------------------------------------

def test_f_s3_failure_keeps_result_and_retry_uploads_once(client, events_table, s3):
    test_api.register_board(client)
    test_api.upload_references(client)

    # Fail the camera file of whichever inspection comes next.
    original = s3.upload_file

    def failing(filename, bucket, key):
        if key.endswith("/camera_log.csv") and s3.fail_camera:
            s3.upload_calls.append(key)
            raise RuntimeError("simulated S3 outage")
        return original(filename, bucket, key)

    s3.fail_camera = True
    s3.upload_file = failing

    inspection_id, detail = run_inspection(client)
    assert detail["decision"] == "FAIL" and detail["status"] == "done"   # result intact
    logs = detail["machine_logs"]
    assert logs["status"] == "failed"
    assert set(logs["failed_files"]) == {"camera"}
    assert set(logs["uploaded_files"]) == {"input", "conveyor", "tray"}   # partial, reported
    assert logs["total_files"] == 3 and "camera" in logs["error"]

    s3.fail_camera = False
    retry = client.post(f"/inspections/{inspection_id}/machine-logs")
    assert retry.status_code == 200
    assert retry.json()["machine_logs"]["status"] == "uploaded"
    assert operations(s3_rows(s3, inspection_id, "tray")) == ["tray_assigned"]   # not duplicated
    assert len(s3_rows(s3, inspection_id, "camera")) == BOARD_REGIONS + 2
    detail = client.get(f"/inspections/{inspection_id}").json()
    assert detail["machine_logs"]["status"] == "uploaded"
    assert detail["decision"] == "FAIL" and detail["sorted_tray"] is None


def test_f_s3_failure_does_not_block_sorting(client, events_table, s3):
    inspection_id = ready_inspection(client)
    s3.available = False
    client.post(f"/inspections/{inspection_id}/run")
    detail = client.get(f"/inspections/{inspection_id}").json()
    assert detail["status"] == "done"
    assert detail["machine_logs"]["status"] == "failed"
    assert set(detail["machine_logs"]["failed_files"]) == set(NODES)

    response = sort_inspection(client, inspection_id)
    assert response.status_code == 200 and response.json()["sorted_tray"] == "FAIL"
    assert response.json()["machine_logs"]["status"] == "failed"

    again = client.post(f"/inspections/{inspection_id}/sorted", json={"tray": "FAIL"})
    assert again.status_code == 409 and "machine-logs" in again.json()["detail"]

    s3.available = True
    retry = client.post(f"/inspections/{inspection_id}/machine-logs").json()["machine_logs"]
    assert retry["status"] == "uploaded"
    assert operations(s3_rows(s3, inspection_id, "tray")) == ["tray_assigned", "pcb_sorted"]


def test_f_dynamodb_outage_does_not_break_inspection_and_no_event_is_lost(
        client, events_table, s3):
    events_table.available = False

    inspection_id = ready_inspection(client)                 # 201 / 200s as usual
    assert client.post(f"/inspections/{inspection_id}/run").status_code == 202
    detail = client.get(f"/inspections/{inspection_id}").json()
    assert detail["status"] == "done" and detail["decision"] == "FAIL"
    assert machine_event_recorder.pending_count(inspection_id) == BOARD_REGIONS + 6

    logs = detail["machine_logs"]
    assert logs["status"] == "failed" and "not yet saved" in logs["error"]
    assert s3.upload_calls == []        # no CSVs built from an incomplete event set

    events_table.available = True
    retry = client.post(f"/inspections/{inspection_id}/machine-logs").json()["machine_logs"]
    assert retry["status"] == "uploaded", retry
    assert machine_event_recorder.pending_count(inspection_id) == 0

    events = dynamodb_client.get_inspection_events(inspection_id)
    assert len(events) == BOARD_REGIONS + 6
    assert len({event["event_id"] for event in events}) == len(events)
    assert in_order(all_rows(s3, inspection_id)) == list(AUTO_WORKFLOW)


def test_f_pending_event_retry_is_idempotent(events_table):
    """A write that reached DynamoDB but whose reply was lost is not stored twice."""

    event = machine_event_recorder.build_event("INS-F1", "tray", "pcb_sorted", "SUCCESS")
    assert dynamodb_client.save_machine_event(event) is True
    assert dynamodb_client.save_machine_event(event) is False   # conditional put
    assert len(dynamodb_client.get_inspection_events("INS-F1")) == 1


def test_f_processing_failure_records_failed_events(client, events_table, monkeypatch):
    inspection_id = ready_inspection(client)

    def broken(*_):
        raise RuntimeError("camera image unreadable")

    monkeypatch.setattr(main, "cv_inspect", broken)
    assert client.post(f"/inspections/{inspection_id}/run").status_code == 202
    assert client.get(f"/inspections/{inspection_id}").json()["status"] == "error"

    camera = dynamodb_client.get_node_events(inspection_id, "camera")[-1]
    conveyor = dynamodb_client.get_node_events(inspection_id, "conveyor")[-1]
    assert (camera["operation"], camera["status"]) == ("inspection_processing_completed", "FAILED")
    assert (conveyor["operation"], conveyor["status"]) == ("conveyor_stopped", "FAILED")
    assert "unreadable" in conveyor["details"]["error"]


def test_f_rejected_upload_is_not_logged_as_capture(client, events_table):
    test_api.register_board(client)
    inspection_id = test_api.new_inspection(client)
    assert test_api.upload(client, inspection_id, 1, data=b"not an image").status_code == 400
    assert dynamodb_client.get_node_events(inspection_id, "camera") == []


def test_f_failed_inspection_uploads_no_logs(client, events_table, s3, monkeypatch):
    inspection_id = ready_inspection(client)
    monkeypatch.setattr(main, "cv_inspect", lambda *_: (_ for _ in ()).throw(RuntimeError("x")))
    client.post(f"/inspections/{inspection_id}/run")
    detail = client.get(f"/inspections/{inspection_id}").json()
    assert detail["status"] == "error" and detail["machine_logs"] is None
    assert s3.upload_calls == []


def test_f_log_retry_needs_a_finished_inspection(client):
    test_api.register_board(client)
    inspection_id = test_api.new_inspection(client)
    assert client.post(f"/inspections/{inspection_id}/machine-logs").status_code == 409
    assert client.post("/inspections/INS-NOPE/machine-logs").status_code == 404


# ---------- stitched input image, uploaded with the logs ----------

def test_completed_inspection_uploads_its_stitched_input_image(client, events_table, s3, no_aws):
    test_api.register_board(client)
    test_api.upload_references(client)
    inspection_id, detail = run_inspection(client)

    stitched = detail["stitched_image"]
    key = f"inspections/{inspection_id}/stitched.png"
    assert stitched["status"] == "uploaded", stitched
    assert stitched["s3_key"] == key and stitched["s3_uri"].endswith(key)
    assert stitched["image_url"] == f"/files/{key}"
    assert stitched["error"] is None and stitched["stitching_status"]
    assert key in no_aws                                   # sent to S3 (stubbed)

    # A PNG of the whole board at the canonical resolution (53 x 27 mm).
    import cv2
    image = cv2.imread(str(main.STORAGE_ROOT / key))
    assert image is not None
    ppm = main.CAMERA.canonical_px_per_mm
    assert image.shape[1] >= 53 * ppm * 0.95
    assert (stitched["width_px"], stitched["height_px"]) == (image.shape[1], image.shape[0])
    assert client.get(stitched["image_url"]).status_code == 200


def test_stitched_image_failure_keeps_result_and_retry_uploads_it(client, events_table, s3, monkeypatch):
    test_api.register_board(client)
    test_api.upload_references(client)

    real_upload = main.upload_file

    def outage(local_path, key):
        if key.endswith("/stitched.png"):
            raise RuntimeError("simulated S3 outage")
        return real_upload(local_path, key)

    monkeypatch.setattr(main, "upload_file", outage)
    inspection_id, detail = run_inspection(client)
    assert detail["status"] == "done" and detail["decision"] == "FAIL"   # result intact
    assert detail["stitched_image"]["status"] == "failed"
    assert "outage" in detail["stitched_image"]["error"]
    assert detail["machine_logs"]["status"] == "uploaded"               # logs unaffected

    sent = []
    monkeypatch.setattr(main, "upload_file", lambda local, key: sent.append(key) or f"s3://b/{key}")
    retry = client.post(f"/inspections/{inspection_id}/machine-logs").json()
    assert retry["stitched_image"]["status"] == "uploaded"
    assert sent == [f"inspections/{inspection_id}/stitched.png"]

    # Already in S3: a later retry does not upload it again.
    client.post(f"/inspections/{inspection_id}/machine-logs")
    assert len(sent) == 1

