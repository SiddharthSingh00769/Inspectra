"""
Procedural PCB designs for identification tests and multi-design runs.

Each seed gives a different, reproducible board layout (components,
traces, vias, silkscreen, mounting holes, optional fiducials) of any
size, in the same solder-mask and copper colours as the golden board,
so sim.board_builder.BoardBuilder can draw defects on them too.

    from sim.design_generator import generate_design, similar_design
    image = generate_design(seed=3, width_mm=40, height_mm=20)
    twin = similar_design(image, seed=1)    # one component moved

The images are the board only, at px_per_mm (default 32, like
data/golden_board.png); the rounded corners are painted in the belt
colour, so the board's outline is that of a real board on the belt.
"""

from __future__ import annotations

import random
from pathlib import Path

import cv2
import numpy as np

# BGR
MASK = (35, 120, 15)
TRACE = (60, 170, 40)
GOLD = (60, 170, 210)
SILVER = (190, 190, 195)
BODY = (28, 28, 30)
CERAMIC = (90, 140, 170)
SILK = (235, 235, 235)
HOLE = (15, 25, 10)
BELT = (40, 40, 40)

DEFAULT_PX_PER_MM = 32.0


def _mm(value: float, ppm: float) -> int:
    return int(round(value * ppm))


def generate_design(
    seed: int,
    width_mm: float,
    height_mm: float,
    px_per_mm: float = DEFAULT_PX_PER_MM,
    fiducials: bool = True,
    corner_radius_mm: float = 1.0,
) -> np.ndarray:
    """A board design (BGR image, board only)."""

    rng = random.Random(seed)
    ppm = px_per_mm
    width, height = _mm(width_mm, ppm), _mm(height_mm, ppm)
    image = np.full((height, width, 3), MASK, np.uint8)

    # Slight per-board variation of the mask shade, like real batches.
    shade = rng.uniform(0.92, 1.08)
    image[:] = np.clip(np.array(MASK) * shade, 0, 255).astype(np.uint8)

    pads: list[tuple[int, int]] = []
    occupied: list[tuple[int, int, int, int]] = []
    edge = _mm(1.5, ppm)

    def free(x1, y1, x2, y2):
        gap = _mm(0.6, ppm)
        return all(
            x2 + gap < a or b + gap < x1 or y2 + gap < c or d + gap < y1
            for a, c, b, d in occupied
        )

    # Mounting holes in the corners of boards big enough for them.
    if width_mm >= 20 and height_mm >= 15:
        r = _mm(1.2, ppm)
        for cx, cy in ((edge + r, edge + r), (width - edge - r, edge + r),
                       (edge + r, height - edge - r), (width - edge - r, height - edge - r)):
            cv2.circle(image, (cx, cy), r, GOLD, -1)
            cv2.circle(image, (cx, cy), r // 2, HOLE, -1)
            occupied.append((cx - r, cy - r, cx + r, cy + r))

    # Fiducials: two or three plain copper dots near the edges.
    if fiducials:
        r = _mm(0.5, ppm)
        spots = [(_mm(4.5, ppm), height - _mm(3, ppm)), (width - _mm(4.5, ppm), _mm(3, ppm))]
        if rng.random() < 0.5:
            spots.append((width // 2, height - _mm(2.5, ppm)))
        for cx, cy in spots:
            if 0 < cx < width and 0 < cy < height:
                cv2.circle(image, (cx, cy), r, GOLD, -1)
                cv2.circle(image, (cx, cy), r + _mm(0.4, ppm), SILK, 1)
                occupied.append((cx - r, cy - r, cx + r, cy + r))

    # Components: ICs (with pins), two-terminal passives, connectors.
    area = width_mm * height_mm
    for index in range(int(area / 25) + 3):
        kind = rng.choices(["ic", "passive", "connector"], [3, 6, 1])[0]
        if kind == "ic":
            w, h = rng.uniform(3, 9), rng.uniform(3, 7)
        elif kind == "connector":
            w, h = rng.uniform(5, 10), rng.uniform(2, 3)
        else:
            w, h = rng.choice([(2.0, 1.2), (3.2, 1.6), (1.6, 0.8)])
            if rng.random() < 0.5:
                w, h = h, w
        pw, ph = _mm(w, ppm), _mm(h, ppm)
        for _ in range(30):
            x1 = rng.randint(edge, max(edge, width - edge - pw))
            y1 = rng.randint(edge, max(edge, height - edge - ph))
            if free(x1, y1, x1 + pw, y1 + ph):
                break
        else:
            continue
        x2, y2 = x1 + pw, y1 + ph
        occupied.append((x1, y1, x2, y2))

        if kind == "passive":
            body = CERAMIC if rng.random() < 0.5 else BODY
            cv2.rectangle(image, (x1, y1), (x2, y2), body, -1)
            if pw >= ph:
                end = max(2, pw // 4)
                cv2.rectangle(image, (x1, y1), (x1 + end, y2), SILVER, -1)
                cv2.rectangle(image, (x2 - end, y1), (x2, y2), SILVER, -1)
                pads += [(x1, (y1 + y2) // 2), (x2, (y1 + y2) // 2)]
            else:
                end = max(2, ph // 4)
                cv2.rectangle(image, (x1, y1), (x2, y1 + end), SILVER, -1)
                cv2.rectangle(image, (x1, y2 - end), (x2, y2), SILVER, -1)
                pads += [((x1 + x2) // 2, y1), ((x1 + x2) // 2, y2)]
        else:
            cv2.rectangle(image, (x1, y1), (x2, y2), BODY, -1)
            pin = _mm(0.6 if kind == "ic" else 1.0, ppm)
            pin_len = _mm(0.6, ppm)
            colour = SILVER if kind == "ic" else GOLD
            pitch = max(pin * 2, _mm(1.0 if kind == "ic" else 2.0, ppm))
            for px in range(x1 + pin, x2 - pin, pitch):
                cv2.rectangle(image, (px, y1 - pin_len), (px + pin // 2, y1), colour, -1)
                cv2.rectangle(image, (px, y2), (px + pin // 2, y2 + pin_len), colour, -1)
                pads += [(px, y1 - pin_len), (px, y2 + pin_len)]
            if kind == "ic":
                cv2.circle(image, (x1 + pin, y1 + pin), max(1, pin // 3), (70, 70, 70), -1)

        # Silkscreen outline and reference designator.
        cv2.rectangle(image, (x1 - 3, y1 - 3), (x2 + 3, y2 + 3), SILK, 1)
        label = {"ic": "U", "passive": rng.choice("RC"), "connector": "J"}[kind]
        cv2.putText(
            image, f"{label}{index + 1}", (x1, max(_mm(1, ppm), y1 - _mm(0.5, ppm))),
            cv2.FONT_HERSHEY_SIMPLEX, 0.012 * ppm, SILK, max(1, int(ppm / 16)), cv2.LINE_AA,
        )

    # Traces between pads: Manhattan / 45-degree routes in light copper.
    rng.shuffle(pads)
    thickness = max(2, _mm(0.3, ppm))
    for a, b in zip(pads[::2], pads[1::2]):
        if abs(a[0] - b[0]) + abs(a[1] - b[1]) > _mm(25, ppm):
            continue
        mid = (b[0], a[1]) if rng.random() < 0.5 else (a[0], b[1])
        cv2.polylines(image, [np.array([a, mid, b], np.int32)], False, TRACE, thickness, cv2.LINE_AA)

    # Vias.
    for _ in range(int(area / 30) + 2):
        cx, cy = rng.randint(edge, width - edge), rng.randint(edge, height - edge)
        cv2.circle(image, (cx, cy), _mm(0.35, ppm), GOLD, -1)
        cv2.circle(image, (cx, cy), _mm(0.15, ppm), HOLE, -1)

    # Rounded corners: outside them is belt.
    radius = _mm(corner_radius_mm, ppm)
    if radius > 0:
        corner = np.zeros((radius, radius), np.uint8)
        cv2.circle(corner, (radius, radius), radius, 255, -1)
        outside = corner == 0
        image[:radius, :radius][outside] = BELT
        image[:radius, -radius:][outside[:, ::-1]] = BELT
        image[-radius:, :radius][outside[::-1, :]] = BELT
        image[-radius:, -radius:][outside[::-1, ::-1]] = BELT

    return image


def similar_design(design: np.ndarray, seed: int, px_per_mm: float = DEFAULT_PX_PER_MM) -> np.ndarray:
    """
    A look-alike revision of `design`: the same board with one small
    patch (a few mm) redrawn, e.g. a component moved. Identification
    should call these two UNCERTAIN, never guess.
    """

    rng = random.Random(seed)
    image = design.copy()
    height, width = image.shape[:2]
    size = _mm(4, px_per_mm)
    x = rng.randint(_mm(3, px_per_mm), width - size - _mm(3, px_per_mm))
    y = rng.randint(_mm(3, px_per_mm), height - size - _mm(3, px_per_mm))
    cv2.rectangle(image, (x, y), (x + size, y + size), MASK, -1)
    cv2.rectangle(image, (x + size // 4, y + size // 3), (x + 3 * size // 4, y + 2 * size // 3), BODY, -1)
    return image


def save_design(image: np.ndarray, path: Path) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if not cv2.imwrite(str(path), image):
        raise IOError(f"Cannot save {path}")
    return path
