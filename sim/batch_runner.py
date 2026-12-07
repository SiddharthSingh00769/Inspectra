"""
Headless batch run: N boards through the real backend, then metrics.

    python -m sim run --boards 20 --defect-rate 0.4
    python -m sim run --api http://<ec2-host>:8000
    python -m sim run --dataset deeppcb --deeppcb-dir path/to/DeepPCB

Decision metrics depend on the AI. While the backend uses its mock AI
(model "stub-..."), set mock.decision: PASS in config/machine.yaml so
decisions come from OpenCV alone; the CV metrics below are valid either
way, since they only use the OpenCV differences.
"""

import argparse
import csv
import json
import time
from datetime import datetime
from statistics import mean
from uuid import uuid4

from sim.config import OUTPUT_DIR, DEFAULT_API_URL
from sim.board_builder import BoardBuilder, DeepPCBSource
from inspection.evaluation import summarize
from sim.inspection_runner import InspectionRunner


TIMING_FIELDS = (
    "capture_ms",
    "upload_ms",
    "backend_wait_ms",
    "simulated_servo_ms",
    "headless_wall_clock_ms"
)

def percentage(numerator, denominator):

    if denominator == 0:
        return None

    return round(numerator / denominator * 100, 2)


def detection_inputs(board, backend_result):
    """Ground truth and CV / AI predictions of one board, for summarize()."""

    ground_truth = [
        {"class": d["class"], "bbox_mm": d["bbox_mm"]} for d in board["defects"]
    ]
    cv = [
        {"class": c["class"], "bbox_mm": c["bbox_mm"]}
        for c in backend_result.get("cv_candidates") or []
    ]
    ai = [
        {"class": d["class"], "bbox_mm": d["bbox_mm"]}
        for d in backend_result.get("defects") or []
        if d.get("bbox_mm") and d.get("source", "AI") == "AI"
    ]

    return {"ground_truth": ground_truth, "cv": cv, "ai": ai}


def calculate_metrics(rows, elapsed, dataset):

    completed = [row for row in rows if row["status"] == "completed"]
    defective = [row for row in completed if row["is_defective"]]
    normal = [row for row in completed if not row["is_defective"]]

    escaped = [row for row in defective if row["sorted_tray"] == "PASS"]
    false_rejects = [row for row in normal if row["sorted_tray"] == "FAIL"]
    true_accepts = [row for row in normal if row["sorted_tray"] == "PASS"]
    true_rejects = [row for row in defective if row["sorted_tray"] == "FAIL"]

    correctly_sorted = [
        row for row in completed
        if row["sorted_tray"] == (
            "PASS" if row["actual_decision"] == "PASS" else "FAIL"
        )
    ]

    average_timings = {}

    for field in TIMING_FIELDS:

        values = [
            row[field] for row in completed if row.get(field) is not None
        ]

        average_timings[field] = round(mean(values), 2) if values else None

    # OpenCV on its own: did it flag the board / land on each defect?
    cv_flagged_defective = [r for r in defective if r["cv_candidate_count"] > 0]
    cv_flagged_normal = [r for r in normal if r["cv_candidate_count"] > 0]

    # Per-class precision / recall and confusion matrix (inspection/evaluation.py).
    cv_detection = summarize([
        {"ground_truth": r["_detection"]["ground_truth"],
         "predictions": r["_detection"]["cv"]}
        for r in completed
    ])

    model_versions = sorted({str(row["model_version"]) for row in completed})
    mock_ai = any(version.startswith("stub") for version in model_versions)

    limitations = [
        "Failed inspections excluded from classification metrics",
        "Headless timing excludes conveyor travel",
        "Servo time is simulated, not wall-clock"
    ]

    if dataset.startswith("synthetic"):
        limitations.insert(
            0,
            "Synthetic defects drawn on one golden board; use "
            "--dataset deeppcb for model accuracy"
        )

    if mock_ai:
        limitations.insert(
            0,
            "Backend used the mock AI: decision metrics reflect "
            "mock.decision in machine.yaml (PASS = OpenCV decides "
            "alone, null = random). The cv_* metrics are unaffected."
        )

    return {
        "dataset": dataset,
        "ai_mode": "mock" if mock_ai else "model",
        "total_boards": len(rows),
        "completed_boards": len(completed),
        "error_count": len(rows) - len(completed),
        "completion_rate_percent": percentage(len(completed), len(rows)),
        "normal_boards_completed": len(normal),
        "defective_boards_completed": len(defective),
        "pass_decisions": sum(r["actual_decision"] == "PASS" for r in completed),
        "fail_decisions": sum(r["actual_decision"] == "FAIL" for r in completed),
        "review_decisions": sum(r["actual_decision"] == "REVIEW" for r in completed),
        "pass_tray_count": sum(r["sorted_tray"] == "PASS" for r in completed),
        "fail_tray_count": sum(r["sorted_tray"] == "FAIL" for r in completed),
        "true_accepts": len(true_accepts),
        "true_rejects": len(true_rejects),
        "escaped_defects": len(escaped),
        "false_rejects": len(false_rejects),
        "escape_rate_percent": percentage(len(escaped), len(defective)),
        "false_reject_rate_percent": percentage(len(false_rejects), len(normal)),
        "classification_accuracy_percent": percentage(
            len(true_accepts) + len(true_rejects), len(completed)
        ),
        "sorting_accuracy_percent": percentage(
            len(correctly_sorted), len(completed)
        ),
        "cv_board_detection_rate_percent": percentage(
            len(cv_flagged_defective), len(defective)
        ),
        "cv_false_alarm_rate_percent": percentage(
            len(cv_flagged_normal), len(normal)
        ),
        "cv_defect_recall_percent": cv_detection["overall"]["recall_percent"],
        "cv_defect_precision_percent": cv_detection["overall"]["precision_percent"],
        "cv_defect_recall_by_class": cv_detection["recall_by_class"],
        "cv_confusion_matrix": cv_detection["confusion_matrix"],
        # The AI's own detections, once a real model is integrated.
        "ai_detection": None if mock_ai else summarize([
            {"ground_truth": r["_detection"]["ground_truth"],
             "predictions": r["_detection"]["ai"]}
            for r in completed
        ]),
        "batch_wall_clock_seconds": round(elapsed, 2),
        "headless_boards_per_minute": (
            round(len(completed) / elapsed * 60, 2) if elapsed > 0 else None
        ),
        "average_timings_ms": average_timings,
        "model_versions": model_versions,
        "limitations": limitations
    }


def build_boards(args, output_dir):

    if args.dataset == "deeppcb":

        if not args.deeppcb_dir:
            raise SystemExit("--dataset deeppcb needs --deeppcb-dir")

        source = DeepPCBSource(
            args.deeppcb_dir,
            seed=args.seed,
            output_dir=output_dir / "boards"
        )

    else:

        source = BoardBuilder(
            board_id=args.board_id,
            seed=args.seed,
            output_dir=output_dir / "boards"
        )

    return source.build_batch(
        total_boards=args.boards,
        defect_rate=args.defect_rate
    )


def run_batch(args):

    run_id = (
        datetime.now().strftime("%Y%m%d_%H%M%S")
        + "_"
        + uuid4().hex[:6]
    )

    output_dir = OUTPUT_DIR / "batches" / run_id

    output_dir.mkdir(parents=True, exist_ok=True)

    runner = InspectionRunner(
        base_url=args.api,
        output_dir=output_dir,
        seed=args.seed
    )

    rows = []

    try:

        runner.api.health()

        manifest = build_boards(args, output_dir)

        print("\nINSPECTRA BATCH RUN")
        print("=" * 50)
        print(f"Run ID: {run_id}")
        print(f"Backend: {runner.api.base_url}")
        print(f"Dataset: {manifest['dataset']}")
        print(f"Boards: {args.boards}")
        print(f"Defect rate: {args.defect_rate:.0%}")
        print(f"Seed: {args.seed}")

        batch_start = time.perf_counter()

        for index, board in enumerate(manifest["boards"], start=1):

            print("\n" + "=" * 50)
            print(f"PCB {index}/{args.boards}: {board['sample_id']}")

            row = {
                "sample_id": board["sample_id"],
                "board_id": board["board_id"],
                "is_defective": board["is_defective"],
                "defect_count": board["defect_count"],
                "defect_classes": ";".join(
                    d["class"] for d in board["defects"]
                ),
                "expected_decision": board["expected_decision"],
                "inspection_id": None,
                "actual_decision": None,
                "sorted_tray": None,
                "model_version": None,
                "ai_defect_count": None,
                "cv_candidate_count": None,
                "cv_defects_found": None,
                "overshoot_mm": None,
                "capture_ms": None,
                "upload_ms": None,
                "backend_wait_ms": None,
                "simulated_servo_ms": None,
                "headless_wall_clock_ms": None,
                "status": "error",
                "error": None,
                "_detection": None
            }

            try:

                report = runner.inspect_board(board)

                saved = runner.api.get_inspection(report["inspection_id"])

                if saved["status"] != "done":
                    raise RuntimeError("Inspection not completed")

                if saved["sorted_tray"] != report["sorted_tray"]:
                    raise RuntimeError("Sorting confirmation mismatch")

                detection = detection_inputs(board, report["backend_result"])

                row.update({
                    "inspection_id": report["inspection_id"],
                    "actual_decision": report["actual_decision"],
                    "sorted_tray": saved["sorted_tray"],
                    "model_version": report["model_version"],
                    "ai_defect_count": report["ai_defect_count"],
                    "cv_candidate_count": len(detection["cv"]),
                    "cv_defects_found": sum(
                        item["found"]
                        for item in summarize([{
                            "ground_truth": detection["ground_truth"],
                            "predictions": detection["cv"],
                        }])["recall_by_class"].values()
                    ),
                    "overshoot_mm": round(report["scan"]["overshoot_mm"], 3),
                    "status": "completed",
                    "_detection": detection
                })

                for field in TIMING_FIELDS:
                    row[field] = report["timings"].get(field)

                print(
                    f"Expected: {row['expected_decision']} | "
                    f"Actual: {row['actual_decision']} | "
                    f"Tray: {row['sorted_tray']} | "
                    f"CV: {row['cv_candidate_count']} "
                    f"({row['cv_defects_found']}/{row['defect_count']} "
                    f"defects found)"
                )

            except Exception as exc:

                row["error"] = str(exc)

                print(f"PCB ERROR: {exc}")

            rows.append(row)

            public_rows = [
                {k: v for k, v in r.items() if not k.startswith("_")}
                for r in rows
            ]

            # Save progress after every PCB.
            with (output_dir / "results.json").open(
                "w", encoding="utf-8"
            ) as file:
                json.dump(public_rows, file, indent=4)

        elapsed = time.perf_counter() - batch_start

        metrics = calculate_metrics(rows, elapsed, manifest["dataset"])

        metrics["run_id"] = run_id
        metrics["backend"] = runner.api.base_url
        metrics["seed"] = args.seed
        metrics["requested_defect_rate"] = args.defect_rate

        with (output_dir / "results.csv").open(
            "w", newline="", encoding="utf-8"
        ) as file:

            writer = csv.DictWriter(file, fieldnames=list(public_rows[0].keys()))
            writer.writeheader()
            writer.writerows(public_rows)

        with (output_dir / "metrics.json").open("w", encoding="utf-8") as file:
            json.dump(metrics, file, indent=4)

        print("\n" + "=" * 50)
        print("FINAL BATCH METRICS")
        print("=" * 50)
        print(json.dumps(metrics, indent=4))
        print(f"\nReports saved to: {output_dir}")

        if metrics["ai_mode"] == "mock":
            print(
                "\nNOTE: the backend used the mock AI; see "
                "metrics['limitations']."
            )

        if metrics["error_count"] == 0:
            print("\nBATCH EXECUTION PASSED!")
        else:
            print("\nBATCH COMPLETED WITH ERRORS!")

        return metrics

    finally:

        runner.close()


def add_common_arguments(parser, default_boards):

    parser.add_argument("--boards", type=int, default=default_boards)
    parser.add_argument("--defect-rate", type=float, default=0.4)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument(
        "--api",
        default=DEFAULT_API_URL,
        help="Backend URL (default: $INSPECTRA_API_URL or http://127.0.0.1:8000)"
    )
    parser.add_argument(
        "--dataset",
        choices=("synthetic", "deeppcb"),
        default="synthetic"
    )
    parser.add_argument(
        "--deeppcb-dir",
        help="DeepPCB checkout or its PCBData folder (for --dataset deeppcb)"
    )
    parser.add_argument(
        "--board-id",
        default="SIM-PCB-001",
        help="Design ID for synthetic boards"
    )


def validate_arguments(parser, args):

    if args.boards < 1:
        parser.error("--boards must be positive")

    if not 0 <= args.defect_rate <= 1:
        parser.error("--defect-rate must be between 0 and 1")

    if args.dataset == "deeppcb" and not args.deeppcb_dir:
        parser.error("--dataset deeppcb needs --deeppcb-dir")


def main():

    parser = argparse.ArgumentParser(
        prog="python -m sim run",
        description="INSPECTRA batch simulation"
    )

    add_common_arguments(parser, default_boards=20)

    args = parser.parse_args()

    validate_arguments(parser, args)

    metrics = run_batch(args)

    return 0 if metrics["error_count"] == 0 else 1


if __name__ == "__main__":

    raise SystemExit(main())
