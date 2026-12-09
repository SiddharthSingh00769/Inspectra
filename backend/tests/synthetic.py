"""
Synthetic PCB images for tests: a seeded board drawn at 40 px/mm with
traces and pads, from which golden-reference crops and camera frames
are cut exactly as the real machine would produce them.
"""

import cv2
import numpy as np

PX_PER_MM = 40

# Background drawn around the board so frames can overshoot its edges.
MARGIN_MM = 4

BACKGROUND = (40, 40, 40)
SOLDER_MASK = (40, 110, 40)
COPPER = (70, 170, 210)


def make_board(width_mm, height_mm, seed=7):
    """The board (plus MARGIN_MM of background) as a BGR image."""

    rng = np.random.default_rng(seed)
    margin = MARGIN_MM * PX_PER_MM

    width = round(width_mm * PX_PER_MM)
    height = round(height_mm * PX_PER_MM)

    world = np.full((height + 2 * margin, width + 2 * margin, 3), BACKGROUND, np.uint8)
    board = np.full((height, width, 3), SOLDER_MASK, np.uint8)

    for _ in range(int(width_mm * height_mm / 6)):
        x1, y1 = int(rng.integers(0, width)), int(rng.integers(0, height))
        if rng.random() < 0.5:
            x2 = int(np.clip(x1 + rng.integers(-400, 400), 0, width - 1))
            y2 = y1
        else:
            x2 = x1
            y2 = int(np.clip(y1 + rng.integers(-400, 400), 0, height - 1))
        cv2.line(board, (x1, y1), (x2, y2), COPPER, int(rng.integers(6, 18)))

    for _ in range(int(width_mm * height_mm / 10)):
        center = (int(rng.integers(0, width)), int(rng.integers(0, height)))
        radius = int(rng.integers(12, 30))
        cv2.circle(board, center, radius, COPPER, -1)
        cv2.circle(board, center, radius // 3, BACKGROUND, -1)

    world[margin:margin + height, margin:margin + width] = board

    return world


def add_defect(world, x_mm, y_mm, size_mm=1.0):
    """Paints a bright blob (spurious copper) centred at board (x, y) mm."""

    margin = MARGIN_MM * PX_PER_MM
    center = (margin + round(x_mm * PX_PER_MM), margin + round(y_mm * PX_PER_MM))
    radius = round(size_mm * PX_PER_MM / 2)
    cv2.circle(world, center, radius, (235, 235, 235), -1)
    return world


def crop_mm(world, x_mm, y_mm, width_mm, height_mm, out_size=None):
    """Board area [x, x + w] x [y, y + h] mm, optionally resized to out_size (w, h) px."""

    margin = MARGIN_MM * PX_PER_MM
    x1 = margin + round(x_mm * PX_PER_MM)
    y1 = margin + round(y_mm * PX_PER_MM)
    crop = world[y1:y1 + round(height_mm * PX_PER_MM), x1:x1 + round(width_mm * PX_PER_MM)]

    if out_size is not None:
        crop = cv2.resize(crop, out_size, interpolation=cv2.INTER_CUBIC)

    return crop.copy()


def camera_frame(world, x_mm, board_height_mm, fov_width_mm=17.2, fov_height_mm=27.52,
                 size_px=(800, 1280), region_width_mm=None):
    """
    A camera frame taken with the camera at x_mm: the full field of view,
    vertically centred on the board, at the camera's native resolution.
    region_width_mm narrows it (single-frame boards, cropped to the board).
    """

    width_mm = region_width_mm or fov_width_mm
    px_per_mm = size_px[0] / fov_width_mm
    y_mm = -(fov_height_mm - board_height_mm) / 2
    size = (round(width_mm * px_per_mm), size_px[1])
    return crop_mm(world, x_mm, y_mm, width_mm, fov_height_mm, size)


def encode(image, extension=".png"):
    ok, data = cv2.imencode(extension, image)
    assert ok
    return data.tobytes()


def fake_ai_result(regions, decision):
    defects = []
    if decision == "FAIL":
        defects.append({
            "class": "open",
            "bbox": [120, 240, 180, 300],
            "confidence": 0.92,
            "source": "AI",
            "region_no": regions[0]["region_no"],
        })
    return {"defects": defects, "model_version": "test-detector"}


def stub_ai(monkeypatch, backend, decision):
    monkeypatch.setattr(
        backend, "ai_inspect", lambda regions: fake_ai_result(regions, decision),
    )
