"""PASS and FAIL across persistence, dashboard reads and the MQTT sorter."""
import json

from fastapi.testclient import TestClient

from backend import main
from backend.services import iot_mqtt, persistence


def test_legacy_uncertain_board_is_counted_and_visible_as_fail(monkeypatch):
    reason = "OpenCV could not confirm the differences in the second comparison."
    old = {
        "inspection_id": "INS-legacy", "board_id": "PCB-test",
        "created_at": "2026-12-01T01:02:03Z", "completed_at": "2026-12-01T01:02:05Z",
        "status": "done", "plan": main.whole_board_plan(30, 20).to_dict(),
        "regions": {}, "regions_received": 1, "total_regions": 1,
        "decision": "REVIEW", "review_reasons": [reason], "defects": [],
        "cv_candidates": [], "timings": {"total_inspection_ms": 200},
        "model_version": None, "annotated_images": [], "error": None,
        "sorted_tray": "FAIL", "sorted_at": None,
    }
    passed = dict(old, inspection_id="INS-pass", decision="PASS", review_reasons=[], sorted_tray="PASS")
    monkeypatch.setattr(persistence.dynamodb_client, "scan_all", lambda *a, **kw: [old, passed])
    monkeypatch.setattr(persistence.dynamodb_client, "get_record", lambda *a, **kw: old)
    monkeypatch.setattr(persistence, "cloud_boards", lambda: {})
    client = TestClient(main.app)
    history = client.get("/inspections?decision=FAIL").json()
    assert history["total"] == 1
    detail = client.get("/inspections/INS-legacy").json()
    for result in (history["inspections"][0], detail, iot_mqtt.link.result_message(old)):
        assert result["decision"] == "FAIL"
        assert result["failure_stage"] == "comparison"
        assert result["failure_reason"] == reason
        assert "review_reasons" not in result
    assert detail["failure_reasons"] == [reason]
    assert client.get("/inspections?decision=REVIEW").status_code == 422
    stats = client.get("/stats").json()
    assert stats["total_inspections"] == 2
    assert stats["pass_count"] == stats["fail_count"] == 1
    assert "review_count" not in stats
    board = client.get("/analytics").json()["boards"][0]
    assert board["pass"] == board["fail"] == 1
    assert "review" not in board
    assert old["decision"] == "REVIEW"


def test_uncertain_ai_and_missing_alignment_are_explained(monkeypatch):
    monkeypatch.setattr(main, "MIN_CONFIDENCE", .1)
    monkeypatch.setattr(main, "CLASS_FAIL_CONFIDENCE", {"open": .75})
    decision, reasons = main.decide([{"class": "open", "confidence": .45}])
    assert decision == "FAIL"
    assert "possible open" in reasons[0] and "45.0%" in reasons[0] and "75.0%" in reasons[0]
    assert main.decide([{"class": "open", "confidence": .05}]) == ("PASS", [])
    assert main.decide([], alignment_failures=[{"reason": "Could not align region 2"}]) == (
        "FAIL", ["Could not align region 2"])


def test_mqtt_does_not_exceed_esp32_limit_or_truncate_history():
    reason = "Alignment failed. " + "Repeated diagnostic text. " * 120
    record = {"inspection_id": "INS-long", "board_id": "PCB-test", "decision": "FAIL",
              "failure_stage": "comparison", "failure_reason": reason}
    message = iot_mqtt.link.result_message(record)
    assert message["decision"] == message["tray"] == "FAIL"
    assert message["failure_reason"].startswith("Alignment failed.")
    assert len(json.dumps(message).encode()) <= 1536
    assert record["failure_reason"] == reason
