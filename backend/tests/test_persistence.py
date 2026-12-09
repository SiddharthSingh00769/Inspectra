"""
Everything survives a backend restart: DynamoDB (in-memory fake tables)
and S3 (an in-memory fake bucket) are the only things a restart keeps.

A restart is simulated by dropping every in-memory record and unsaved
change, deleting the local file cache, and running the startup recovery
(main.recover_state). Nothing here touches AWS.
"""

import csv
import io
import shutil

import pytest
from fastapi.testclient import TestClient

import main
import test_api
from fake_aws import FakeS3Client
from sim.design_generator import generate_design
from test_api import BOARD_REGIONS, ready_inspection
from test_photo_inspection import inspect, photo_of
from test_golden_registration import png, register

import backend.aws.dynamodb_client as dynamodb_client
import backend.aws.s3_client as s3_client
from backend.services import machine_event_recorder, persistence

REAL_UPLOAD = s3_client.upload_file
NODES = ("input", "camera", "conveyor", "tray")


@pytest.fixture(autouse=True)
def reset_state(monkeypatch):
    for cache in (main.boards, main.inspections, main.identifications):
        cache.clear()
    main.TAKEN_BOARD_IDS.clear()
    monkeypatch.setattr(main, "MOCK_DECISION", "FAIL")
    yield
    for cache in (main.boards, main.inspections, main.identifications):
        cache.clear()


@pytest.fixture
def client():
    return TestClient(main.app)


@pytest.fixture
def s3(monkeypatch):
    """main's uploads and the S3 helpers on one in-memory bucket."""

    fake = FakeS3Client()
    monkeypatch.setattr(s3_client, "upload_file", REAL_UPLOAD)
    monkeypatch.setattr(main, "upload_file", REAL_UPLOAD)
    monkeypatch.setattr(s3_client, "client", lambda: fake)
    return fake


def restart() -> dict:
    """What a new backend process starts with: DynamoDB and S3 only."""

    for cache in (main.boards, main.inspections, main.identifications):
        cache.clear()
    main.TAKEN_BOARD_IDS.clear()
    persistence.clear_dirty()
    machine_event_recorder.clear_pending()
    main.STORAGE_STATUS.update({"loaded": False, "error": None, "recovery": None})

    for folder in main.STORAGE_PREFIXES:
        shutil.rmtree(main.STORAGE_ROOT / folder, ignore_errors=True)

    return main.recover_state()


def s3_object(s3, key: str) -> bytes:
    return s3.objects[(s3_client.BUCKET_NAME, key)]


def completed_inspection(client):
    inspection_id = ready_inspection(client)
    assert client.post(f"/inspections/{inspection_id}/run").status_code == 202
    detail = client.get(f"/inspections/{inspection_id}").json()
    assert detail["status"] == "done", detail["error"]
    return inspection_id, detail


# ------------------------------------------------------------
# The whole workflow survives a restart
# ------------------------------------------------------------

def test_board_inspection_images_events_and_logs_survive_restart(client, s3):
    inspection_id, before = completed_inspection(client)
    board_before = client.get("/boards/PCB-001").json()
    history_before = client.get("/inspections").json()
    stats_before = client.get("/stats").json()
    events_before = client.get(f"/machine-events/{inspection_id}").json()
    assert before["machine_logs"]["status"] == "uploaded"

    # Files are in S3 under the documented layout.
    assert {key for _, key in s3.objects} >= (
        {f"boards/PCB-001/references/region_{n}.png" for n in range(1, BOARD_REGIONS + 1)}
        | {f"inspections/{inspection_id}/regions/region_{n}.png" for n in range(1, BOARD_REGIONS + 1)}
        | {f"inspections/{inspection_id}/annotated/region_{n}.png" for n in range(1, BOARD_REGIONS + 1)}
        | {f"inspections/{inspection_id}/{node}_log.csv" for node in NODES}
    )

    summary = restart()
    assert summary["boards"] == 1 and summary["inspections"] == 1
    assert summary["interrupted_inspections"] == [] and summary["pending_machine_logs"] == []
    assert not (main.STORAGE_ROOT / "inspections" / inspection_id).exists()   # cache is gone

    # The same records and results, read back from DynamoDB.
    assert client.get("/boards/PCB-001").json() == board_before
    assert client.get(f"/inspections/{inspection_id}").json() == before
    assert client.get("/inspections").json() == history_before
    assert client.get("/stats").json() == stats_before
    assert client.get(f"/machine-events/{inspection_id}").json() == events_before

    # Images come back from S3 through the same URLs.
    for url, key in (
        (before["regions"][0]["image_url"], before["regions"][0]["s3_key"]),
        (before["annotated_image_urls"][0], before["annotated_images"][0]),
        (board_before["scan_plan"] and f"/files/{board_before['reference_regions'][0]}",
         board_before["reference_regions"][0]),
    ):
        response = client.get(url)
        assert response.status_code == 200, url
        assert response.content == s3_object(s3, key)

    # The four logs are still in the inspection's folder.
    for node in NODES:
        rows = list(csv.DictReader(io.StringIO(
            s3_object(s3, f"inspections/{inspection_id}/{node}_log.csv").decode()
        )))
        assert rows and all(row["inspection_id"] == inspection_id for row in rows)

    # The board can still be inspected: its references come from S3.
    second = test_api.new_inspection(client)
    test_api.upload_frames(client, second, test_api.synthetic.make_board(53, 27))
    assert client.post(f"/inspections/{second}/run").status_code == 202
    detail = client.get(f"/inspections/{second}").json()
    assert detail["status"] == "done" and detail["cv_candidates"] == []
    assert detail["machine_logs"]["status"] == "uploaded"


def test_sorting_after_restart_is_kept(client, s3):
    inspection_id, _ = completed_inspection(client)
    restart()
    assert client.post(f"/inspections/{inspection_id}/sorted", json={"tray": "FAIL"}).status_code == 200
    restart()
    detail = client.get(f"/inspections/{inspection_id}").json()
    assert detail["sorted_tray"] == "FAIL" and detail["sorted_at"]
    # Sorting happens once, also across restarts.
    assert client.post(f"/inspections/{inspection_id}/sorted", json={"tray": "FAIL"}).status_code == 409


def test_golden_design_survives_restart_and_still_identifies(client, s3):
    design = generate_design(21, 40, 20)
    created = register(client, png(design), width_mm=40, height_mm=20)
    assert created.status_code == 201, created.text
    board = created.json()

    restart()

    after = client.get(f"/boards/{board['board_id']}").json()
    assert after == {key: value for key, value in board.items() if key in after}
    assert client.get(after["golden"]["board_image_url"]).status_code == 200   # from S3

    # Identification rebuilds the design's profile from the S3 golden board.
    main.MOCK_DECISION = "PASS"
    response = inspect(client, photo_of(design))
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["result"]["result"] == "MATCH" and body["board_id"] == board["board_id"]

    restart()
    identification = client.get(f"/identifications/{body['identification_id']}").json()
    assert identification["inspection_id"] == body["inspection_id"]
    assert client.get(f"/inspections/{body['inspection_id']}").json()["decision"] == "PASS"


# ------------------------------------------------------------
# Recovery of unfinished work
# ------------------------------------------------------------

def test_interrupted_inspection_is_marked_failed_not_done(client, s3):
    inspection_id = ready_inspection(client)
    # The process "dies" after accepting the run, before processing.
    process = main.process_inspection
    main.process_inspection = lambda _id: None
    try:
        assert client.post(f"/inspections/{inspection_id}/run").status_code == 202
    finally:
        main.process_inspection = process

    summary = restart()
    assert summary["interrupted_inspections"] == [inspection_id]

    detail = client.get(f"/inspections/{inspection_id}").json()
    assert detail["status"] == "error" and detail["decision"] is None
    assert "Interrupted" in detail["error"] and "/run" in detail["error"]
    events = client.get(f"/machine-events/{inspection_id}").json()["events"]
    assert [(e["operation"], e["status"]) for e in events[-2:]] == [
        ("inspection_processing_completed", "FAILED"), ("conveyor_stopped", "FAILED"),
    ]

    # Not rerun automatically, but it can be: its images are in S3.
    assert client.post(f"/inspections/{inspection_id}/run").status_code == 202
    assert client.get(f"/inspections/{inspection_id}").json()["status"] == "done"


def test_interrupted_identification_is_marked_failed(client, s3):
    identification_id = client.post("/identifications").json()["identification_id"]
    identification = main.identifications[identification_id]
    identification["status"] = "processing"
    main.save_record("identification", identification)

    assert restart()["interrupted_identifications"] == [identification_id]
    after = client.get(f"/identifications/{identification_id}").json()
    assert after["status"] == "failed" and "Interrupted" in after["error"]


def test_pending_log_upload_is_retried_after_restart(client, s3, monkeypatch):
    inspection_id = ready_inspection(client)
    original = s3.upload_file

    def logs_fail(filename, bucket, key):
        if key.endswith("_log.csv"):
            raise RuntimeError("S3 outage")
        return original(filename, bucket, key)

    s3.upload_file = logs_fail
    client.post(f"/inspections/{inspection_id}/run")
    detail = client.get(f"/inspections/{inspection_id}").json()
    assert detail["status"] == "done" and detail["machine_logs"]["status"] == "failed"

    s3.upload_file = original
    summary = restart()
    assert summary["pending_machine_logs"] == [inspection_id]

    result = main.retry_pending_work(force=True)
    assert result["machine_logs_retried"] == [inspection_id]
    assert client.get(f"/inspections/{inspection_id}").json()["machine_logs"]["status"] == "uploaded"
    for node in NODES:
        assert s3_object(s3, f"inspections/{inspection_id}/{node}_log.csv")


def test_annotated_image_upload_failure_keeps_result_and_is_retried(client, s3):
    inspection_id = ready_inspection(client)
    original = s3.upload_file

    def annotated_fail(filename, bucket, key):
        if "/annotated/" in key:
            raise RuntimeError("S3 outage")
        return original(filename, bucket, key)

    s3.upload_file = annotated_fail
    client.post(f"/inspections/{inspection_id}/run")
    detail = client.get(f"/inspections/{inspection_id}").json()
    assert detail["status"] == "done" and detail["decision"] == "FAIL"   # result kept
    assert client.get(detail["annotated_image_urls"][0]).status_code == 200   # local copy
    assert len(main.inspections[inspection_id]["pending_files"]) == BOARD_REGIONS

    s3.upload_file = original
    main.retry_pending_work()
    assert main.inspections[inspection_id]["pending_files"] == []
    for key in detail["annotated_images"]:
        assert s3_object(s3, key)
    restart()
    assert client.get(detail["annotated_image_urls"][-1]).status_code == 200


# ------------------------------------------------------------
# DynamoDB failures
# ------------------------------------------------------------

def test_nothing_is_accepted_that_dynamodb_did_not_store(client, s3, dynamodb_tables):
    test_api.register_board(client)
    boards_table = main.persistence.dynamodb_client.table("Boards")
    inspections_table = main.persistence.dynamodb_client.table("Inspections")

    boards_table.available = False
    response = test_api.register_board(client, board_id="PCB-002")
    assert response.status_code == 503
    assert "PCB-002" not in main.boards

    inspections_table.available = False
    response = client.post("/inspections", json={"board_id": "PCB-001"})
    assert response.status_code == 503
    assert main.inspections == {}


def test_result_saved_once_dynamodb_is_back(client, s3, dynamodb_tables):
    inspection_id = ready_inspection(client)
    table = main.persistence.dynamodb_client.table("Inspections")
    table.available = False

    assert client.post(f"/inspections/{inspection_id}/run").status_code == 202
    assert client.get(f"/inspections/{inspection_id}").json()["decision"] == "FAIL"
    assert persistence.dirty_count() == 1

    table.available = True
    assert main.retry_pending_work()["unsaved_records"] == 0
    restart()
    detail = client.get(f"/inspections/{inspection_id}").json()
    assert detail["status"] == "done" and detail["decision"] == "FAIL"
    assert detail["machine_logs"] is not None


def test_a_late_retry_never_overwrites_a_newer_change(dynamodb_tables):
    record = {"identification_id": "IDN-1", "status": "receiving", "frames": {},
              "created_at": "2026-12-09T00:00:00Z"}
    persistence.create("identification", record)
    stale = persistence.to_item("identification", {**record, "record_version": 1, "status": "old"})

    record["status"] = "done"
    persistence.save("identification", record)                       # version 2
    with pytest.raises(dynamodb_client.AlreadyExists):
        dynamodb_client.put_record(dynamodb_client.IDENTIFICATIONS_TABLE, stale,
                                   "identification_id", newer_than_stored=True)
    assert persistence.fetch("identification", "IDN-1")["status"] == "done"


# ------------------------------------------------------------
# Registration: no duplicates, no overwriting
# ------------------------------------------------------------

def test_registration_never_overwrites_a_stored_board(client, s3):
    test_api.register_board(client, board_id="PCB-777")
    restart()
    main.boards.clear()        # another process's board, not in this cache

    response = test_api.register_board(client, board_id="PCB-777")
    assert response.status_code == 409
    assert persistence.fetch("board", "PCB-777")["board_name"] == "Test PCB"


def stored_board(board_id):
    """A board another backend process registered."""
    return {
        "board_id": board_id, "board_name": "Elsewhere", "width_mm": 53, "height_mm": 27,
        "plan": main.scan_plan_or_422(53, 27), "references": {}, "reference_regions": [],
        "status": "registered", "created_at": "2026-12-01T00:00:00Z",
    }


def test_automatic_ids_skip_boards_stored_by_others(client, s3):
    persistence.create("board", stored_board("PCB-0001"))   # not in this cache

    response = client.post("/boards", json={"board_name": "New", "width_mm": 53, "height_mm": 27})
    assert response.status_code == 201
    assert response.json()["board_id"] == "PCB-0002"
    assert persistence.fetch("board", "PCB-0001")["board_name"] == "Elsewhere"   # untouched


def test_unusable_items_in_the_tables_are_skipped(client, s3, dynamodb_tables):
    main.persistence.dynamodb_client.table("Boards").put_item(Item={
        "board_id": "TEST-abc", "board_name": "Connection test", "test_record": True,
    })
    test_api.register_board(client)

    summary = restart()
    assert summary["boards"] == 1
    assert [board["board_id"] for board in client.get("/boards").json()["boards"]] == ["PCB-001"]


# ------------------------------------------------------------
# Paging and file access
# ------------------------------------------------------------

def test_lists_can_be_paged(client, s3):
    for number in range(1, 4):
        assert test_api.register_board(client, board_id=f"PCB-00{number}").status_code == 201
    page = client.get("/boards", params={"limit": 2, "offset": 1}).json()
    assert page["total"] == 3
    assert [board["board_id"] for board in page["boards"]] == ["PCB-002", "PCB-003"]

    ids = [test_api.new_inspection(client) for _ in range(3)]
    page = client.get("/inspections", params={"limit": 1}).json()
    assert page["total"] == 3 and len(page["inspections"]) == 1
    assert page["inspections"][0]["inspection_id"] in ids


def test_files_outside_storage_are_refused(client):
    for path in ("/files/../main.py", "/files/boards/../../main.py", "/files/secret.txt",
                 "/files/machine_logs/x.csv"):
        assert client.get(path).status_code == 404


def test_health_reports_storage(client, s3):
    test_api.register_board(client)
    restart()
    storage = client.get("/health").json()["storage"]
    assert storage["records_loaded"] is True and storage["unsaved_changes"] == 0
    assert storage["recovery"]["boards"] == 1


# ------------------------------------------------------------
# Scan plans, the local cache, item size, failed registrations
# and identifications without their table
# ------------------------------------------------------------

def test_scan_plan_is_restored_as_registered_not_recomputed(client, s3, monkeypatch):
    from backend.services import persistence
    from inspection.scan_plan import ScanPlan

    test_api.register_board(client)
    plan = main.boards["PCB-001"]["plan"]
    assert persistence.plan_from_dict(plan.to_dict()).to_dict() == plan.to_dict()

    # The camera calibration changes; the registered board keeps its plan.
    monkeypatch.setattr(main, "plan_scan", lambda *args, **kwargs: pytest.fail("plan recomputed"))
    restart()
    restored = main.boards["PCB-001"]
    assert isinstance(restored["plan"], ScanPlan)
    assert restored["plan"].to_dict() == plan.to_dict()


def test_cached_file_is_used_and_a_missing_one_comes_from_s3(client, s3, monkeypatch):
    inspection_id, detail = completed_inspection(client)
    key = detail["regions"][0]["s3_key"]
    path = main.local_path(key)
    assert path.is_file()

    downloads = []
    real_download = s3_client.download_file
    monkeypatch.setattr(s3_client, "download_file",
                        lambda k, p: downloads.append(k) or real_download(k, p))

    assert main.cached_file(key) == path and downloads == []          # cache hit
    path.unlink()
    assert main.cached_file(key) == path and downloads == [key]       # miss: S3
    assert path.read_bytes() == s3_object(s3, key)

    # Neither local nor in S3: not found, never a broken file.
    path.unlink()
    s3.objects.pop((s3_client.BUCKET_NAME, key))
    assert client.get(f"/files/{key}").status_code == 404


def test_an_item_too_large_for_dynamodb_keeps_its_big_fields_in_s3(client, s3, dynamodb_tables, monkeypatch):
    inspection_id, detail = completed_inspection(client)
    monkeypatch.setattr(persistence, "ITEM_LIMIT_BYTES", 20_000)

    inspection = main.inspections[inspection_id]
    many = [{"region_no": 1, "n": i, "bbox_mm": [1.5, 2.25, 3.0, 4.5], "note": "x" * 100}
            for i in range(400)]
    inspection["cv_candidates"] = many
    assert main.save_record("inspection", inspection)

    item = dynamodb_tables["Inspections"].items[(inspection_id,)]
    assert item["cv_candidates"] == {"__s3_json__": f"inspections/{inspection_id}/record/cv_candidates.json"}
    assert persistence.item_size(item) <= 20_000

    restart()
    assert client.get(f"/inspections/{inspection_id}").json()["cv_candidates"] == many


def test_failed_golden_registration_leaves_nothing_behind(client, s3, monkeypatch):
    design = generate_design(21, 40, 20)

    def broken(*args, **kwargs):
        raise RuntimeError("simulated failure after the golden images were stored")

    original = main.design_features
    monkeypatch.setattr(main, "design_features", broken)
    with pytest.raises(RuntimeError):
        register(client, png(design), width_mm=40, height_mm=20)

    assert main.boards == {}
    assert dynamodb_client.table("Boards").items == {}
    assert not [key for (_, key) in s3.objects if key.startswith("boards/")]
    # The ID is free again and the next registration works. (Only the
    # patched function is restored: undoing everything would also drop
    # the AWS fakes.)
    monkeypatch.setattr(main, "design_features", original)
    again = register(client, png(design), width_mm=40, height_mm=20)
    assert again.status_code == 201, again.text


def test_identifications_run_in_memory_while_their_table_does_not_exist(client, s3, dynamodb_tables):
    dynamodb_client.table("InspectraIdentifications").exists = False
    design = generate_design(21, 40, 20)
    board_id = register(client, png(design), width_mm=40, height_mm=20).json()["board_id"]

    main.MOCK_DECISION = "PASS"
    response = inspect(client, photo_of(design))
    assert response.status_code == 200, response.text          # not a 503
    body = response.json()
    assert body["board_id"] == board_id

    storage = client.get("/health").json()["storage"]
    assert "identification" in storage["memory_only"]
    assert persistence.dirty_count() == 0                        # no endless retries

    # Boards and inspections still persist; the identification is gone.
    summary = restart()
    assert summary["boards"] == 1 and summary["inspections"] == 1
    assert "identification" in summary["memory_only"]
    assert client.get(f"/identifications/{body['identification_id']}").status_code == 404
    assert client.get(f"/inspections/{body['inspection_id']}").json()["decision"] == "PASS"

