"""
The real camera calibration in config/machine.yaml (the other backend
tests run on a pinned copy, see conftest.py).
"""

from pathlib import Path

import yaml

from inspection.scan_plan import CameraConfig, plan_scan

CONFIG = Path(__file__).resolve().parents[2] / "config" / "machine.yaml"


def real_camera() -> CameraConfig:
    with open(CONFIG, encoding="utf-8") as handle:
        config = yaml.safe_load(handle)
    camera = config["camera"]
    processing = config["processing"]
    return CameraConfig(
        resolution_px=tuple(camera["resolution_px"]),
        mm_per_px=camera["mm_per_px"],
        min_overlap=camera["min_overlap"],
        x_travel_mm=camera["x_travel_mm"],
        canonical_px_per_mm=processing["px_per_mm"],
        min_px_per_mm=processing["min_px_per_mm"],
        max_position_error_mm=processing["max_position_error_mm"],
    )


def test_real_camera_scans_an_arduino_uno():
    camera = real_camera()
    # 68.6 x 53.3 mm must fit the field of view's height.
    plan = plan_scan(68.6, 53.3, camera)
    assert plan.total_regions >= 2
    assert camera.fov_height_mm >= 53.3


def test_real_camera_resolves_enough_detail():
    camera = real_camera()
    # Golden references and frames below min_px_per_mm are refused, so the
    # camera itself must resolve at least that.
    assert camera.native_px_per_mm >= camera.min_px_per_mm
