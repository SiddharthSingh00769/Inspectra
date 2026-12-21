"""Dashboard reads must reflect DynamoDB without changing working state."""

import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import numpy as np

from fastapi.testclient import TestClient

from backend import main
from backend.aws import dynamodb_client


def inspection(inspection_id, status="done"):
    return {
        "inspection_id": inspection_id, "board_id": "PCB-1", "status": status,
        "decision": "PASS" if status == "done" else None,
        "defects": [], "model_version": None, "created_at": "2026-01-01T00:00:00Z",
        "total_regions": 1, "timings": {"total_inspection_ms": 100},
    }


class CloudInspectionTests(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(main.app)

    def test_list_and_stats_use_cloud_without_mutating_working_records(self):
        stale = inspection("deleted")
        active = inspection("working", "inspecting")
        cloud = {"saved": inspection("saved"), "working": active}
        with patch.dict(main.inspections, {"deleted": stale, "working": active}, clear=True):
            with patch.object(main.persistence, "cloud_inspections", return_value=cloud):
                response = self.client.get("/inspections")
                stats = self.client.get("/stats")
            self.assertEqual({x["inspection_id"] for x in response.json()["inspections"]}, set(cloud))
            self.assertEqual(stats.json()["total_inspections"], 1)
            self.assertIs(main.inspections["working"], active)
            self.assertIs(main.inspections["deleted"], stale)

    def test_deleted_detail_is_not_served_from_memory(self):
        with patch.dict(main.inspections, {"deleted": inspection("deleted")}, clear=True):
            with patch.object(main.persistence, "cloud_inspection", return_value=None):
                response = self.client.get("/inspections/deleted")
        self.assertEqual(response.status_code, 404)

    def test_cloud_failure_is_not_reported_as_empty_or_not_found(self):
        with patch.object(main.persistence, "cloud_inspections", side_effect=RuntimeError("offline")):
            self.assertEqual(self.client.get("/inspections").status_code, 503)
            self.assertEqual(self.client.get("/stats").status_code, 503)
        with patch.object(main.persistence, "cloud_inspection", side_effect=RuntimeError("offline")):
            self.assertEqual(self.client.get("/inspections/123").status_code, 503)

    def test_scan_reads_every_page_consistently(self):
        class Table:
            def __init__(self):
                self.calls = []

            def scan(self, **kwargs):
                self.calls.append(kwargs.copy())
                if len(self.calls) == 1:
                    return {"Items": [{"id": "one"}], "LastEvaluatedKey": {"id": "one"}}
                return {"Items": [{"id": "two"}]}

        table = Table()
        with patch.object(dynamodb_client, "table", return_value=table):
            self.assertEqual(len(dynamodb_client.scan_all("test", consistent_read=True)), 2)
        self.assertTrue(all(call["ConsistentRead"] for call in table.calls))
        self.assertEqual(table.calls[1]["ExclusiveStartKey"], {"id": "one"})

    def test_detail_reads_dynamodb_consistently(self):
        class Table:
            def get_item(self, **kwargs):
                self.options = kwargs
                return {"Item": {"inspection_id": "saved"}}

        table = Table()
        with patch.object(dynamodb_client, "table", return_value=table):
            result = dynamodb_client.get_record(
                "Inspections", {"inspection_id": "saved"}, consistent_read=True
            )
        self.assertEqual(result["inspection_id"], "saved")
        self.assertTrue(table.options["ConsistentRead"])

    def test_registered_boards_read_cloud_but_machine_cache_stays_unchanged(self):
        stale = {"board_id": "deleted", "created_at": "2026-01-01T00:00:00Z"}
        saved = {"board_id": "saved", "created_at": "2026-01-02T00:00:00Z"}
        with patch.dict(main.boards, {"deleted": stale}, clear=True):
            with patch.object(main.persistence, "cloud_boards", return_value={"saved": saved}):
                with patch.object(main, "board_response", side_effect=lambda board: board):
                    cloud = self.client.get("/boards?source=cloud")
                    cached = self.client.get("/boards")
            self.assertEqual([b["board_id"] for b in cloud.json()["boards"]], ["saved"])
            self.assertEqual([b["board_id"] for b in cached.json()["boards"]], ["deleted"])
            self.assertIs(main.boards["deleted"], stale)

    def test_cloud_board_failure_returns_503(self):
        with patch.object(main.persistence, "cloud_boards", side_effect=RuntimeError("offline")):
            self.assertEqual(self.client.get("/boards?source=cloud").status_code, 503)

    def test_duplicate_check_does_not_score_deleted_cached_board(self):
        analysis = SimpleNamespace(
            provisional_size=lambda: (10, 10), board_image=np.zeros((10, 10, 3), dtype=np.uint8),
            board_px=(10, 10), measured=True,
        )
        stale = {"board_id": "deleted", "board_name": "Deleted"}
        saved = {"board_id": "saved", "board_name": "Saved"}
        candidate = SimpleNamespace(score=1, dimensions_consistent=True)
        with patch.dict(main.boards, {"deleted": stale}, clear=True):
            with patch.object(main.persistence, "cloud_boards", return_value={"saved": saved}), \
                 patch.object(main, "image_boundary", return_value=object()), \
                 patch.object(main, "identifiable", return_value=True), \
                 patch.object(main, "design_profile", side_effect=lambda board: board["board_id"]), \
                 patch.object(main, "score_candidate", return_value=candidate) as score:
                result = main.similar_designs(analysis)
            self.assertIs(main.boards["deleted"], stale)
        self.assertEqual([item["board_id"] for item in result], ["saved"])
        self.assertEqual(score.call_args.args[3], "saved")

    def test_photo_identification_uses_cloud_candidates_only(self):
        analysis = SimpleNamespace(
            board_image=np.zeros((10, 10, 3), dtype=np.uint8), board_px=(10, 10),
            provisional_size=lambda: (10, 10), measured=False, warnings=[],
            to_dict=lambda: {},
        )
        result = SimpleNamespace(result="UNKNOWN", board_id=None, to_dict=lambda: {"result": "UNKNOWN"})
        stale = {"board_id": "deleted"}
        saved = {"board_id": "saved", "golden": {"board_key": "golden.png"}}
        with patch.dict(main.boards, {"deleted": stale}, clear=True), \
             patch.object(main.persistence, "cloud_boards", return_value={"saved": saved}), \
             patch.object(main, "analyse_upload", new_callable=AsyncMock, return_value=(analysis, b"image", ".png")), \
             patch.object(main, "identifiable", return_value=True), \
             patch.object(main, "image_boundary", return_value=object()), \
             patch.object(main, "design_profile", side_effect=lambda board: board["board_id"]), \
             patch.object(main, "identify", return_value=result) as identify, \
             patch.object(main, "store_file", return_value=True), \
             patch.object(main, "create_record"), \
             patch.object(main, "identification_response", return_value={}), \
             patch.object(main, "board_preview", return_value="preview"), \
             patch.object(main, "save_region_file", return_value="region.png"), \
             patch.object(main, "save_record"), patch.object(main, "run_inspection"):
            response = self.client.post("/inspections/from-photo", files={"file": ("board.png", b"image", "image/png")})
        self.assertEqual(response.status_code, 200)
        # Old: self.assertIsNone(response.json()["inspection_id"]). An
        # unidentified board now gets an inspection that ends as FAIL.
        self.assertIsNotNone(response.json()["inspection_id"])
        self.assertEqual(identify.call_args.args[2], ["saved"])

    def test_cloud_design_failure_returns_503(self):
        with patch.object(main.persistence, "cloud_boards", side_effect=RuntimeError("offline")):
            with self.assertRaises(main.HTTPException) as error:
                main.current_designs()
        self.assertEqual(error.exception.status_code, 503)

    def test_manual_photo_selection_rejects_deleted_cached_board(self):
        analysis = SimpleNamespace()
        with patch.dict(main.boards, {"deleted": {"board_id": "deleted"}}, clear=True), \
             patch.object(main.persistence, "cloud_boards", return_value={}), \
             patch.object(main, "analyse_upload", new_callable=AsyncMock, return_value=(analysis, b"image", ".png")):
            response = self.client.post(
                "/inspections/from-photo", data={"board_id": "deleted"},
                files={"file": ("board.png", b"image", "image/png")},
            )
        self.assertEqual(response.status_code, 404)

    def test_sweep_cloud_failure_does_not_change_identification_state(self):
        identification = {"identification_id": "IDN-1", "status": "receiving", "frames": {}}
        with patch.dict(main.identifications, {"IDN-1": identification}, clear=True), \
             patch.object(main.persistence, "cloud_boards", side_effect=RuntimeError("offline")):
            response = self.client.post("/identifications/IDN-1/run")
        self.assertEqual(response.status_code, 503)
        self.assertEqual(identification["status"], "receiving")

    def test_overview_identification_uses_cloud_candidates_only(self):
        identification = {
            "identification_id": "IDN-1", "status": "receiving",
            "frames": {1: {"frame_no": 1, "s3_key": "frame", "camera_x_mm": 0}},
        }
        overview = SimpleNamespace(boundary=object(), stitch=None, to_dict=lambda: {})
        result = SimpleNamespace(result="UNKNOWN", board_id=None, to_dict=lambda: {"result": "UNKNOWN"})
        saved = {"board_id": "saved"}
        with patch.dict(main.identifications, {"IDN-1": identification}, clear=True), \
             patch.dict(main.boards, {"deleted": {"board_id": "deleted"}}, clear=True), \
             patch.object(main.persistence, "cloud_boards", return_value={"saved": saved}), \
             patch.object(main, "save_record"), patch.object(main, "load_stored_image", return_value=object()), \
             patch.object(main, "assess_sweep", return_value=SimpleNamespace(complete=True, reason="ok")), \
             patch.object(main, "build_overview", return_value=overview), \
             patch.object(main, "identifiable", return_value=True), \
             patch.object(main, "design_profile", side_effect=lambda board: board["board_id"]), \
             patch.object(main, "identify", return_value=result) as identify, \
             patch.object(main, "save_overview_images"), \
             patch.object(main, "identification_response", return_value={"status": "done"}):
            response = self.client.post("/identifications/IDN-1/run")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(identify.call_args.args[2], ["saved"])


if __name__ == "__main__":
    unittest.main()
