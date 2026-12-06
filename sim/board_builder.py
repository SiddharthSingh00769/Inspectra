
import json
import random
from pathlib import Path

import cv2
import numpy as np

from sim.config import ROOT_DIR, OUTPUT_DIR


class BoardBuilder:

    def __init__(
        self,
        golden_path=None,
        width_mm=53.0,
        height_mm=27.0,
        seed=None
    ):

        self.golden_path = Path(
            golden_path
            or ROOT_DIR / "data" / "golden_board.png"
        )

        self.width_mm = width_mm
        self.height_mm = height_mm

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

        self.px_per_mm_x = (
            self.width_px / self.width_mm
        )

        self.px_per_mm_y = (
            self.height_px / self.height_mm
        )

        self.output_dir = OUTPUT_DIR / "boards"

        self.output_dir.mkdir(
            parents=True,
            exist_ok=True
        )

    def bbox_to_mm(self, bbox):

        x1, y1, x2, y2 = bbox

        return [
            round(x1 / self.px_per_mm_x, 4),
            round(y1 / self.px_per_mm_y, 4),
            round(x2 / self.px_per_mm_x, 4),
            round(y2 / self.px_per_mm_y, 4)
        ]

    def add_defect(self, image):

        defect_type = self.rng.choice([
            "synthetic_dark_patch",
            "synthetic_bright_patch",
            "synthetic_scratch"
        ])

        size = self.rng.randint(12, 30)

        margin = size + 5

        x = self.rng.randint(
            margin,
            self.width_px - margin - 1
        )

        y = self.rng.randint(
            margin,
            self.height_px - margin - 1
        )

        mask = np.zeros(
            image.shape[:2],
            dtype=np.uint8
        )

        if defect_type == "synthetic_dark_patch":

            cv2.circle(
                mask,
                (x, y),
                size // 2,
                255,
                -1
            )

            color = (15, 15, 15)

        elif defect_type == "synthetic_bright_patch":

            cv2.rectangle(
                mask,
                (x - size // 2, y - size // 3),
                (x + size // 2, y + size // 3),
                255,
                -1
            )

            color = (190, 190, 190)

        else:

            cv2.line(
                mask,
                (x - size // 2, y - size // 2),
                (x + size // 2, y + size // 2),
                255,
                thickness=4
            )

            color = (10, 10, 10)

        before = image.copy()

        image[mask > 0] = color

        changed = np.any(
            image != before,
            axis=2
        )

        ys, xs = np.where(changed)

        if len(xs) == 0:
            raise RuntimeError(
                "Synthetic defect did not change image"
            )

        bbox = [
            int(xs.min()),
            int(ys.min()),
            int(xs.max()) + 1,
            int(ys.max()) + 1
        ]

        return {
            "class": defect_type,
            "bbox_px": bbox,
            "bbox_mm": self.bbox_to_mm(bbox),
            "source": "synthetic"
        }

    def build_board(
        self,
        sample_id,
        defective=False,
        defect_count=None
    ):

        image = self.golden_image.copy()

        defects = []

        if defective:

            if defect_count is None:
                defect_count = self.rng.randint(1, 3)

            if defect_count < 1:
                raise ValueError(
                    "Defective boards require defects"
                )

            for _ in range(defect_count):

                defect = self.add_defect(image)

                defects.append(defect)

        filename = f"{sample_id}.png"

        image_path = self.output_dir / filename

        if not cv2.imwrite(str(image_path), image):

            raise IOError(
                f"Cannot save {image_path}"
            )

        metadata = {
            "sample_id": sample_id,
            "board_id": "SIM-PCB-001",
            "image_path": str(image_path),
            "width_mm": self.width_mm,
            "height_mm": self.height_mm,
            "width_px": self.width_px,
            "height_px": self.height_px,
            "is_defective": defective,
            "expected_decision": (
                "FAIL" if defective else "PASS"
            ),
            "defect_count": len(defects),
            "defects": defects,
            "dataset": "synthetic_smoke_test"
        }

        metadata_path = (
            self.output_dir
            / f"{sample_id}.json"
        )

        with metadata_path.open(
            "w",
            encoding="utf-8"
        ) as file:

            json.dump(
                metadata,
                file,
                indent=4
            )

        return metadata

    def build_batch(
        self,
        total_boards=20,
        defect_rate=0.4
    ):

        if total_boards < 1:
            raise ValueError(
                "Board count must be positive"
            )

        if not 0 <= defect_rate <= 1:
            raise ValueError(
                "Defect rate must be between 0 and 1"
            )

        defective_count = round(
            total_boards * defect_rate
        )

        flags = (
            [True] * defective_count
            + [False] * (
                total_boards - defective_count
            )
        )

        self.rng.shuffle(flags)

        boards = []

        for index, defective in enumerate(
            flags,
            start=1
        ):

            board = self.build_board(
                sample_id=f"PCB-{index:03d}",
                defective=defective
            )

            boards.append(board)

        manifest = {
            "dataset": "synthetic_smoke_test",
            "total_boards": total_boards,
            "defective_boards": defective_count,
            "normal_boards": (
                total_boards - defective_count
            ),
            "defect_rate": (
                defective_count / total_boards
            ),
            "boards": boards
        }

        manifest_path = (
            self.output_dir / "ground_truth.json"
        )

        with manifest_path.open(
            "w",
            encoding="utf-8"
        ) as file:

            json.dump(
                manifest,
                file,
                indent=4
            )

        return manifest


if __name__ == "__main__":

    builder = BoardBuilder(seed=42)

    manifest = builder.build_batch(
        total_boards=20,
        defect_rate=0.4
    )

    print("INSPECTRA BOARD BUILDER")
    print("-----------------------------")

    print(
        f"Total boards: "
        f"{manifest['total_boards']}"
    )

    print(
        f"Normal boards: "
        f"{manifest['normal_boards']}"
    )

    print(
        f"Defective boards: "
        f"{manifest['defective_boards']}"
    )

    for board in manifest["boards"]:

        print(
            f"{board['sample_id']} | "
            f"{board['expected_decision']} | "
            f"Defects: {board['defect_count']}"
        )

    print(
        f"\nOutput directory: "
        f"{builder.output_dir}"
    )

    print("Board generation completed!")
