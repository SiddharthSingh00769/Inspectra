"""
Headless batch run: N boards through the real backend, then metrics.

    python -m sim run --boards 20 --defect-rate 0.4
    python -m sim run --api http://<ec2-host>:8000
    python -m sim run --dataset deeppcb --deeppcb-dir path/to/DeepPCB
    python -m sim run --identify --designs 4 --unknown-boards 2

--identify: several designs are registered and boards of all of them
(plus unregistered ones) arrive mixed; the machine is never told which
design a board is. It sweeps, identifies and only then inspects (see
InspectionRunner.inspect_board). The source design stays in the results
as ground truth for scoring the identification.

Decision metrics depend on the AI. While the backend uses its mock AI
(model "stub-..."), set mock.decision: PASS in config/machine.yaml so
decisions come from OpenCV alone; the CV metrics below are valid either
way, since they only use the OpenCV differences.
"""

import argparse
import csv
import json
import random
import time
from datetime import datetime
from statistics import mean
from uuid import uuid4

from backend.event_logger.event_schema import SCHEMA_VERSION, now_ist
from backend.event_logger.event_service import RunEvents
from sim.config import OUTPUT_DIR, DEFAULT_API_URL
from sim.events import pcb_input_data
from sim.board_builder import BoardBuilder, DeepPCBSource, defect_flags, write_manifest
from sim.design_generator import generate_design, save_design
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
            "Synthetic defects drawn on "
            + ("generated designs and the golden board"
               if dataset == "synthetic_multi_design" else "one golden board")
            + "; use --dataset deeppcb for model accuracy"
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


# Sizes (mm) of the generated designs for --identify, after the golden
# board (53 x 27): small, similar-sized pairs and one longer board.
DESIGN_SIZES = [(40, 20), (40, 20), (25, 15), (12, 9), (70, 24), (30, 18)]


def build_identification_boards(args, output_dir):
    """
    Boards of several designs: the golden board and generated ones, all
    registered, plus --unknown-boards of designs that are never
    registered. Shuffled; each board keeps its design as ground truth.
    """

    rng = random.Random(args.seed)
    design_dir = output_dir / "designs"

    designs = [{
        "board_id": args.board_id, "golden_path": None,
        "width_mm": 53.0, "height_mm": 27.0, "registered": True,
    }]

    for index in range(args.designs - 1):
        width, height = DESIGN_SIZES[index % len(DESIGN_SIZES)]
        board_id = f"SIM-PCB-{index + 2:03d}"
        path = save_design(
            generate_design(args.seed * 100 + index, width, height),
            design_dir / f"{board_id}.png",
        )
        designs.append({
            "board_id": board_id, "golden_path": path,
            "width_mm": float(width), "height_mm": float(height), "registered": True,
        })

    for index in range(args.unknown_boards):
        width, height = DESIGN_SIZES[index % len(DESIGN_SIZES)]
        board_id = f"UNREGISTERED-{index + 1}"
        path = save_design(
            generate_design(args.seed * 100 + 50 + index, width, height),
            design_dir / f"{board_id}.png",
        )
        designs.append({
            "board_id": board_id, "golden_path": path,
            "width_mm": float(width), "height_mm": float(height), "registered": False,
        })

    registered = [d for d in designs if d["registered"]]
    flags, defective_count = defect_flags(rng, args.boards, args.defect_rate)
    boards = []

    for index, defective in enumerate(flags):
        design = registered[index % len(registered)]
        boards.append((design, defective))

    for design in designs:
        if not design["registered"]:
            boards.append((design, False))

    rng.shuffle(boards)
    builders = {}
    built = []

    for number, (design, defective) in enumerate(boards, start=1):
        builder = builders.get(design["board_id"])
        if builder is None:
            builder = builders[design["board_id"]] = BoardBuilder(
                golden_path=design["golden_path"],
                width_mm=design["width_mm"],
                height_mm=design["height_mm"],
                board_id=design["board_id"],
                seed=rng.randrange(2 ** 32),
                output_dir=output_dir / "boards",
            )
        board = builder.build_board(f"PCB-{number:03d}", defective=defective)
        board["registered"] = design["registered"]
        built.append(board)

    return write_manifest(
        output_dir / "boards", "synthetic_multi_design", built,
        len(built), sum(b["is_defective"] for b in built),
    )


def identification_metrics(rows):
    """How well boards were identified (ground truth: their design)."""

    rows = [r for r in rows if r.get("identification_result")]
    registered = [r for r in rows if r["registered"]]
    unregistered = [r for r in rows if not r["registered"]]
    matched = [r for r in rows if r["identification_result"] == "MATCH"]
    wrong = [r for r in matched if r["identified_as"] != r["board_id"]]
    width_errors = [abs(r["measured_width_error_mm"]) for r in rows
                    if r.get("measured_width_error_mm") is not None]
    height_errors = [abs(r["measured_height_error_mm"]) for r in rows
                     if r.get("measured_height_error_mm") is not None]
    times = [r["identification_ms"] for r in rows if r.get("identification_ms") is not None]

    return {
        "boards": len(rows),
        "registered_boards": len(registered),
        "unregistered_boards": len(unregistered),
        "match": len(matched),
        "uncertain": sum(r["identification_result"] == "UNCERTAIN" for r in rows),
        "unknown": sum(r["identification_result"] == "UNKNOWN" for r in rows),
        # Registered boards matched to their own design.
        "correct_matches": len(matched) - len(wrong),
        "registered_identified_percent": percentage(
            sum(r["identified_as"] == r["board_id"] for r in registered), len(registered)
        ),
        # Must stay 0: a wrong match would inspect against the wrong
        # golden reference.
        "wrong_matches": len(wrong),
        "unregistered_refused": sum(
            r["identification_result"] != "MATCH" for r in unregistered
        ),
        "held_for_operator": sum(r["status"] == "held_for_operator" for r in rows),
        "max_width_error_mm": round(max(width_errors), 3) if width_errors else None,
        "max_height_error_mm": round(max(height_errors), 3) if height_errors else None,
        "average_identification_ms": round(mean(times), 1) if times else None,
    }


def build_boards(args, output_dir):

    if getattr(args, "identify", False) and args.dataset == "synthetic":
        return build_identification_boards(args, output_dir)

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

    # Node events of this run (pcb_input, camera and tray CSVs; there is
    # no conveyor model in a batch run), as in the visual simulator.
    runner.events = RunEvents(run_id, output_dir, simulation=True)

    run_record = {
        "run_id": run_id,
        "schema_version": SCHEMA_VERSION,
        "simulation": True,
        "mode": "batch",
        "conveyor_modelled": False,
        "identify": getattr(args, "identify", False),
        "seed": args.seed,
        "api": runner.api.base_url,
        "requested_boards": args.boards,
        "defect_rate": args.defect_rate,
        "started_at": now_ist(),
        "finished_at": None,
        "status": "RUNNING",
        "error": None,
    }

    def write_run_record(**changes):
        run_record.update(changes)
        (output_dir / "run.json").write_text(
            json.dumps(run_record, indent=2), encoding="utf-8")

    write_run_record()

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

        identify = getattr(args, "identify", False)

        if identify:
            # Register each design and its golden references once, from
            # the clean design; unregistered designs stay unknown.
            prepared = set()
            for board in manifest["boards"]:
                if board.get("registered", True) and board["board_id"] not in prepared:
                    runner.prepare_design(board)
                    prepared.add(board["board_id"])
            print(f"\nRegistered designs: {', '.join(sorted(prepared))}")

        batch_start = time.perf_counter()

        for index, board in enumerate(manifest["boards"], start=1):

            print("\n" + "=" * 50)
            print(f"PCB {index}/{len(manifest['boards'])}: {board['sample_id']}")

            input_data, output_data = pcb_input_data(board, identify)
            runner.events.emit(
                "pcb_input", "pcb_received",
                sample_id=board["sample_id"], board_id=board["board_id"],
                input_data=input_data, output_data=output_data,
            )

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

            if identify:
                row.update({
                    "registered": board.get("registered", True),
                    "identification_id": None,
                    "identification_result": None,
                    "identified_as": None,
                    "identification_confidence": None,
                    "measured_width_error_mm": None,
                    "measured_height_error_mm": None,
                    "identification_ms": None,
                })

            try:

                report = runner.inspect_board(board, identify=identify)

                if identify:
                    identification = report["identification"]
                    outcome = identification.get("result") or {}
                    boundary = (identification.get("overview") or {}).get("boundary") or {}
                    row.update({
                        "identification_id": identification["identification_id"],
                        "identification_result": outcome.get("result"),
                        "identified_as": identification.get("board_id"),
                        "identification_confidence": outcome.get("confidence"),
                        "measured_width_error_mm": (
                            None if boundary.get("width_mm") is None
                            else round(boundary["width_mm"] - board["width_mm"], 3)
                        ),
                        "measured_height_error_mm": (
                            None if boundary.get("height_mm") is None
                            else round(boundary["height_mm"] - board["height_mm"], 3)
                        ),
                        "identification_ms": report["timings"].get("identification_ms"),
                    })

                    print(
                        f"Truth: {board['board_id']}"
                        f"{'' if row['registered'] else ' (unregistered)'} | "
                        f"Identified: {row['identification_result']} "
                        f"{row['identified_as'] or ''}"
                    )

                    if report["inspection_id"] is None:
                        row.update({
                            "actual_decision": report["actual_decision"],
                            "sorted_tray": report["sorted_tray"],
                            "status": "held_for_operator",
                        })
                        raise _Held()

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

            except _Held:

                pass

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

        if identify:
            metrics["identification"] = identification_metrics(rows)
            held = metrics["identification"]["held_for_operator"]
            metrics["error_count"] -= held
            metrics["limitations"].append(
                "Boards not identified (UNCERTAIN / UNKNOWN) are not inspected: "
                "they go to the FAIL tray for the operator and are left out of "
                "the inspection metrics"
            )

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

        write_run_record(
            finished_at=now_ist(),
            status="COMPLETE" if metrics["error_count"] == 0 else "COMPLETE_WITH_ERRORS",
            error_count=metrics["error_count"],
        )

        return metrics

    except BaseException as exc:

        write_run_record(
            finished_at=now_ist(), status="ERROR",
            error=str(exc) or type(exc).__name__,
        )
        raise

    finally:

        runner.close()


class _Held(Exception):
    """A board that was not identified: held, not inspected."""


def add_common_arguments(parser, default_boards, identify_default=False):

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
    parser.add_argument(
        "--identify",
        action=argparse.BooleanOptionalAction,
        default=identify_default,
        help="Do not tell the machine the design: sweep, identify, then "
             "inspect (several designs, some unregistered)"
    )
    parser.add_argument(
        "--designs", type=int, default=3,
        help="Registered designs with --identify (golden board + generated)"
    )
    parser.add_argument(
        "--unknown-boards", type=int, default=1,
        help="Boards of unregistered designs mixed in with --identify"
    )


def validate_arguments(parser, args):

    if args.boards < 1:
        parser.error("--boards must be positive")

    if not 0 <= args.defect_rate <= 1:
        parser.error("--defect-rate must be between 0 and 1")

    if args.dataset == "deeppcb" and not args.deeppcb_dir:
        parser.error("--dataset deeppcb needs --deeppcb-dir")

    if args.designs < 1 or args.unknown_boards < 0:
        parser.error("--designs must be >= 1 and --unknown-boards >= 0")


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
