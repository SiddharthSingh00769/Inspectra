"""
Offline evaluation of the OpenCV inspection (M3), without the backend.

Builds boards with known defects, captures them with the simulator's
camera model (noise, blur, skew, belt overshoot), inspects them with
inspection.inspect_regions() and reports per-class precision and
recall, a confusion matrix and board-level rates.

    python -m inspection.evaluate --boards 40
    python -m inspection.evaluate --sweep            # compare settings
    python -m inspection.evaluate --set min_difference=24 --set colour_difference=true
    python -m inspection.evaluate --lighting-jitter  # brighter/darker captures
    python -m inspection.evaluate --calibrate        # suggest decision thresholds
    python -m inspection.evaluate --dataset deeppcb --deeppcb-dir path/to/DeepPCB

Settings start from the cv section of config/machine.yaml. Captures
are generated once and reused for every settings variant, so a sweep
compares like with like. Needs the simulator's requirements
(sim/requirements.txt).
"""

from __future__ import annotations

import argparse
import json
import random
import tempfile
import time
from dataclasses import asdict
from datetime import datetime
from pathlib import Path

import numpy as np

from inspection.defect_detection import DetectionSettings, load_detection_settings
from inspection.evaluation import (
    DEFECT_CLASSES,
    format_confusion_matrix,
    match_board,
    summarize,
)
from inspection.inspection import inspect_regions
from inspection.preprocess import resize_to_px_per_mm
from inspection.scan_plan import load_camera_config
from inspection.thresholds import ScoredDetection, suggest_thresholds

ROOT_DIR = Path(__file__).resolve().parent.parent
OUTPUT_DIR = ROOT_DIR / "sim" / "output" / "evaluations"

# Variants compared by --sweep, on top of the configured settings.
SWEEP = {
    "configured": {},
    "grey (old default)": {"colour_difference": False, "match_lighting": False,
                           "thin_feature_difference": 0, "min_blob_area": 20},
    "colour": {"colour_difference": True},
    "colour + lighting": {"colour_difference": True, "match_lighting": True},
    "colour, min area 10": {"colour_difference": True, "min_blob_area": 10},
    "colour, thin 35": {"colour_difference": True, "thin_feature_difference": 35},
    "colour, min area 10, thin 35": {
        "colour_difference": True, "min_blob_area": 10, "thin_feature_difference": 35,
    },
    "colour, min_diff 24": {"colour_difference": True, "min_difference": 24},
}


# ------------------------------------------------------------
# Dataset: boards, references and captures (generated once)
# ------------------------------------------------------------

def build_boards(args, work_dir: Path) -> list[dict]:
    from sim.board_builder import BoardBuilder, DeepPCBSource

    if args.dataset == "deeppcb":
        source = DeepPCBSource(args.deeppcb_dir, seed=args.seed, output_dir=work_dir)
    else:
        source = BoardBuilder(seed=args.seed, output_dir=work_dir)

    return source.build_batch(
        total_boards=args.boards, defect_rate=args.defect_rate
    )["boards"]


def apply_lighting(image: np.ndarray, rng: random.Random) -> np.ndarray:
    """A brighter or darker, higher or lower contrast capture."""

    gain = rng.uniform(0.85, 1.15)
    offset = rng.uniform(-20, 20)
    return np.clip(image.astype(np.float32) * gain + offset, 0, 255).astype(np.uint8)


def capture_cases(boards: list[dict], args) -> list[dict]:
    """References per design and one scan per board, kept in memory."""

    from sim.camera import VirtualCamera

    canonical = load_camera_config().canonical_px_per_mm
    rng = random.Random(args.seed)
    references: dict[str, dict[int, np.ndarray]] = {}
    cases = []

    for board in boards:
        size = dict(
            board_width_mm=board["width_mm"], board_height_mm=board["height_mm"]
        )

        if board["board_id"] not in references:
            golden = VirtualCamera(image_path=board["golden_path"], **size)
            golden.enable_effects = False
            golden.enable_position_error = False
            golden.prepare_scan()
            references[board["board_id"]] = {
                region.region_no: resize_to_px_per_mm(
                    golden.capture_region(region.region_no, board_only=True)[0],
                    golden.camera_px_per_mm,
                    canonical,
                )
                for region in golden.plan.regions
            }

        camera = VirtualCamera(
            image_path=board["image_path"], seed=rng.randrange(2 ** 32), **size
        )
        camera.prepare_scan()
        regions = []

        for region in camera.plan.regions:
            image, metadata = camera.capture_region(region.region_no)

            if args.lighting_jitter:
                image = apply_lighting(image, rng)

            regions.append({
                "region_no": region.region_no,
                "scan_x_mm": metadata["planned_x_mm"],
                "actual_scan_x_mm": metadata["scan_x_mm"],
                "image": image,
                "reference": references[board["board_id"]][region.region_no],
                "image_px_per_mm": camera.camera_px_per_mm,
            })

        cases.append({
            "sample_id": board["sample_id"],
            "ground_truth": [
                {"class": d["class"], "bbox_mm": d["bbox_mm"]}
                for d in board["defects"]
            ],
            "regions": regions,
        })

    return cases


# ------------------------------------------------------------
# Evaluation
# ------------------------------------------------------------

def run_variant(cases: list[dict], settings: DetectionSettings) -> dict:
    boards = []
    started = time.perf_counter()

    for case in cases:
        result = inspect_regions(case["regions"], stitch=False, settings=settings)
        boards.append({
            "sample_id": case["sample_id"],
            "ground_truth": case["ground_truth"],
            "predictions": [
                {
                    "class": defect["class"],
                    "bbox_mm": defect["bbox_mm"],
                    "confidence": defect["confidence"],
                }
                for defect in result["defects"]
            ],
            "alignment_failures": len(result["alignment_failures"]),
        })

    elapsed = time.perf_counter() - started
    summary = summarize(boards)
    summary["overall"]["alignment_failures"] = sum(
        b["alignment_failures"] for b in boards
    )
    summary["overall"]["ms_per_board"] = round(elapsed / max(1, len(cases)) * 1000, 1)

    return {"settings": asdict(settings), "summary": summary, "boards": boards}


def scored_detections(boards: list[dict]) -> list[ScoredDetection]:
    """Each prediction with whether it landed on a real defect."""

    scored = []

    for board in boards:
        for prediction in board["predictions"]:
            hit = match_board(board["ground_truth"], [prediction]).true_positive_predictions
            scored.append(ScoredDetection(
                confidence=prediction["confidence"],
                is_defect=bool(hit),
                defect_class=prediction["class"],
            ))

    return scored


def _format_row(name: str, summary: dict) -> str:
    overall = summary["overall"]
    per_class = summary["recall_by_class"]

    def pct(value):
        return "  -  " if value is None else f"{value:5.1f}"

    classes = " ".join(
        pct(per_class.get(c, {}).get("recall_percent")) for c in DEFECT_CLASSES
    )

    return (
        f"{name[:34]:34} {pct(overall['recall_percent'])} "
        f"{pct(overall['precision_percent'])} {pct(overall['f1_percent'])} "
        f"{overall['false_alarms_per_board']:6.2f}  {classes}"
    )


def print_table(results: dict[str, dict]) -> None:
    short = ["open", "short", "mouse", "spur", "sp.cu", "pinh"]
    print(
        f"\n{'variant':34} {'rec%':>5} {'prec%':>5} {'F1%':>5} {'FA/bd':>6}  "
        + " ".join(f"{s:>5}" for s in short)
    )
    print("-" * 104)
    for name, result in results.items():
        print(_format_row(name, result["summary"]))
    print("rec/prec/F1: defects found, OpenCV boxes on a real defect; "
          "FA/bd: false alarms per board; right: recall per class")


def parse_value(text: str):
    lowered = text.lower()
    if lowered in ("true", "false"):
        return lowered == "true"
    try:
        return int(text)
    except ValueError:
        return float(text)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--boards", type=int, default=40)
    parser.add_argument("--defect-rate", type=float, default=0.6)
    parser.add_argument("--seed", type=int, default=7)
    parser.add_argument("--dataset", choices=["synthetic", "deeppcb"], default="synthetic")
    parser.add_argument("--deeppcb-dir", type=Path)
    parser.add_argument(
        "--set", action="append", default=[], metavar="NAME=VALUE",
        help="override a cv setting, e.g. --set min_difference=24",
    )
    parser.add_argument("--sweep", action="store_true", help="compare the SWEEP variants")
    parser.add_argument(
        "--lighting-jitter", action="store_true",
        help="vary brightness/contrast of each capture (+/-15 %%, +/-20 levels)",
    )
    parser.add_argument(
        "--calibrate", action="store_true",
        help="suggest decision thresholds from the scored detections",
    )
    parser.add_argument("--output", type=Path, help="report JSON (default: sim/output/evaluations)")
    args = parser.parse_args(argv)

    if args.dataset == "deeppcb" and not args.deeppcb_dir:
        parser.error("--dataset deeppcb needs --deeppcb-dir")

    base = load_detection_settings()
    overrides = {}
    for item in args.set:
        name, _, value = item.partition("=")
        overrides[name.strip()] = parse_value(value.strip())
    base = base.replace(**overrides)

    variants = (
        {name: base.replace(**changes) for name, changes in SWEEP.items()}
        if args.sweep else {"settings": base}
    )

    print(f"Building {args.boards} {args.dataset} boards and captures (seed {args.seed})...")
    with tempfile.TemporaryDirectory(prefix="inspectra-eval-") as work:
        cases = capture_cases(build_boards(args, Path(work)), args)

    results = {}
    for name, settings in variants.items():
        print(f"  evaluating: {name}")
        results[name] = run_variant(cases, settings)

    print_table(results)

    best_name = max(
        results, key=lambda n: results[n]["summary"]["overall"]["f1_percent"] or 0
    )
    best = results[best_name]["summary"]
    print(f"\nConfusion matrix ({best_name}):")
    print(format_confusion_matrix(best["confusion_matrix"]))

    report = {
        "created_at": datetime.now().isoformat(timespec="seconds"),
        "dataset": args.dataset,
        "boards": args.boards,
        "defect_rate": args.defect_rate,
        "seed": args.seed,
        "lighting_jitter": args.lighting_jitter,
        "variants": {
            name: {"settings": r["settings"], "summary": r["summary"]}
            for name, r in results.items()
        },
    }

    if args.calibrate:
        scored = scored_detections(results[best_name]["boards"])
        suggestion = suggest_thresholds(scored)
        report["threshold_suggestion"] = suggestion
        print(f"\nThreshold suggestion from {len(scored)} detections ({best_name}):")
        print(json.dumps(suggestion, indent=2))
        print(
            "OpenCV scores are difference strength, not model confidence: "
            "use this for the AI model's detections once it is integrated."
        )

    output = args.output or OUTPUT_DIR / f"eval_{datetime.now():%Y%m%d_%H%M%S}.json"
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(f"\nReport: {output}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
