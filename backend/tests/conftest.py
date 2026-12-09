"""
Shared test setup for the backend.

- The project root is importable, so main.py's `from backend.aws ...`
  works when pytest runs from backend/ as well as from the root.
- Tests never touch AWS: every S3 upload main.py makes is replaced by a
  local no-op that only records the key. Uploading test images into the
  team's real bucket would cost money and pollute it. DynamoDB is a set
  of in-memory tables (fake_aws.FakeTable), so boards, inspections,
  identifications and machine-node events are really saved and read
  back, just not in AWS.
"""

import os
import sys
import tempfile
from pathlib import Path

import pytest
import yaml

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

# The tests check behaviour with known numbers (region counts, frame
# sizes, a board too tall for the camera), so they run on a copy of
# config/machine.yaml with the camera pinned to the calibration they were
# written for. The real calibration changes when the camera is measured
# again; test_camera_config.py checks the real file on its own.
TEST_MM_PER_PX = 0.0215

if "INSPECTRA_CONFIG" not in os.environ:
    with open(PROJECT_ROOT / "config" / "machine.yaml", encoding="utf-8") as handle:
        _config = yaml.safe_load(handle)
    _config["camera"]["mm_per_px"] = TEST_MM_PER_PX
    _path = Path(tempfile.mkdtemp(prefix="inspectra-config-")) / "machine.yaml"
    _path.write_text(yaml.safe_dump(_config), encoding="utf-8")
    os.environ["INSPECTRA_CONFIG"] = str(_path)

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))


@pytest.fixture(autouse=True)
def no_aws(monkeypatch):
    """Records the S3 keys main.py would upload, without uploading."""

    uploaded = []

    def fake_upload(local_path, s3_key):
        uploaded.append(s3_key)
        return f"s3://test-bucket/{s3_key}"

    import main

    monkeypatch.setattr(main, "upload_file", fake_upload)
    # Anything that imports the wrapper directly is stubbed as well.
    import backend.aws.s3_client as s3_client

    monkeypatch.setattr(s3_client, "upload_file", fake_upload)
    monkeypatch.setattr(s3_client, "client", lambda: (_ for _ in ()).throw(
        RuntimeError("Tests must not call AWS")
    ))
    yield uploaded


@pytest.fixture(autouse=True)
def dynamodb_tables(monkeypatch):
    """In-memory DynamoDB tables by name; the real resource is never made."""

    from fake_aws import make_table

    import backend.aws.dynamodb_client as dynamodb_client
    from backend.services import machine_event_recorder, persistence

    tables = {}

    def fake_table(name):
        if name not in tables:
            tables[name] = make_table(name)
        return tables[name]

    monkeypatch.setattr(dynamodb_client, "table", fake_table)
    monkeypatch.setattr(dynamodb_client, "resource", lambda: (_ for _ in ()).throw(
        RuntimeError("Tests must not call AWS")
    ))
    machine_event_recorder.clear_pending()
    persistence.clear_dirty()
    persistence.reset_availability()
    yield tables
    machine_event_recorder.clear_pending()
    persistence.clear_dirty()
    persistence.reset_availability()
