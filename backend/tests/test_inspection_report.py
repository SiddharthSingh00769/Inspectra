import re

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from backend import main


@pytest.fixture
def report(tmp_path, monkeypatch):
    record = dict(inspection_id="INS-123", board_id="PCB-01", status="done", decision="PASS",
                  created_at="2026-01-01T00:00:00Z",
                  stitched_image={"s3_key": "inspections/INS-123/annotated_stitched.png"})
    history = {"INS-123": record, "INS-OTHER": dict(record, inspection_id="INS-OTHER", status="processing")}
    monkeypatch.setattr(main.persistence, "cloud_inspections", lambda: history)
    monkeypatch.setattr(main, "STORAGE_ROOT", tmp_path)
    monkeypatch.setattr(main, "cached_file", lambda key: tmp_path / key)
    client = TestClient(main.app)

    def download(ids=None):
        return client.post("/inspections/report.pdf", json={"inspection_ids": ids if ids is not None else ["INS-123"]})

    return record, download


def test_download_completed_report(report):
    record, download = report
    path = main.local_path(record["stitched_image"]["s3_key"])
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (90, 60), "green").save(path)
    response = download()
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/pdf"
    assert response.headers["content-disposition"] == 'attachment; filename="Inspectra-History.pdf"'
    assert response.content.startswith(b"%PDF-")
    assert b"/Subtype /Image" in response.content


def test_region_fallback(report):
    record, download = report
    key = "inspections/INS-123/region.png"
    path = main.local_path(key)
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (100, 90), "red").save(path)
    record.update(decision="FAIL", failure_reasons=["Missing component"],
                  annotated_images=[key],
                  defects=[{"class": "missing_component", "confidence": .91,
                            "bbox_mm": [2, 3, 5, 6]}])
    response = download()
    assert response.status_code == 200
    assert b"/Subtype /Image" in response.content


def test_identification_failure_without_image(report):
    record, download = report
    record.update(decision="FAIL", failure_stage="identification", failure_reason="Wrong PCB")
    response = download()
    assert response.status_code == 200
    assert b"/Subtype /Image" not in response.content


def test_unfinished_inspection_has_no_report(report):
    record, download = report
    record.update(status="processing", decision=None)
    assert download().status_code == 409


@pytest.mark.parametrize("stage,ai,cv,reasons,expected", [
    ("comparison", True, True, ["AI detected open."], "Defect detected by both OpenCV and AI."),
    ("comparison", False, True, ["Colour difference 13", "OpenCV found 2 differences not classified by the AI"],
     "Defect detected by OpenCV but could not be classified by AI."),
    ("identification", False, False, ["Selected PCB type mismatch"], "Unable to identify the PCB type."),
    ("comparison", False, False, ["The second comparison could not confirm them."], None),
    ("comparison", True, True, ["AI flagged a possible open below the confirmation threshold."], None),
    ("comparison", False, False, ["Alignment failed."], None),
])
def test_display_reasons_preserve_diagnostics(report, stage, ai, cv, reasons, expected, monkeypatch):
    record, download = report
    record.update(decision="FAIL", failure_stage=stage, failure_reason=reasons[0],
                  failure_reasons=reasons, defects=[{"class": "open"}] if ai else [],
                  cv_candidates=[{}] if cv else [])
    details = main.display_failure(record)
    assert details.get("display_reason") == expected
    assert details["failure_reason"] == reasons[0]
    from backend import inspection_report
    texts = []
    original = inspection_report.paragraph

    def capture(value, *args, **kwargs):
        texts.append(value)
        return original(value, *args, **kwargs)

    monkeypatch.setattr(inspection_report, "paragraph", capture)
    assert download().status_code == 200
    assert not set(reasons).intersection(texts)
    if expected:
        assert expected in texts
    assert record["decision"] == "FAIL" and "display_reason" not in record


def test_filtered_pages(report, monkeypatch):
    record, download = report
    history = {str(i): dict(record, inspection_id=str(i)) for i in range(15)}
    monkeypatch.setattr(main.persistence, "cloud_inspections", lambda: history)
    ids = [str(i) for i in range(13, 1, -1)]
    render = main.inspection_pdf

    def check_selection(records, image_path):
        assert [item["inspection_id"] for item in records] == ids
        return render(records, image_path)

    monkeypatch.setattr(main, "inspection_pdf", check_selection)
    response = download(ids + [ids[0]])
    assert response.status_code == 200
    assert len(re.findall(rb"/Type /Page\b", response.content)) >= 2


def test_empty_or_stale_selection(report):
    _, download = report
    assert download([]).status_code == 422
    assert download(["INS-123", "missing"]).status_code == 409
