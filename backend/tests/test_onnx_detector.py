"""Model compatibility, detection coordinates and inspection failure handling."""

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
import pytest

from backend import main
from inspection.onnx_detector import detect_board, load_detector


CLASSES = ["mousebite", "spur", "missing_hole", "short", "open", "spurious_copper"]


def cv_candidate(box=(0.25, 0.5, 1, 1.5)):
    return {"bbox_px": [10, 20, 40, 60], "bbox_mm": list(box), "area_px": 100,
            "mean_difference": 50, "confidence": 0.2, "region_no": 1}


def test_letterbox_coordinate_mapping_and_class_aware_nms():
    predictions = np.zeros((1, 10, 8400), dtype=np.float32)
    for index, score, cls in [(0, 0.9, 0), (1, 0.8, 0), (2, 0.85, 2)]:
        predictions[0, :4, index] = [100, 200, 40, 20]
        predictions[0, 4 + cls, index] = score
    # A detection wholly inside the padding must not become a board defect.
    predictions[0, :4, 3] = [100, 20, 20, 20]
    predictions[0, 4, 3] = 0.95

    class Session:
        def get_inputs(self):
            return [SimpleNamespace(name="images")]

        def run(self, _outputs, inputs):
            tensor = inputs["images"]
            assert tensor.shape == (1, 3, 640, 640)
            assert tensor.dtype == np.float32
            assert tensor[0, 2, 160, 0] == 1  # BGR blue is RGB channel 2.
            return [predictions]

    image = np.zeros((640, 1280, 3), dtype=np.uint8)
    image[:, :, 0] = 255
    defects = detect_board(Session(), CLASSES, image, 1)
    assert len(defects) == 2
    assert {item["class"] for item in defects} == {"mousebite", "missing_hole"}
    for item in defects:
        assert item["bbox"] == pytest.approx([160, 60, 240, 100])
        assert item["source"] == "AI"


def test_actual_model_loads_and_runs_on_cpu():
    model = str(Path(__file__).resolve().parents[2] / "models" / "best.onnx")
    session, classes, version = load_detector(model)
    assert classes == CLASSES
    assert version.startswith("best.onnx (sha256:")
    result = detect_board(session, classes, np.zeros((320, 640, 3), dtype=np.uint8), 1)
    assert all(item["class"] in CLASSES and 0 <= item["confidence"] <= 1 for item in result)


def test_confidence_cutoff_and_independent_cv_review():
    predictions = np.zeros((1, 10, 8400), dtype=np.float32)
    for index, score in enumerate((0.64, 0.65, 0.8)):
        predictions[0, :4, index] = [100 + index * 100, 100, 20, 20]
        predictions[0, 4, index] = score

    class Session:
        def get_inputs(self):
            return [SimpleNamespace(name="images")]

        def run(self, _outputs, _inputs):
            return [predictions]

    defects = detect_board(Session(), CLASSES, np.zeros((640, 640, 3), dtype=np.uint8), 1)
    assert [item["confidence"] for item in defects] == pytest.approx([0.8, 0.65])
    assert main.decide(defects)[0] == "FAIL"

    predictions[0, 4, 1:3] = 0
    no_ai_defects = detect_board(Session(), CLASSES, np.zeros((640, 640, 3), dtype=np.uint8), 1)
    assert no_ai_defects == []
    assert main.decide(no_ai_defects)[0] == "PASS"
    cv_difference = {"region_no": 1, "bbox_mm": [1, 1, 2, 2]}
    assert main.decide(no_ai_defects, [cv_difference])[0] == "FAIL"


def test_missing_model_fails_instead_of_passing_inspection(tmp_path):
    with pytest.raises(RuntimeError, match="AI model not found"):
        load_detector(str(tmp_path / "missing.onnx"))


def test_model_failure_marks_inspection_as_error():
    record = {"inspection_id": "INS-test", "board_id": "PCB-test", "comparison_mode": "whole_board",
              "status": "inspecting", "plan": main.whole_board_plan(10, 5),
              "regions": {1: {"region_no": 1, "upload_ms": 0}}}
    with patch.dict(main.inspections, {"INS-test": record}, clear=True), \
         patch.dict(main.boards, {"PCB-test": {}}, clear=True), \
         patch.object(main, "cv_inspect", return_value={"defects": [cv_candidate()], "regions": [], "alignment_failures": []}), \
         patch.object(main, "ai_inspect", side_effect=RuntimeError("model failed")), \
         patch.object(main, "save_record"), \
         patch.object(main, "upload_stitched_image") as upload, \
         patch.object(main.iot_mqtt.link, "publish_result") as mqtt:
        main.process_inspection("INS-test")
    assert record["status"] == "error"
    assert record["error"] == "model failed"
    upload.assert_not_called()
    mqtt.assert_not_called()


def test_model_detection_drives_existing_decision_and_sorting_message():
    record = {"inspection_id": "INS-test", "board_id": "PCB-test", "comparison_mode": "whole_board",
              "status": "inspecting", "plan": main.whole_board_plan(10, 5),
              "regions": {1: {"region_no": 1, "planned_x_mm": 0, "scan_x_mm": 0, "px_per_mm": 40, "upload_ms": 0}}}
    detection = {"class": "open", "bbox": [10, 20, 40, 60], "confidence": 0.9, "source": "AI", "region_no": 1}
    with patch.dict(main.inspections, {"INS-test": record}, clear=True), \
         patch.dict(main.boards, {"PCB-test": {}}, clear=True), \
         patch.object(main, "cv_inspect", return_value={"defects": [cv_candidate()], "regions": [{"region_no": 1, "aligned": True, "alignment_transform": np.eye(2, 3)}], "alignment_failures": []}), \
         patch.object(main, "ai_inspect", return_value={"defects": [detection], "model_version": "test"}), \
         patch.object(main, "save_annotated_images", return_value=["annotated.png"]) as annotate, \
         patch.object(main, "save_record", return_value=True), \
         patch.object(main, "complete_photo_batch_item") as complete_batch, \
         patch.object(main, "upload_stitched_image"), \
         patch.object(main.notifications, "publish"), \
         patch.object(main.iot_mqtt.link, "publish_result") as mqtt:
        main.process_inspection("INS-test")
    assert record["status"] == "done"
    assert record["decision"] == "FAIL"
    assert record["defects"][0]["class"] == "open"
    assert record["failure_stage"] == "comparison"
    assert "open" in record["failure_reason"]
    assert record["defects"][0]["bbox_mm"] == pytest.approx([0.25, 0.5, 1, 1.5])
    assert annotate.call_args.args[4][0]["class"] == "open"
    complete_batch.assert_called_once_with("INS-test")
    mqtt.assert_called_once_with(record)


def test_cv_pass_skips_ai_and_alignment_failure_is_fail():
    for failures, expected in [([], "PASS"), ([{"reason": "alignment failed"}], "FAIL")]:
        record = {"inspection_id": "INS-test", "board_id": "PCB-test", "comparison_mode": "whole_board",
                  "status": "inspecting", "plan": main.whole_board_plan(10, 5),
                  "regions": {1: {"region_no": 1, "upload_ms": 0}}}
        with patch.dict(main.inspections, {"INS-test": record}, clear=True), \
             patch.dict(main.boards, {"PCB-test": {}}, clear=True), \
             patch.object(main, "cv_inspect", return_value={"defects": [], "regions": [], "alignment_failures": failures}), \
             patch.object(main, "ai_inspect") as ai, \
             patch.object(main, "save_annotated_images", return_value=[]), \
             patch.object(main, "save_record", return_value=True), \
             patch.object(main, "upload_stitched_image"), \
             patch.object(main.notifications, "publish"), \
             patch.object(main.iot_mqtt.link, "publish_result"):
            main.process_inspection("INS-test")
        ai.assert_not_called()
        assert record["decision"] == expected
        if failures:
            assert record["failure_reason"] == "alignment failed"
            assert record["failure_stage"] == "comparison"
            message = main.iot_mqtt.link.result_message(record)
            assert message["decision"] == message["tray"] == "FAIL"
            assert message["failure_reason"] == "alignment failed"
        assert record["model_version"] is None
        assert record["timings"]["ai_inspection_ms"] == 0


def test_alignment_matching_ignores_unrelated_ai_and_fails_unidentified_cv():
    region = {"region_no": 1, "planned_x_mm": 0, "scan_x_mm": 0, "px_per_mm": 40}
    detection = {"class": "open", "bbox": [10, 20, 40, 60], "confidence": 0.9,
                 "source": "AI", "region_no": 1, "bbox_mm": [0.25, 0.5, 1, 1.5]}
    # A shift of 40 canonical pixels moves the AI box by one millimetre.
    transform = np.array([[1, 0, main.CAMERA.canonical_px_per_mm], [0, 1, 0]], dtype=np.float32)
    aligned = main.aligned_ai_for_matching([detection], {1: region},
                                           [{"region_no": 1, "aligned": True, "alignment_transform": transform}])[0][1]
    near = cv_candidate((1.25, 0.5, 2, 1.5))
    distant = cv_candidate((5, 5, 6, 6))
    assert main.cv_ai_match(near, aligned)
    assert not main.cv_ai_match(distant, aligned)
    assert main.unexplained_cv_candidates([near, distant], [aligned]) == [distant]
    decision, reasons = main.decide([aligned], [near, distant])
    assert decision == "FAIL"
    assert any("not classified" in reason for reason in reasons)
    assert main.decide([], [distant])[0] == "FAIL"


def test_unrelated_ai_detection_does_not_classify_cv_difference():
    record = {"inspection_id": "INS-test", "board_id": "PCB-test", "comparison_mode": "whole_board",
              "status": "inspecting", "plan": main.whole_board_plan(10, 5),
              "regions": {1: {"region_no": 1, "planned_x_mm": 0, "scan_x_mm": 0,
                              "px_per_mm": 40, "upload_ms": 0}}}
    detection = {"class": "open", "bbox": [200, 200, 240, 240], "confidence": 0.9,
                 "source": "AI", "region_no": 1}
    cv_result = {"defects": [cv_candidate()], "alignment_failures": [],
                 "regions": [{"region_no": 1, "aligned": True, "alignment_transform": np.eye(2, 3)}]}
    with patch.dict(main.inspections, {"INS-test": record}, clear=True), \
         patch.dict(main.boards, {"PCB-test": {}}, clear=True), \
         patch.object(main, "cv_inspect", return_value=cv_result), \
         patch.object(main, "ai_inspect", return_value={"defects": [detection], "model_version": "test"}) as ai, \
         patch.object(main, "save_annotated_images", return_value=[]), \
         patch.object(main, "save_record", return_value=True), \
         patch.object(main, "upload_stitched_image"), \
         patch.object(main.notifications, "publish"), \
         patch.object(main.iot_mqtt.link, "publish_result"):
        main.process_inspection("INS-test")
    ai.assert_called_once()
    assert record["decision"] == "FAIL"
    assert record["defects"] == []
    assert len(record["cv_candidates"]) == 1
    assert "not classified" in record["failure_reasons"][0]
    assert record["failure_stage"] == "comparison"
    assert "OpenCV" in record["failure_reason"]
