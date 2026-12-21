"""Prototype PCB removal, with no real cloud resources or dashboard data."""
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient

from backend import main


DATA = {"board_name": "Camera", "created_at": "2026-12-01T00:00:00Z", "record_version": 3}
KEY = "boards/PCB-0001/golden/golden_board.png"


@pytest.fixture
def station(monkeypatch, tmp_path):
    client = TestClient(main.app, base_url="http://127.0.0.1:8000", client=("127.0.0.1", 42100))
    client.headers["origin"] = "http://localhost:3000"
    board = dict(DATA, board_id="PCB-0001")
    monkeypatch.setattr(main, "boards", {"PCB-0001": board, "PCB-0002": {}})
    monkeypatch.setattr(main, "TAKEN_BOARD_IDS", set())
    monkeypatch.setattr(main, "inspections", {"old": {"board_id": "PCB-0001", "status": "done"}})
    monkeypatch.setattr(main, "STORAGE_ROOT", tmp_path)
    monkeypatch.setattr(main, "STORAGE_STATUS", {"loaded": True})
    monkeypatch.setattr(main.persistence, "dirty_count", lambda: 0)
    monkeypatch.setattr(main.persistence, "forget", Mock())
    monkeypatch.setattr(main.persistence, "cloud_inspections", Mock(return_value={}))
    table = Mock()
    table.get_item.return_value = {"Item": board}
    monkeypatch.setattr(main.dynamodb_client, "table", lambda _: table)
    monkeypatch.setattr(main.s3_client, "list_files", lambda prefix: [KEY] if KEY.startswith(prefix) else [])
    monkeypatch.setattr(main.s3_client, "delete_file", Mock())
    for key in (KEY, KEY.replace("0001", "0002"), "inspections/old/annotated.png"):
        path = tmp_path / key
        path.parent.mkdir(parents=True)
        path.write_bytes(b"photo")
    return client, table


def remove(client, **changes):
    return client.request("DELETE", "/boards/PCB-0001", json={**DATA, **changes})


def test_delete_only_confirmed_registration(station):
    client, table = station
    assert remove(client).json() == {"board_id": "PCB-0001", "files_failed": 0}
    args = table.delete_item.call_args.kwargs
    assert args["Key"] == {"board_id": "PCB-0001"}
    assert "record_version = :version" in args["ConditionExpression"]
    assert args["ExpressionAttributeValues"][":version"] == 3
    main.s3_client.delete_file.assert_called_once_with(KEY)
    assert not main.local_path(KEY).exists()
    assert main.local_path(KEY.replace("0001", "0002")).exists()
    assert main.local_path("inspections/old/annotated.png").exists()
    assert main.inspections["old"]["status"] == "done"
    assert list(main.boards) == ["PCB-0002"]
    assert main.generate_board_id() != "PCB-0001"


@pytest.mark.parametrize("change", [{"board_name": "Wrong"}, {"record_version": 2}, {"created_at": "old"}])
def test_stale_or_wrong_confirmation(station, change):
    client, table = station
    assert remove(client, **change).status_code == 409
    table.delete_item.assert_not_called()
    main.s3_client.delete_file.assert_not_called()


def test_block_active_work_and_unavailable_storage(station):
    client, table = station
    with main.contextmanager(main.board_access)():
        assert remove(client).status_code == 409
    main.inspections["old"]["status"] = "receiving"
    assert remove(client).status_code == 409
    main.inspections["old"]["status"] = "done"
    main.persistence.cloud_inspections.return_value = {"remote": {"board_id": "PCB-0001", "status": "inspecting"}}
    assert remove(client).status_code == 409
    main.persistence.cloud_inspections.side_effect = RuntimeError("offline")
    assert remove(client).status_code == 503
    table.delete_item.assert_not_called()
    main.s3_client.delete_file.assert_not_called()


def test_no_file_deletion_on_database_conflict(station, monkeypatch):
    client, _ = station
    monkeypatch.setattr(main.dynamodb_client, "delete_registration", Mock(side_effect=main.AlreadyExists()))
    assert remove(client).status_code == 409
    assert main.local_path(KEY).exists() and "PCB-0001" in main.boards
    main.s3_client.delete_file.assert_not_called()


def test_partial_cleanup_reported(station):
    client, _ = station
    main.s3_client.delete_file.side_effect = RuntimeError("denied")
    assert remove(client).json()["files_failed"] == 1


@pytest.mark.parametrize("header", [{"origin": "https://outside.example"}, {"x-forwarded-for": "127.0.0.1"},
                                    {"host": "public.example"}])
def test_reject_nonlocal_or_proxied(station, header):
    client, table = station
    client.headers.update(header)
    assert remove(client).status_code == 403
    table.get_item.assert_not_called()
    table.delete_item.assert_not_called()


@pytest.mark.parametrize("scheme", ["http", "https"])
def test_ec2_same_origin_needs_no_key(station, scheme):
    _, table = station
    origin = scheme + "://inspectra.example"
    client = TestClient(main.app, base_url=origin, client=("192.0.2.1", 40000))
    client.headers.update({"origin": origin, "x-forwarded-for": "192.0.2.1"})
    assert remove(client).status_code == 200
    table.delete_item.assert_called_once()


@pytest.mark.parametrize("origin", [None, "null", "http://other.example", "http://localhost:3000"])
def test_remote_dashboard_rejects_missing_or_unrelated_origin(station, origin):
    _, table = station
    client = TestClient(main.app, base_url="http://inspectra.example", client=("192.0.2.1", 40000))
    if origin:
        client.headers["origin"] = origin
    assert remove(client).status_code == 403
    table.get_item.assert_not_called()
