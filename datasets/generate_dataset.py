"""
Generates the two-PCB test dataset in this folder (rendered images, not
photographs of real hardware), and verifies it.

    python datasets/generate_dataset.py            # generate + verify
    python datasets/generate_dataset.py --verify   # verify only

Each PCB type is one procedurally laid-out bare board (solder mask,
copper traces under the mask, exposed pads, plated holes, vias,
fiducials, mounting holes, silkscreen; no components). From it:

- golden/      the board rendered top-down, flat-lit, on a plain
               background, nothing else applied;
- defect_free/ the same board under normal acquisition variation
               (rotation, translation, scale, slight perspective,
               lighting gain/offset/gradient, sensor noise);
- defective/   the same board with local defects drawn into the design
               first (at recorded board coordinates in mm), then the
               same kind of acquisition variation.

Everything is deterministic: the design, each defect and each image's
acquisition parameters come from fixed seeds and are stored in
dataset_params.json, so --verify can rebuild every image and check it
pixel for pixel, and check that each defect changed the board only
where it was recorded.

Standalone: uses OpenCV and NumPy only, nothing from Inspectra.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import random
import sys
import zlib
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parent
PPM = 30.0                 # px per mm of every rendered board
MARGIN_MM = 6.0            # background around the board in every image
BACKGROUND = (34, 34, 38)  # BGR, plain charcoal fixture
DRILL = (24, 24, 26)       # through a hole: the dark fixture below

# BGR colours of a bare board.
MASK = (38, 98, 30)               # green solder mask
COPPER_UNDER_MASK = (52, 130, 44)  # traces and planes seen through the mask
SILK = (232, 234, 236)
SUBSTRATE = (110, 150, 172)       # bare FR-4 where copper is missing
BURN = (22, 28, 40)
SCRATCH = (150, 162, 160)

TYPES = {
    "PCB_Type_1": {
        "seed": 11, "width_mm": 60.0, "height_mm": 40.0,
        "pad": (78, 168, 208),        # ENIG gold
        "title": "CTRL-60 rev B",
        "footprints": ["soic8", "two_pad", "two_pad", "sot23", "header4"],
        "cell_mm": (12.0, 9.0),
        "description": "60 x 40 mm controller board: SOIC-8 and SOT-23 footprints, 0805 "
                       "two-pad footprints, 4-pin through-hole headers, ENIG (gold) pads",
    },
    "PCB_Type_2": {
        "seed": 23, "width_mm": 56.0, "height_mm": 38.0,
        "pad": (182, 186, 188),       # HASL (silver)
        "title": "PWR-56 rev A",
        "footprints": ["qfp16", "two_pad", "two_pad", "header2x3", "sot23"],
        "cell_mm": (9.5, 6.5),
        "description": "56 x 38 mm power board: QFP-16, SOT-23 and 0805 footprints, "
                       "2x3 through-hole headers, HASL (silver) pads",
    },
}


def mm(value: float) -> int:
    return int(round(value * PPM))


# ------------------------------------------------------------ layout

def footprint(kind: str, cx: float, cy: float, rng: random.Random, ref: str) -> dict:
    """Pads (mm, centre-based) and a silkscreen outline of one footprint."""
    pads = []
    if kind == "two_pad":
        vertical = rng.random() < 0.4
        for s in (-1, 1):
            x, y = (cx, cy + s * 1.0) if vertical else (cx + s * 1.0, cy)
            pads.append({"shape": "rect", "x": x, "y": y,
                         "w": 1.3 if vertical else 1.1, "h": 1.1 if vertical else 1.3})
        outline = (cx - 2.0, cy - 1.6, cx + 2.0, cy + 1.6) if not vertical else (cx - 1.6, cy - 2.0, cx + 1.6, cy + 2.0)
    elif kind == "sot23":
        pads += [{"shape": "rect", "x": cx - 0.95, "y": cy + 1.1, "w": 0.7, "h": 1.0},
                 {"shape": "rect", "x": cx + 0.95, "y": cy + 1.1, "w": 0.7, "h": 1.0},
                 {"shape": "rect", "x": cx, "y": cy - 1.1, "w": 0.7, "h": 1.0}]
        outline = (cx - 1.8, cy - 2.0, cx + 1.8, cy + 2.0)
    elif kind == "soic8":
        for i in range(4):
            for s in (-1, 1):
                pads.append({"shape": "rect", "x": cx + s * 2.7, "y": cy - 1.905 + i * 1.27,
                             "w": 1.6, "h": 0.6})
        outline = (cx - 3.8, cy - 2.8, cx + 3.8, cy + 2.8)
    elif kind == "qfp16":
        for i in range(4):
            off = -1.5 + i * 1.0
            pads += [{"shape": "rect", "x": cx + off, "y": cy - 2.6, "w": 0.5, "h": 1.2},
                     {"shape": "rect", "x": cx + off, "y": cy + 2.6, "w": 0.5, "h": 1.2},
                     {"shape": "rect", "x": cx - 2.6, "y": cy + off, "w": 1.2, "h": 0.5},
                     {"shape": "rect", "x": cx + 2.6, "y": cy + off, "w": 1.2, "h": 0.5}]
        outline = (cx - 3.6, cy - 3.6, cx + 3.6, cy + 3.6)
    elif kind == "header4":
        for i in range(4):
            pads.append({"shape": "round", "x": cx - 3.81 + i * 2.54, "y": cy, "d": 1.8, "drill": 1.0})
        outline = (cx - 5.1, cy - 1.4, cx + 5.1, cy + 1.4)
    elif kind == "header2x3":
        for i in range(3):
            for s in (-1, 1):
                pads.append({"shape": "round", "x": cx - 2.54 + i * 2.54, "y": cy + s * 1.27,
                             "d": 1.7, "drill": 0.9})
        outline = (cx - 3.9, cy - 2.6, cx + 3.9, cy + 2.6)
    else:
        raise ValueError(kind)
    return {"kind": kind, "ref": ref, "pads": pads, "outline": outline, "x": cx, "y": cy}


def make_layout(spec: dict) -> dict:
    rng = random.Random(spec["seed"])
    width, height = spec["width_mm"], spec["height_mm"]
    footprints = []
    counters = {}
    prefix = {"two_pad": "R", "sot23": "Q", "soic8": "U", "qfp16": "U", "header4": "J", "header2x3": "J"}
    # A grid of cells inside a 6 mm keep-out from the edge (mounting holes).
    cols = int((width - 12) // spec["cell_mm"][0])
    rows = int((height - 12) // spec["cell_mm"][1])
    cell_w, cell_h = (width - 12) / cols, (height - 12) / rows
    for r in range(rows):
        for c in range(cols):
            if rng.random() < 0.12:
                continue
            cx = 6 + (c + 0.5) * cell_w + rng.uniform(-1.0, 1.0)
            cy = 6 + (r + 0.5) * cell_h + rng.uniform(-0.8, 0.8)
            # The cell's footprint, else a smaller one, else none: no two
            # footprints within 0.8 mm of each other, as on a real board.
            kinds = [rng.choice(spec["footprints"])] + ["sot23", "two_pad"]
            for kind in kinds:
                letter = prefix[kind]
                candidate = footprint(kind, cx, cy, random.Random(rng.random()), f"{letter}?")
                x1, y1, x2, y2 = candidate["outline"]
                clear = all(x2 + 0.8 < f["outline"][0] or f["outline"][2] + 0.8 < x1
                            or y2 + 0.8 < f["outline"][1] or f["outline"][3] + 0.8 < y1
                            for f in footprints)
                if clear and x1 > 1.5 and y1 > 1.5 and x2 < width - 1.5 and y2 < height - 2.5:
                    counters[letter] = counters.get(letter, 0) + 1
                    candidate["ref"] = f"{letter}{counters[letter]}"
                    footprints.append(candidate)
                    break

    # Traces: neighbouring footprints joined by L-shaped routes, pad to pad.
    traces = []
    for i, a in enumerate(footprints):
        for b in footprints[i + 1:]:
            if abs(a["x"] - b["x"]) + abs(a["y"] - b["y"]) > 1.6 * max(cell_w, cell_h):
                continue
            if rng.random() < 0.35:
                continue
            pa, pb = rng.choice(a["pads"]), rng.choice(b["pads"])
            corner = (pb["x"], pa["y"]) if rng.random() < 0.5 else (pa["x"], pb["y"])
            traces.append({"points": [(pa["x"], pa["y"]), corner, (pb["x"], pb["y"])],
                           "width": rng.choice([0.3, 0.4, 0.5])})
    # A few traces to the board edge (signals leaving the area), and vias.
    vias = []
    for _ in range(6):
        f = rng.choice(footprints)
        p = rng.choice(f["pads"])
        vx = min(max(p["x"] + rng.uniform(-4, 4), 4), width - 4)
        vy = min(max(p["y"] + rng.uniform(-4, 4), 4), height - 4)
        traces.append({"points": [(p["x"], p["y"]), (vx, p["y"]), (vx, vy)], "width": 0.3})
        vias.append((vx, vy))

    holes = [(3.2, 3.2), (width - 3.2, 3.2), (3.2, height - 3.2), (width - 3.2, height - 3.2)]
    fiducials = [(6.5, height - 2.6), (width - 6.5, 2.6)]
    return {"width_mm": width, "height_mm": height, "footprints": footprints,
            "traces": traces, "vias": vias, "holes": holes, "fiducials": fiducials,
            "title": spec["title"], "pad": spec["pad"]}


# ------------------------------------------------------------ render

def render_board(layout: dict, defects: list[dict]) -> tuple[np.ndarray, np.ndarray]:
    """(board BGR, board alpha 0-1), board only, at PPM, with defects drawn."""
    w, h = mm(layout["width_mm"]), mm(layout["height_mm"])
    board = np.zeros((h, w, 3), np.uint8)
    board[:] = MASK

    # Mask texture: slight, low-frequency, part of the board itself.
    rng = np.random.default_rng(zlib.crc32(layout["title"].encode()))
    texture = cv2.resize(rng.normal(0, 1, (h // 40 + 2, w // 40 + 2)).astype(np.float32), (w, h),
                         interpolation=cv2.INTER_CUBIC)
    board = np.clip(board.astype(np.float32) + texture[..., None] * 2.5, 0, 255).astype(np.uint8)
    # The bare, textured solder mask: what shows where copper is missing.
    bare = board.copy()

    def pt(x, y):
        return (mm(x), mm(y))

    for trace in layout["traces"]:
        pts = trace["points"]
        for a, b in zip(pts, pts[1:]):
            cv2.line(board, pt(*a), pt(*b), COPPER_UNDER_MASK, max(1, mm(trace["width"])), cv2.LINE_AA)

    for vx, vy in layout["vias"]:
        cv2.circle(board, pt(vx, vy), mm(0.45), COPPER_UNDER_MASK, -1, cv2.LINE_AA)
        cv2.circle(board, pt(vx, vy), mm(0.15), DRILL, -1, cv2.LINE_AA)

    pad = tuple(int(v) for v in layout["pad"])
    for f in layout["footprints"]:
        x1, y1, x2, y2 = f["outline"]
        cv2.rectangle(board, pt(x1, y1), pt(x2, y2), SILK, max(1, mm(0.15)), cv2.LINE_AA)
        cv2.putText(board, f["ref"], pt(x1, y1 - 0.4), cv2.FONT_HERSHEY_SIMPLEX, 0.012 * PPM, SILK,
                    max(1, mm(0.08)), cv2.LINE_AA)
        for p in f["pads"]:
            if p["shape"] == "rect":
                cv2.rectangle(board, pt(p["x"] - p["w"] / 2, p["y"] - p["h"] / 2),
                              pt(p["x"] + p["w"] / 2, p["y"] + p["h"] / 2), pad, -1)
            else:
                cv2.circle(board, pt(p["x"], p["y"]), mm(p["d"] / 2), pad, -1, cv2.LINE_AA)
                cv2.circle(board, pt(p["x"], p["y"]), mm(p["drill"] / 2), DRILL, -1, cv2.LINE_AA)

    for fx, fy in layout["fiducials"]:
        cv2.circle(board, pt(fx, fy), mm(1.0), MASK, -1, cv2.LINE_AA)
        cv2.circle(board, pt(fx, fy), mm(0.5), pad, -1, cv2.LINE_AA)
    for hx, hy in layout["holes"]:
        cv2.circle(board, pt(hx, hy), mm(1.6), DRILL, -1, cv2.LINE_AA)

    cv2.putText(board, layout["title"], pt(layout["width_mm"] / 2 - 8, layout["height_mm"] - 1.4),
                cv2.FONT_HERSHEY_SIMPLEX, 0.02 * PPM, SILK, max(1, mm(0.12)), cv2.LINE_AA)

    # Board outline: rounded corners, a slightly darker edge.
    alpha = np.zeros((h, w), np.float32)
    r = mm(1.5)
    cv2.rectangle(alpha, (r, 0), (w - 1 - r, h - 1), 1.0, -1)
    cv2.rectangle(alpha, (0, r), (w - 1, h - 1 - r), 1.0, -1)
    for cx, cy in ((r, r), (w - 1 - r, r), (r, h - 1 - r), (w - 1 - r, h - 1 - r)):
        cv2.circle(alpha, (cx, cy), r, 1.0, -1, cv2.LINE_AA)
    edge = cv2.erode((alpha > 0.5).astype(np.uint8), np.ones((5, 5), np.uint8))
    board[(alpha > 0.5) & (edge == 0)] = (np.array(MASK) * 0.75).astype(np.uint8)

    for defect in defects:
        draw_defect(board, alpha, defect, layout, bare)
    return board, alpha


def draw_defect(board: np.ndarray, alpha: np.ndarray, d: dict, layout: dict,
                bare: np.ndarray) -> None:
    kind = d["type"]
    x1, y1, x2, y2 = (mm(v) for v in d["bbox_mm"])
    # Inclusive of the last pixel row/column, as the pads are drawn.
    area = (slice(y1, y2 + 1), slice(x1, x2 + 1))
    if kind in ("missing_pad", "open_trace"):
        # Copper gone: the board's own textured solder mask shows.
        board[area] = bare[area]
    elif kind == "short_circuit":
        board[area] = tuple(int(v) for v in layout["pad"])
    elif kind == "scratch":
        cv2.line(board, (x1, y1), (x2, y2), SCRATCH, 2, cv2.LINE_AA)
    elif kind == "copper_spur":
        (ax, ay), (bx, by), (cx, cy) = ((mm(x), mm(y)) for x, y in d["triangle_mm"])
        cv2.fillConvexPoly(board, np.int32([[ax, ay], [bx, by], [cx, cy]]), COPPER_UNDER_MASK, cv2.LINE_AA)
    elif kind == "mouse_bite":
        for cx, cy in d["bites_mm"]:
            cv2.circle(alpha, (mm(cx), mm(cy)), mm(0.45), 0.0, -1, cv2.LINE_AA)
    elif kind == "pin_hole":
        cx, cy = mm(d["centre_mm"][0]), mm(d["centre_mm"][1])
        cv2.circle(board, (cx, cy), mm(0.22), SUBSTRATE, -1, cv2.LINE_AA)
    elif kind == "burn":
        cx, cy = mm(d["centre_mm"][0]), mm(d["centre_mm"][1])
        yy, xx = np.mgrid[y1:y2, x1:x2]
        radius = (x2 - x1) / 2
        weight = np.clip(1 - np.hypot(xx - cx, yy - cy) / radius, 0, 1) ** 0.7
        patch = board[y1:y2, x1:x2].astype(np.float32)
        board[y1:y2, x1:x2] = (patch * (1 - weight[..., None]) + np.array(BURN) * weight[..., None]).astype(np.uint8)
    else:
        raise ValueError(kind)


# ------------------------------------------------------------ defects

def plan_defect(kind: str, layout: dict, rng: random.Random) -> dict:
    """A defect of this kind at a real feature of the layout (mm)."""
    fps = layout["footprints"]
    if kind == "missing_pad":
        f = rng.choice([f for f in fps if f["kind"] in ("two_pad", "sot23")])
        p = rng.choice(f["pads"])
        return {"type": kind, "where": f"pad of {f['ref']}",
                "bbox_mm": [p["x"] - p["w"] / 2, p["y"] - p["h"] / 2, p["x"] + p["w"] / 2, p["y"] + p["h"] / 2]}
    if kind in ("open_trace", "copper_spur"):
        segments = [(t, a, b) for t in layout["traces"] for a, b in zip(t["points"], t["points"][1:])
                    if math.dist(a, b) > 5]
        t, a, b = rng.choice(segments)
        mx, my = (a[0] + b[0]) / 2, (a[1] + b[1]) / 2
        horizontal = abs(a[1] - b[1]) < 1e-6
        half = t["width"] / 2 + 0.15
        if kind == "open_trace":
            box = ([mx - 0.3, my - half, mx + 0.3, my + half] if horizontal
                   else [mx - half, my - 0.3, mx + half, my + 0.3])
            return {"type": kind, "where": "trace", "bbox_mm": box}
        s = rng.choice((-1, 1))
        tri = ([(mx - 0.35, my), (mx + 0.35, my), (mx, my + s * (t["width"] / 2 + 0.9))] if horizontal
               else [(mx, my - 0.35), (mx, my + 0.35), (mx + s * (t["width"] / 2 + 0.9), my)])
        xs, ys = [p[0] for p in tri], [p[1] for p in tri]
        return {"type": kind, "where": "trace", "triangle_mm": tri,
                "bbox_mm": [min(xs), min(ys), max(xs), max(ys)]}
    if kind == "short_circuit":
        candidates = [f for f in fps if f["kind"] in ("soic8", "qfp16")] or fps
        f = rng.choice(candidates)
        rects = [p for p in f["pads"] if p["shape"] == "rect"]
        # Two neighbouring pads of one row, bridged across their gap.
        pairs = [(p, q) for p in rects for q in rects
                 if p is not q and abs(p["x"] - q["x"]) < 1e-6 and 0 < q["y"] - p["y"] < 1.4]
        pairs += [(p, q) for p in rects for q in rects
                  if p is not q and abs(p["y"] - q["y"]) < 1e-6 and 0 < q["x"] - p["x"] < 1.4]
        p, q = rng.choice(pairs)
        if abs(p["x"] - q["x"]) < 1e-6:
            box = [p["x"] - 0.2, p["y"] + p["h"] / 2, p["x"] + 0.2, q["y"] - q["h"] / 2]
        else:
            box = [p["x"] + p["w"] / 2, p["y"] - 0.2, q["x"] - q["w"] / 2, p["y"] + 0.2]
        return {"type": kind, "where": f"between pads of {f['ref']}", "bbox_mm": box}
    if kind == "scratch":
        x = rng.uniform(10, layout["width_mm"] - 18)
        y = rng.uniform(8, layout["height_mm"] - 12)
        return {"type": kind, "where": "board surface", "bbox_mm": [x, y, x + 7.0, y + 3.5]}
    if kind == "mouse_bite":
        x = rng.uniform(12, layout["width_mm"] - 12)
        bites = [(x + i * 0.8, 0.0) for i in range(3)]
        return {"type": kind, "where": "top board edge", "bites_mm": bites,
                "bbox_mm": [x - 0.45, 0.0, x + 1.6 + 0.45, 0.45]}
    if kind == "pin_hole":
        f = rng.choice(fps)
        p = rng.choice(f["pads"])
        if p["shape"] == "round":
            cx, cy = p["x"] + (p["drill"] / 2 + p["d"] / 2) / 2, p["y"]
        else:
            cx, cy = p["x"], p["y"]
        return {"type": kind, "where": f"pad of {f['ref']}", "centre_mm": [cx, cy],
                "bbox_mm": [cx - 0.22, cy - 0.22, cx + 0.22, cy + 0.22]}
    if kind == "burn":
        cx = rng.uniform(10, layout["width_mm"] - 10)
        cy = rng.uniform(8, layout["height_mm"] - 8)
        return {"type": kind, "where": "board surface", "centre_mm": [cx, cy],
                "bbox_mm": [cx - 1.6, cy - 1.6, cx + 1.6, cy + 1.6]}
    raise ValueError(kind)


SINGLE = [("missing_component", "missing_pad"), ("damaged_trace", "open_trace"),
          ("short_circuit", "short_circuit"), ("scratch", "scratch"),
          ("copper_spur", "copper_spur"), ("mouse_bite", "mouse_bite"),
          ("pin_hole", "pin_hole"), ("burn", "burn")]
MULTI = [["open_trace", "short_circuit", "burn"], ["missing_pad", "copper_spur", "scratch"]]


def separated(defects: list[dict], gap_mm: float = 4.0) -> bool:
    for i, a in enumerate(defects):
        for b in defects[i + 1:]:
            ax1, ay1, ax2, ay2 = a["bbox_mm"]
            bx1, by1, bx2, by2 = b["bbox_mm"]
            if max(bx1 - ax2, ax1 - bx2, by1 - ay2, ay1 - by2) < gap_mm:
                return False
    return True


# ------------------------------------------------------------ acquisition

def acquisition(rng: random.Random, golden: bool) -> dict:
    if golden:
        return {"rotation_deg": 0.0, "scale": 1.0, "shift_mm": [0.0, 0.0], "perspective": [0.0] * 8,
                "gain": 1.0, "offset": 0.0, "gradient": 0.0, "gradient_angle_deg": 0.0,
                "noise_sigma": 0.0, "blur_sigma": 0.0, "noise_seed": 0}
    return {
        "rotation_deg": round(rng.uniform(-3, 3), 2),
        "scale": round(rng.uniform(0.97, 1.03), 3),
        "shift_mm": [round(rng.uniform(-1.5, 1.5), 2), round(rng.uniform(-1.5, 1.5), 2)],
        # Corner displacements, fraction of the board size: slight keystone.
        "perspective": [round(rng.uniform(-0.004, 0.004), 4) for _ in range(8)],
        "gain": round(rng.uniform(0.88, 1.12), 3),
        "offset": round(rng.uniform(-12, 12), 1),
        "gradient": round(rng.uniform(0.0, 0.06), 3),
        "gradient_angle_deg": round(rng.uniform(0, 360), 1),
        "noise_sigma": 1.5,
        "blur_sigma": round(rng.uniform(0.3, 0.6), 2),
        "noise_seed": rng.randrange(2 ** 31),
    }


def photograph(board: np.ndarray, alpha: np.ndarray, a: dict) -> np.ndarray:
    """The board on the fixture as the camera would see it."""
    h, w = board.shape[:2]
    margin = mm(MARGIN_MM)
    canvas_w, canvas_h = w + 2 * margin, h + 2 * margin
    src = np.float32([[0, 0], [w, 0], [w, h], [0, h]])
    p = a["perspective"]
    corners = src + np.float32([[p[0] * w, p[1] * h], [p[2] * w, p[3] * h],
                                [p[4] * w, p[5] * h], [p[6] * w, p[7] * h]])
    centre = np.float32([w / 2, h / 2])
    theta = math.radians(a["rotation_deg"])
    rot = np.float32([[math.cos(theta), -math.sin(theta)], [math.sin(theta), math.cos(theta)]])
    dst = (corners - centre) @ rot.T * a["scale"] + centre
    dst += np.float32([margin + mm(a["shift_mm"][0]), margin + mm(a["shift_mm"][1])])
    homography = cv2.getPerspectiveTransform(src, dst)

    if a["rotation_deg"] == 0 and a["scale"] == 1 and not any(p):
        placed = np.zeros((canvas_h, canvas_w, 3), np.uint8)
        placed[margin:margin + h, margin:margin + w] = board
        cover = np.zeros((canvas_h, canvas_w), np.float32)
        cover[margin:margin + h, margin:margin + w] = alpha
    else:
        placed = cv2.warpPerspective(board, homography, (canvas_w, canvas_h), flags=cv2.INTER_LINEAR)
        cover = cv2.warpPerspective(alpha, homography, (canvas_w, canvas_h), flags=cv2.INTER_LINEAR)

    image = (np.array(BACKGROUND, np.float32) * (1 - cover[..., None])
             + placed.astype(np.float32) * cover[..., None])

    if a["gain"] != 1 or a["offset"] != 0 or a["gradient"]:
        yy, xx = np.mgrid[0:canvas_h, 0:canvas_w].astype(np.float32)
        angle = math.radians(a["gradient_angle_deg"])
        ramp = ((xx / canvas_w - 0.5) * math.cos(angle) + (yy / canvas_h - 0.5) * math.sin(angle))
        image = image * (a["gain"] * (1 + 2 * a["gradient"] * ramp))[..., None] + a["offset"]
    if a["blur_sigma"]:
        image = cv2.GaussianBlur(image, (0, 0), a["blur_sigma"])
    if a["noise_sigma"]:
        image += np.random.default_rng(a["noise_seed"]).normal(0, a["noise_sigma"], image.shape)
    return np.clip(np.rint(image), 0, 255).astype(np.uint8)


# ------------------------------------------------------------ dataset

def build_plan() -> list[dict]:
    plan = []
    for pcb, spec in TYPES.items():
        layout = make_layout(spec)
        rng = random.Random(spec["seed"] * 1000 + 7)
        plan.append({"pcb": pcb, "file": f"{pcb}/golden/{pcb}_golden.png", "category": "golden",
                     "defects": [], "acquisition": acquisition(rng, golden=True)})
        for i in range(1, 6):
            plan.append({"pcb": pcb, "file": f"{pcb}/defect_free/clean_{i:02d}.png",
                         "category": "defect_free", "defects": [], "acquisition": acquisition(rng, False)})
        for name, kind in SINGLE:
            plan.append({"pcb": pcb, "file": f"{pcb}/defective/{name}_01.png", "category": "defective",
                         "defects": [plan_defect(kind, layout, rng)], "acquisition": acquisition(rng, False)})
        for i, kinds in enumerate(MULTI, start=1):
            for _ in range(200):
                defects = [plan_defect(k, layout, rng) for k in kinds]
                if separated(defects):
                    break
            plan.append({"pcb": pcb, "file": f"{pcb}/defective/multiple_defects_{i:02d}.png",
                         "category": "multiple_defects", "defects": defects,
                         "acquisition": acquisition(rng, False)})
    return plan


def render(item: dict) -> np.ndarray:
    layout = make_layout(TYPES[item["pcb"]])
    board, alpha = render_board(layout, item["defects"])
    return photograph(board, alpha, item["acquisition"])


def fmt_box(box) -> str:
    return "x {:.2f}-{:.2f} mm, y {:.2f}-{:.2f} mm".format(box[0], box[2], box[1], box[3])


def write_manifest(plan: list[dict]) -> None:
    with open(ROOT / "dataset_manifest.csv", "w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(["image_name", "pcb_type", "category", "defect_type", "defect_location", "notes"])
        for item in plan:
            a = item["acquisition"]
            if item["category"] == "golden":
                notes = "reference: flat-lit, straight, top-down; no acquisition variation"
            else:
                notes = (f"rotation {a['rotation_deg']} deg; scale {a['scale']}; shift {a['shift_mm']} mm; "
                         f"perspective <= 0.4 %; gain {a['gain']}; offset {a['offset']}; "
                         f"lighting gradient {a['gradient']:.0%}; blur sigma {a['blur_sigma']} px; noise sigma 1.5")
            types = "+".join(d["type"] for d in item["defects"]) or "none"
            where = " | ".join(f"{d['type']}: {fmt_box(d['bbox_mm'])} ({d['where']})"
                               for d in item["defects"]) or ""
            writer.writerow([item["file"], item["pcb"], item["category"], types, where, notes])


def generate() -> list[dict]:
    plan = build_plan()
    for item in plan:
        path = ROOT / item["file"]
        path.parent.mkdir(parents=True, exist_ok=True)
        if not cv2.imwrite(str(path), render(item)):
            raise IOError(f"Cannot write {path}")
    (ROOT / "dataset_params.json").write_text(json.dumps(plan, indent=1), encoding="utf-8")
    write_manifest(plan)
    return plan


# ------------------------------------------------------------ verify

def verify() -> int:
    plan = json.loads((ROOT / "dataset_params.json").read_text(encoding="utf-8"))
    problems, lines, hashes = [], [], {}

    expected = {f"{pcb}/{sub}" for pcb in TYPES for sub in ("golden", "defect_free", "defective")}
    for folder in sorted(expected):
        if not (ROOT / folder).is_dir():
            problems.append(f"missing folder {folder}")

    on_disk = {p.relative_to(ROOT).as_posix() for p in ROOT.glob("PCB_Type_*/*/*.png")}
    listed = {item["file"] for item in plan}
    if on_disk != listed:
        problems.append(f"files not in the plan: {sorted(on_disk - listed)}; "
                        f"missing: {sorted(listed - on_disk)}")

    clean_boards = {pcb: render_board(make_layout(spec), []) for pcb, spec in TYPES.items()}

    for item in plan:
        path = ROOT / item["file"]
        image = cv2.imread(str(path), cv2.IMREAD_UNCHANGED)
        if image is None:
            problems.append(f"{item['file']}: cannot be opened")
            continue
        digest = hashlib.sha256(image.tobytes()).hexdigest()
        if digest in hashes:
            problems.append(f"{item['file']} duplicates {hashes[digest]}")
        hashes[digest] = item["file"]

        # 1. The file is exactly what its recorded design and acquisition give.
        if not np.array_equal(image, render(item)):
            problems.append(f"{item['file']}: differs from its recorded design/acquisition")

        # 2. The design under it: the golden board, plus only the recorded defects.
        layout = make_layout(TYPES[item["pcb"]])
        board, alpha = render_board(layout, item["defects"])
        clean, clean_alpha = clean_boards[item["pcb"]]
        changed = (np.abs(board.astype(int) - clean.astype(int)).max(axis=2) > 0) | \
                  (np.abs(alpha - clean_alpha) > 1e-6)
        if item["category"] in ("golden", "defect_free"):
            if changed.any():
                problems.append(f"{item['file']}: the board differs from the golden design")
        else:
            inside = np.zeros_like(changed)
            for d in item["defects"]:
                x1, y1, x2, y2 = d["bbox_mm"]
                pad = 0.3
                inside[max(0, mm(y1 - pad)):mm(y2 + pad) + 1, max(0, mm(x1 - pad)):mm(x2 + pad) + 1] = True
                region = changed[max(0, mm(y1)):mm(y2) + 1, max(0, mm(x1)):mm(x2) + 1]
                if not region.any():
                    problems.append(f"{item['file']}: {d['type']} changes nothing at {fmt_box(d['bbox_mm'])}")
            if (changed & ~inside).any():
                problems.append(f"{item['file']}: changes outside the recorded defect locations")
        if item["category"] == "golden":
            margin = mm(MARGIN_MM)
            h, w = clean.shape[:2]
            region = image[margin:margin + h, margin:margin + w]
            solid = alpha > 0.999
            if not np.array_equal(region[solid], clean[solid]):
                problems.append(f"{item['file']}: golden is not the clean design pixel for pixel")

        lines.append(f"{item['file']}: {image.shape[1]} x {image.shape[0]} px, "
                     f"{item['category']}, defects: {', '.join(d['type'] for d in item['defects']) or 'none'}")

    counts = {}
    for item in plan:
        counts.setdefault(item["pcb"], {}).setdefault(item["category"], 0)
        counts[item["pcb"]][item["category"]] += 1

    report = ["Dataset verification", "====================", ""]
    report += [f"{pcb}: " + ", ".join(f"{k} {v}" for k, v in c.items()) + f" (total {sum(c.values())})"
               for pcb, c in counts.items()]
    report += [f"Total images: {len(plan)}", f"Distinct images (pixel hash): {len(hashes)}", ""]
    report += lines + [""]
    report += (["Problems:"] + problems) if problems else ["All checks passed."]
    (ROOT / "verification_report.txt").write_text("\n".join(report) + "\n", encoding="utf-8")
    print("\n".join(report))
    return 1 if problems else 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--verify", action="store_true", help="only verify the existing dataset")
    args = parser.parse_args(argv)
    if not args.verify:
        generate()
    return verify()


if __name__ == "__main__":
    sys.exit(main())
