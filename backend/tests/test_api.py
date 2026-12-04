import os
import sys
import tempfile
from pathlib import Path

# Use a throwaway storage folder so tests never touch storage/.
os.environ["INSPECTRA_STORAGE_DIR"] = tempfile.mkdtemp(prefix="inspectra-test-")

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest
from fastapi.testclient import TestClient

import main


PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 32


@pytest.fixture(autouse=True)
def reset_state(monkeypatch):
    main.boards.clear()
    main.inspections.clear()
    monkeypatch.setattr(main, "MOCK_DECISION", "FAIL")
    yield


@pytest.fixture
def client():
    return TestClient(main.app)


def register_board(client, board_id="PCB-001"):
    return client.post("/boards", json={
        "board_id": board_id,
        "board_name": "Test PCB",
        "width_mm": 53,
        "height_mm": 27
    })


def upload(client, inspection_id, region_no, name="r.png", data=PNG):
    return client.post(
        f"/inspections/{inspection_id}/regions",
        data={"region_no": region_no, "scan_x_mm": 0, "overlap": 0.2},
        files={"file": (name, data, "image/png")}
    )


def ready_inspection(client):
    register_board(client)
    inspection_id = client.post(
        "/inspections", json={"board_id": "PCB-001"}
    ).json()["inspection_id"]
    for region_no in main.REGION_NUMBERS:
        assert upload(client, inspection_id, region_no).status_code == 200
    return inspection_id


def test_create_board_matches_contract(client):
    response = register_board(client)
    assert response.status_code == 201
    assert response.json() == {
        "message": "Board registered successfully",
        "board_id": "PCB-001",
        "status": "registered"
    }
    assert register_board(client).status_code == 409


def test_board_id_rejects_path_characters(client):
    assert register_board(client, "../evil").status_code == 422


def test_upload_rejects_fake_image(client):
    register_board(client)
    inspection_id = client.post(
        "/inspections", json={"board_id": "PCB-001"}
    ).json()["inspection_id"]
    response = upload(client, inspection_id, 1, data=b"not an image")
    assert response.status_code == 400


def test_upload_response_matches_contract(client):
    register_board(client)
    inspection_id = client.post(
        "/inspections", json={"board_id": "PCB-001"}
    ).json()["inspection_id"]
    body = upload(client, inspection_id, 1).json()
    assert body["scan_x_mm"] == 0
    assert body["overlap"] == 0.2
    assert body["s3_key"] == f"inspections/{inspection_id}/region_1.png"


def test_reupload_with_other_extension_removes_old_file(client):
    register_board(client)
    inspection_id = client.post(
        "/inspections", json={"board_id": "PCB-001"}
    ).json()["inspection_id"]
    upload(client, inspection_id, 1, "a.png", PNG)
    upload(client, inspection_id, 1, "a.jpg", JPEG)
    folder = main.STORAGE_ROOT / "inspections" / inspection_id
    assert [path.name for path in folder.iterdir()] == ["region_1.jpg"]


def test_full_flow(client):
    inspection_id = ready_inspection(client)

    run = client.post(f"/inspections/{inspection_id}/run")
    assert run.status_code == 202
    assert run.json()["status"] == "inspecting"

    detail = client.get(f"/inspections/{inspection_id}").json()
    assert detail["status"] == "done"
    assert detail["decision"] == "FAIL"
    assert set(detail["timings"]) == {
        "upload_ms", "cv_inspection_ms", "ai_inspection_ms", "total_inspection_ms"
    }
    assert detail["created_at"].endswith("Z")
    assert "local_path" not in detail["regions"][0]

    image = client.get(detail["regions"][0]["image_url"])
    assert image.status_code == 200
    assert image.content == PNG

    assert client.post(f"/inspections/{inspection_id}/run").status_code == 409

    assert client.post(
        f"/inspections/{inspection_id}/sorted", json={"tray": "PASS"}
    ).status_code == 400
    assert client.post(
        f"/inspections/{inspection_id}/sorted", json={"tray": "FAIL"}
    ).status_code == 200
    assert client.post(
        f"/inspections/{inspection_id}/sorted", json={"tray": "FAIL"}
    ).status_code == 409

    stats = client.get("/stats").json()
    assert stats["fail_count"] == 1
    assert set(stats["defects_by_class"]) == set(main.DEFECT_CLASSES)
    assert stats["defects_by_class"]["open"] == 1
    assert stats["defects_by_region"]["1"] == 1


def test_failed_run_can_be_retried(client, monkeypatch):
    inspection_id = ready_inspection(client)

    def broken(region_images):
        raise RuntimeError("model crashed")

    monkeypatch.setattr(main, "mock_ai_inspect", broken)
    client.post(f"/inspections/{inspection_id}/run")
    detail = client.get(f"/inspections/{inspection_id}").json()
    assert detail["status"] == "error"
    assert detail["error"] == "model crashed"

    monkeypatch.undo()
    monkeypatch.setattr(main, "MOCK_DECISION", "PASS")
    assert client.post(f"/inspections/{inspection_id}/run").status_code == 202
    assert client.get(f"/inspections/{inspection_id}").json()["status"] == "done"


def test_history_date_filters(client):
    register_board(client)
    created = client.post("/inspections", json={"board_id": "PCB-001"}).json()
    day = created["created_at"][:10]

    assert client.get("/inspections", params={"to": day}).json()["total"] == 1
    assert client.get(
        "/inspections", params={"from": created["created_at"]}
    ).json()["total"] == 1
    assert client.get(
        "/inspections", params={"from": "2999-01-01"}
    ).json()["total"] == 0
    assert client.get(
        "/inspections", params={"from": "garbage"}
    ).status_code == 400


def test_reference_upload(client):
    register_board(client)
    response = client.post(
        "/boards/PCB-001/references",
        data={"region_no": 1, "scan_x_mm": 0, "overlap": 0.2},
        files={"file": ("ref.png", PNG, "image/png")}
    )
    assert response.status_code == 201
    boards = client.get("/boards").json()["boards"]
    assert boards[0]["reference_regions"] == ["references/PCB-001/region_1.png"]
