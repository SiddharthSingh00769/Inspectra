"""
Test boards for the simulator.

BoardBuilder (default): copies of data/golden_board.png with small
defects of the six contract classes (open, short, mousebite, spur,
spurious_copper, pin_hole) drawn in the board's own copper and
solder-mask colours. Good for smoke tests and CV checks; the shapes
are drawn, not photographed, so use DeepPCB for model accuracy.

DeepPCBSource: real template/test pairs from the DeepPCB dataset
(https://github.com/tangsanli5201/DeepPCB), test split. Each pair is its
own board design: the template is the golden board and the test image
the board under inspection (or the template again for a clean board).
"""

import json
import math
import random
import re
from pathlib import Path

import cv2
import numpy as np

from sim.config import ROOT_DIR, OUTPUT_DIR


DEFECT_CLASSES = (
    "open",
    "short",
    "mousebite",
    "spur",
    "spurious_copper",
    "pin_hole",
)

DEFAULT_BOARD_ID = "SIM-PCB-001"


def write_manifest(output_dir, dataset, boards, total_boards, defective_count):

    manifest = {
        "dataset": dataset,
        "total_boards": total_boards,
        "defective_boards": defective_count,
        "normal_boards": total_boards - defective_count,
        "defect_rate": defective_count / total_boards,
        "boards": boards
    }

    with (output_dir / "ground_truth.json").open(
        "w",
        encoding="utf-8"
    ) as file:

        json.dump(manifest, file, indent=4)

    return manifest


def defect_flags(rng, total_boards, defect_rate):

    if total_boards < 1:
        raise ValueError("Board count must be positive")

    if not 0 <= defect_rate <= 1:
        raise ValueError("Defect rate must be between 0 and 1")

    defective_count = round(total_boards * defect_rate)

    flags = (
        [True] * defective_count
        + [False] * (total_boards - defective_count)
    )

    rng.shuffle(flags)

    return flags, defective_count


# A synthetic defect must change the board by at least this much
# (0-255, largest channel) over at least this area to count.
VISIBLE_CHANGE = 40
MIN_VISIBLE_MM2 = 0.02


class BoardBuilder:

    dataset = "synthetic_contract_classes"

    def __init__(
        self,
        golden_path=None,
        width_mm=53.0,
        height_mm=27.0,
        board_id=DEFAULT_BOARD_ID,
        seed=None,
        output_dir=None
    ):

        self.golden_path = Path(
            golden_path
            or ROOT_DIR / "data" / "golden_board.png"
        )

        self.width_mm = width_mm
        self.height_mm = height_mm

        # The design every sample is a copy of; sample_id tells the
        # individual boards apart.
        self.board_id = board_id

        self.rng = random.Random(seed)

        self.golden_image = cv2.imread(
            str(self.golden_path)
        )

        if self.golden_image is None:
            raise FileNotFoundError(
                f"Cannot load {self.golden_path}"
            )

        self.height_px, self.width_px = (
            self.golden_image.shape[:2]
        )

        self.px_per_mm_x = self.width_px / self.width_mm
        self.px_per_mm_y = self.height_px / self.height_mm
        self.px_per_mm = min(self.px_per_mm_x, self.px_per_mm_y)

        self.output_dir = Path(output_dir or OUTPUT_DIR / "boards")

        self._learn_colours()

    # ======================================
    # BOARD COLOURS
    # ======================================

    def _learn_colours(self):
        """
        Solder mask = median green, copper trace = bright green. Defects
        are drawn in these colours so they look like board features,
        not paint.
        """

        hsv = cv2.cvtColor(self.golden_image, cv2.COLOR_BGR2HSV)

        green = (
            (hsv[..., 0] > 35)
            & (hsv[..., 0] < 95)
            & (hsv[..., 1] > 80)
        )

        if green.mean() < 0.2:
            raise ValueError(
                "Golden board has too little green solder mask for "
                "synthetic defects"
            )

        value = hsv[..., 2]
        values = value[green]

        low, high = np.percentile(values, [50, 92])

        self.mask_colour = tuple(
            int(c) for c in np.median(
                self.golden_image[green & (np.abs(value - low) <= 3)],
                axis=0
            )
        )

        self.trace_colour = tuple(
            int(c) for c in np.median(
                self.golden_image[green & (np.abs(value - high) <= 3)],
                axis=0
            )
        )

        self.hole_colour = (15, 25, 10)

        # Away from the board edge, holes and component bodies.
        margin = round(1.0 * self.px_per_mm)
        interior = np.zeros(green.shape, bool)
        interior[margin:-margin, margin:-margin] = True

        trace = green & (value >= high - 15) & interior
        mask = green & (value <= low + 8) & interior

        # Pixels well inside a trace / well inside bare solder mask.
        kernel = np.ones((3, 3), np.uint8)
        self.trace_points = np.argwhere(
            cv2.erode(trace.astype(np.uint8), kernel) > 0
        )
        self.mask_points = np.argwhere(
            cv2.erode(mask.astype(np.uint8), kernel, iterations=4) > 0
        )

    def _point(self, points):

        y, x = points[self.rng.randrange(len(points))]
        return int(x), int(y)

    def _mm(self, value_mm):

        return max(1, round(value_mm * self.px_per_mm))

    # ======================================
    # DEFECTS
    # ======================================

    def bbox_to_mm(self, bbox):

        x1, y1, x2, y2 = bbox

        return [
            round(x1 / self.px_per_mm_x, 4),
            round(y1 / self.px_per_mm_y, 4),
            round(x2 / self.px_per_mm_x, 4),
            round(y2 / self.px_per_mm_y, 4)
        ]

    def _segment(self, start, length_mm, angle=None):

        if angle is None:
            angle = self.rng.uniform(0, 2 * math.pi)

        length = self._mm(length_mm)

        return (
            start,
            (
                int(start[0] + length * math.cos(angle)),
                int(start[1] + length * math.sin(angle))
            )
        )

    def add_defect(self, image, defect_class=None, attempts=20):
        """
        Draws one defect and returns its ground truth. A placement that
        barely changes the board (copper drawn onto copper, say) is not a
        defect any camera could see, so it is undone and tried again.
        """

        defect_class = defect_class or self.rng.choice(DEFECT_CLASSES)

        for _ in range(attempts):
            original = image.copy()
            defect = self._draw_defect(image, defect_class)

            if defect is not None:
                return defect

            image[:] = original

        raise RuntimeError(
            f"Could not place a visible {defect_class} defect in {attempts} tries"
        )

    def _draw_defect(self, image, defect_class):

        rng = self.rng
        mask = np.zeros(image.shape[:2], np.uint8)

        if defect_class == "open":
            # A cut through a trace: solder mask where copper was.
            centre = self._point(self.trace_points)
            a, b = self._segment(centre, rng.uniform(0.4, 0.7))
            cv2.line(mask, a, b, 255, self._mm(rng.uniform(0.2, 0.3)))
            colour = self.mask_colour

        elif defect_class == "short":
            # A copper bridge leaving a trace.
            start = self._point(self.trace_points)
            a, b = self._segment(start, rng.uniform(0.8, 1.4))
            cv2.line(mask, a, b, 255, self._mm(rng.uniform(0.15, 0.25)))
            colour = self.trace_colour

        elif defect_class == "spur":
            # A short copper stub sticking out of a trace.
            start = self._point(self.trace_points)
            a, b = self._segment(start, rng.uniform(0.35, 0.6))
            cv2.line(mask, a, b, 255, self._mm(rng.uniform(0.12, 0.2)))
            colour = self.trace_colour

        elif defect_class == "mousebite":
            # Small bites out of a trace, in a row.
            start = self._point(self.trace_points)
            angle = rng.uniform(0, 2 * math.pi)
            radius = self._mm(rng.uniform(0.1, 0.15))

            for i in range(rng.randint(2, 3)):
                cx = int(start[0] + i * 2.2 * radius * math.cos(angle))
                cy = int(start[1] + i * 2.2 * radius * math.sin(angle))
                cv2.circle(mask, (cx, cy), radius, 255, -1)

            colour = self.mask_colour

        elif defect_class == "spurious_copper":
            # A stray copper island on bare solder mask.
            centre = self._point(self.mask_points)
            axes = (
                self._mm(rng.uniform(0.2, 0.45)),
                self._mm(rng.uniform(0.15, 0.35))
            )
            cv2.ellipse(
                mask, centre, axes, rng.uniform(0, 180), 0, 360, 255, -1
            )
            colour = self.trace_colour

        elif defect_class == "pin_hole":
            # A hole in the copper.
            centre = self._point(self.trace_points)
            cv2.circle(mask, centre, self._mm(rng.uniform(0.1, 0.18)), 255, -1)
            colour = self.hole_colour

        else:
            raise ValueError(f"Unknown defect class: {defect_class}")

        before = image.copy()

        image[mask > 0] = colour

        # Ground truth is what visibly changed: at least VISIBLE_CHANGE
        # grey levels in some channel, over at least MIN_VISIBLE_MM2.
        change = cv2.absdiff(image, before).max(axis=2)
        changed = change >= VISIBLE_CHANGE

        min_pixels = MIN_VISIBLE_MM2 * self.px_per_mm ** 2

        if changed.sum() < min_pixels:
            return None

        ys, xs = np.where(changed)

        bbox = [
            int(xs.min()),
            int(ys.min()),
            int(xs.max()) + 1,
            int(ys.max()) + 1
        ]

        return {
            "class": defect_class,
            "bbox_px": bbox,
            "bbox_mm": self.bbox_to_mm(bbox),
            "source": "synthetic"
        }

    # ======================================
    # BOARDS
    # ======================================

    def build_board(
        self,
        sample_id,
        defective=False,
        defect_count=None
    ):

        self.output_dir.mkdir(parents=True, exist_ok=True)

        image = self.golden_image.copy()

        defects = []

        if defective:

            if defect_count is None:
                defect_count = self.rng.randint(1, 3)

            if defect_count < 1:
                raise ValueError("Defective boards require defects")

            for _ in range(defect_count):
                defects.append(self.add_defect(image))

        image_path = self.output_dir / f"{sample_id}.png"

        if not cv2.imwrite(str(image_path), image):
            raise IOError(f"Cannot save {image_path}")

        metadata = {
            "sample_id": sample_id,
            "board_id": self.board_id,
            "board_name": "INSPECTRA Simulation PCB",
            "golden_path": str(self.golden_path),
            "image_path": str(image_path),
            "width_mm": self.width_mm,
            "height_mm": self.height_mm,
            "width_px": self.width_px,
            "height_px": self.height_px,
            "is_defective": defective,
            "expected_decision": "FAIL" if defective else "PASS",
            "defect_count": len(defects),
            "defects": defects,
            "dataset": self.dataset
        }

        with (self.output_dir / f"{sample_id}.json").open(
            "w",
            encoding="utf-8"
        ) as file:

            json.dump(metadata, file, indent=4)

        return metadata

    def build_batch(
        self,
        total_boards=20,
        defect_rate=0.4
    ):

        flags, defective_count = defect_flags(
            self.rng, total_boards, defect_rate
        )

        boards = [
            self.build_board(
                sample_id=f"PCB-{index:03d}",
                defective=defective
            )
            for index, defective in enumerate(flags, start=1)
        ]

        return write_manifest(
            self.output_dir,
            self.dataset,
            boards,
            total_boards,
            defective_count
        )


class DeepPCBSource:
    """
    Boards from a DeepPCB checkout. root is the PCBData folder (or the
    repository root containing it). Uses test.txt (the test split)
    when present, otherwise every pair found.
    """

    dataset = "deeppcb_test"

    # DeepPCB images: 640 x 640 px at about 48 px/mm.
    PX_PER_MM = 48.0

    # DeepPCB defect type ids.
    CLASSES = {
        1: "open",
        2: "short",
        3: "mousebite",
        4: "spur",
        5: "spurious_copper",
        6: "pin_hole",
    }

    def __init__(self, root, seed=None, output_dir=None):

        root = Path(root)

        if (root / "PCBData").is_dir():
            root = root / "PCBData"

        if not root.is_dir():
            raise FileNotFoundError(f"DeepPCB folder not found: {root}")

        self.root = root
        self.rng = random.Random(seed)
        self.output_dir = Path(output_dir or OUTPUT_DIR / "boards")
        self.pairs = self._find_pairs()

        if not self.pairs:
            raise FileNotFoundError(
                f"No DeepPCB template/test pairs under {root}"
            )

    def _find_pairs(self):

        split = self.root / "test.txt"

        if split.is_file():

            pairs = []

            for line in split.read_text(encoding="utf-8").splitlines():

                parts = line.split()

                if len(parts) < 2:
                    continue

                image = self.root / parts[0]
                stem = image.with_suffix("")
                pairs.append((
                    Path(f"{stem}_temp.jpg"),
                    Path(f"{stem}_test.jpg"),
                    self.root / parts[1]
                ))

            return [p for p in pairs if p[0].is_file() and p[1].is_file()]

        pairs = []

        for test in sorted(self.root.rglob("*_test.jpg")):

            image_id = test.name[:-len("_test.jpg")]
            template = test.with_name(f"{image_id}_temp.jpg")
            notes = test.parent.parent / f"{test.parent.name}_not" / f"{image_id}.txt"

            if template.is_file():
                pairs.append((template, test, notes))

        return pairs

    def _defects(self, notes_path, width_px, height_px, width_mm, height_mm):

        defects = []

        if not notes_path.is_file():
            return defects

        for line in notes_path.read_text(encoding="utf-8").splitlines():

            values = [v for v in re.split(r"[,\s]+", line.strip()) if v]

            if len(values) < 5:
                continue

            x1, y1, x2, y2, kind = (int(float(v)) for v in values[:5])

            if kind not in self.CLASSES:
                continue

            defects.append({
                "class": self.CLASSES[kind],
                "bbox_px": [x1, y1, x2, y2],
                "bbox_mm": [
                    round(x1 * width_mm / width_px, 4),
                    round(y1 * height_mm / height_px, 4),
                    round(x2 * width_mm / width_px, 4),
                    round(y2 * height_mm / height_px, 4)
                ],
                "source": "deeppcb"
            })

        return defects

    def build_batch(self, total_boards=20, defect_rate=0.4):

        flags, defective_count = defect_flags(
            self.rng, total_boards, defect_rate
        )

        chosen = self.rng.sample(
            self.pairs,
            min(total_boards, len(self.pairs))
        )

        while len(chosen) < total_boards:
            chosen.append(self.rng.choice(self.pairs))

        boards = []

        for index, (defective, (template, test, notes)) in enumerate(
            zip(flags, chosen),
            start=1
        ):

            image = cv2.imread(str(template), cv2.IMREAD_GRAYSCALE)

            if image is None:
                raise IOError(f"Cannot load {template}")

            height_px, width_px = image.shape[:2]
            width_mm = round(width_px / self.PX_PER_MM, 3)
            height_mm = round(height_px / self.PX_PER_MM, 3)

            image_id = template.name[:-len("_temp.jpg")]

            defects = (
                self._defects(notes, width_px, height_px, width_mm, height_mm)
                if defective else []
            )

            boards.append({
                "sample_id": f"PCB-{index:03d}",
                # One design per DeepPCB template.
                "board_id": f"DPCB-{image_id}",
                "board_name": f"DeepPCB {image_id}",
                "golden_path": str(template),
                "image_path": str(test if defective else template),
                "width_mm": width_mm,
                "height_mm": height_mm,
                "width_px": width_px,
                "height_px": height_px,
                "is_defective": defective,
                "expected_decision": "FAIL" if defective else "PASS",
                "defect_count": len(defects),
                "defects": defects,
                "dataset": self.dataset
            })

        self.output_dir.mkdir(parents=True, exist_ok=True)

        return write_manifest(
            self.output_dir,
            self.dataset,
            boards,
            total_boards,
            defective_count
        )
