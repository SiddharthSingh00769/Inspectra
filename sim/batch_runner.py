
import argparse
import csv
import json
import time
from datetime import datetime
from statistics import mean
from uuid import uuid4

from sim.config import OUTPUT_DIR
from sim.board_builder import BoardBuilder
from sim.inspection_runner import InspectionRunner


def percentage(numerator, denominator):

    if denominator == 0:
        return None

    return round(
        numerator / denominator * 100,
        2
    )


def calculate_metrics(rows, elapsed):

    completed = [
        row for row in rows
        if row["status"] == "completed"
    ]

    defective = [
        row for row in completed
        if row["is_defective"]
    ]

    normal = [
        row for row in completed
        if not row["is_defective"]
    ]

    escaped = [
        row for row in defective
        if row["sorted_tray"] == "PASS"
    ]

    false_rejects = [
        row for row in normal
        if row["sorted_tray"] == "FAIL"
    ]

    true_accepts = [
        row for row in normal
        if row["sorted_tray"] == "PASS"
    ]

    true_rejects = [
        row for row in defective
        if row["sorted_tray"] == "FAIL"
    ]

    correctly_sorted = [
        row for row in completed
        if row["sorted_tray"] == (
            "PASS"
            if row["actual_decision"] == "PASS"
            else "FAIL"
        )
    ]

    average_timings = {}

    timing_fields = [
        "capture_ms",
        "upload_ms",
        "backend_wait_ms",
        "simulated_servo_ms",
        "headless_wall_clock_ms"
    ]

    for field in timing_fields:

        values = [
            row[field]
            for row in completed
            if row.get(field) is not None
        ]

        average_timings[field] = (
            round(mean(values), 2)
            if values else None
        )

    return {
        "dataset": "synthetic_smoke_test",

        "total_boards": len(rows),

        "completed_boards": len(completed),

        "error_count": (
            len(rows) - len(completed)
        ),

        "completion_rate_percent": percentage(
            len(completed),
            len(rows)
        ),

        "normal_boards_completed": len(normal),

        "defective_boards_completed": len(defective),

        "pass_decisions": sum(
            row["actual_decision"] == "PASS"
            for row in completed
        ),

        "fail_decisions": sum(
            row["actual_decision"] == "FAIL"
            for row in completed
        ),

        "review_decisions": sum(
            row["actual_decision"] == "REVIEW"
            for row in completed
        ),

        "pass_tray_count": sum(
            row["sorted_tray"] == "PASS"
            for row in completed
        ),

        "fail_tray_count": sum(
            row["sorted_tray"] == "FAIL"
            for row in completed
        ),

        "true_accepts": len(true_accepts),

        "true_rejects": len(true_rejects),

        "escaped_defects": len(escaped),

        "false_rejects": len(false_rejects),

        "escape_rate_percent": percentage(
            len(escaped),
            len(defective)
        ),

        "false_reject_rate_percent": percentage(
            len(false_rejects),
            len(normal)
        ),

        "classification_accuracy_percent": percentage(
            len(true_accepts) + len(true_rejects),
            len(completed)
        ),

        "sorting_accuracy_percent": percentage(
            len(correctly_sorted),
            len(completed)
        ),

        "batch_wall_clock_seconds": round(
            elapsed,
            2
        ),

        "headless_boards_per_minute": (
            round(
                len(completed) / elapsed * 60,
                2
            )
            if elapsed > 0 else None
        ),

        "average_timings_ms": average_timings,

        "model_versions": sorted({
            str(row["model_version"])
            for row in completed
        }),

        "limitations": [
            "Synthetic defects only",
            "Backend may use mock AI",
            "Failed inspections excluded from "
            "classification metrics",
            "Headless timing excludes conveyor travel",
            "Servo time is simulated, not wall-clock"
        ]
    }


def run_batch(
    total_boards=20,
    defect_rate=0.4,
    seed=42
):

    run_id = (
        datetime.now().strftime("%Y%m%d_%H%M%S")
        + "_"
        + uuid4().hex[:6]
    )

    output_dir = (
        OUTPUT_DIR
        / "batches"
        / run_id
    )

    output_dir.mkdir(
        parents=True,
        exist_ok=True
    )

    runner = InspectionRunner()

    rows = []

    try:

        runner.prepare_board()

        builder = BoardBuilder(seed=seed)

        # Preserve each batch's generated PCB images.

        builder.output_dir = (
            output_dir / "boards"
        )

        builder.output_dir.mkdir(
            parents=True,
            exist_ok=True
        )

        manifest = builder.build_batch(
            total_boards=total_boards,
            defect_rate=defect_rate
        )

        print("\nINSPECTRA BATCH RUN")
        print("=" * 50)
        print(f"Run ID: {run_id}")
        print(f"Boards: {total_boards}")
        print(f"Defect rate: {defect_rate:.0%}")
        print(f"Seed: {seed}")

        batch_start = time.perf_counter()

        for index, board in enumerate(
            manifest["boards"],
            start=1
        ):

            print("\n" + "=" * 50)

            print(
                f"PCB {index}/{total_boards}: "
                f"{board['sample_id']}"
            )

            row = {
                "sample_id": board["sample_id"],
                "is_defective": board["is_defective"],
                "defect_count": board["defect_count"],
                "expected_decision": (
                    board["expected_decision"]
                ),
                "inspection_id": None,
                "actual_decision": None,
                "sorted_tray": None,
                "model_version": None,
                "capture_ms": None,
                "upload_ms": None,
                "backend_wait_ms": None,
                "simulated_servo_ms": None,
                "headless_wall_clock_ms": None,
                "status": "error",
                "error": None
            }

            try:

                report = runner.inspect_board(
                    board
                )

                saved = runner.api.get_inspection(
                    report["inspection_id"]
                )

                if saved["status"] != "done":

                    raise RuntimeError(
                        "Inspection not completed"
                    )

                if (
                    saved["sorted_tray"]
                    != report["sorted_tray"]
                ):

                    raise RuntimeError(
                        "Sorting confirmation mismatch"
                    )

                row.update({
                    "inspection_id": (
                        report["inspection_id"]
                    ),
                    "actual_decision": (
                        report["actual_decision"]
                    ),
                    "sorted_tray": (
                        saved["sorted_tray"]
                    ),
                    "model_version": (
                        report["model_version"]
                    ),
                    "status": "completed"
                })

                for field in (
                    "capture_ms",
                    "upload_ms",
                    "backend_wait_ms",
                    "simulated_servo_ms",
                    "headless_wall_clock_ms"
                ):

                    row[field] = report[
                        "timings"
                    ].get(field)

                print(
                    f"Expected: "
                    f"{row['expected_decision']} | "
                    f"Actual: "
                    f"{row['actual_decision']} | "
                    f"Tray: "
                    f"{row['sorted_tray']}"
                )

            except Exception as exc:

                row["error"] = str(exc)

                print(f"PCB ERROR: {exc}")

            rows.append(row)

            # Save progress after every PCB.

            with (
                output_dir / "results.json"
            ).open(
                "w",
                encoding="utf-8"
            ) as file:

                json.dump(
                    rows,
                    file,
                    indent=4
                )

        elapsed = (
            time.perf_counter() - batch_start
        )

        metrics = calculate_metrics(
            rows,
            elapsed
        )

        metrics["run_id"] = run_id
        metrics["seed"] = seed
        metrics["requested_defect_rate"] = defect_rate

        with (
            output_dir / "results.csv"
        ).open(
            "w",
            newline="",
            encoding="utf-8"
        ) as file:

            writer = csv.DictWriter(
                file,
                fieldnames=list(rows[0].keys())
            )

            writer.writeheader()

            writer.writerows(rows)

        with (
            output_dir / "metrics.json"
        ).open(
            "w",
            encoding="utf-8"
        ) as file:

            json.dump(
                metrics,
                file,
                indent=4
            )

        print("\n" + "=" * 50)

        print("FINAL BATCH METRICS")

        print("=" * 50)

        print(
            json.dumps(
                metrics,
                indent=4
            )
        )

        print(f"\nReports saved to: {output_dir}")

        if metrics["error_count"] == 0:

            print("\nBATCH EXECUTION PASSED!")

        else:

            print(
                "\nBATCH COMPLETED WITH ERRORS!"
            )

        return metrics

    finally:

        runner.close()


def main():

    parser = argparse.ArgumentParser(
        description="INSPECTRA batch simulation"
    )

    parser.add_argument(
        "--boards",
        type=int,
        default=20
    )

    parser.add_argument(
        "--defect-rate",
        type=float,
        default=0.4
    )

    parser.add_argument(
        "--seed",
        type=int,
        default=42
    )

    args = parser.parse_args()

    if args.boards < 1:
        parser.error("--boards must be positive")

    if not 0 <= args.defect_rate <= 1:
        parser.error(
            "--defect-rate must be between 0 and 1"
        )

    metrics = run_batch(
        total_boards=args.boards,
        defect_rate=args.defect_rate,
        seed=args.seed
    )

    return (
        0
        if metrics["error_count"] == 0
        else 1
    )


if __name__ == "__main__":

    raise SystemExit(main())
