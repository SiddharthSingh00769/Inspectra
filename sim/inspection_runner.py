"""
Drives one board through the real backend: register the design and its
golden references, scan, upload, run, wait for the decision, sort, and
confirm the sort.
"""

import json
import math
import random
import time
from pathlib import Path

import cv2

from sim.config import DEFAULT_API_URL, OUTPUT_DIR
from sim.api_client import APIError, InspectraAPI
from sim.camera import VirtualCamera
from sim.servo import ServoController
from sim.events import (
    confirmation_output,
    error_output,
    identification_output,
    inspection_output,
)

from inspection.overview_scanner import OverviewScanner, OverviewSettings, sweep_with_retry
from inspection.scan_plan import load_camera_config, load_config, plan_scan


class InspectionRunner:

    def __init__(
        self,
        base_url=None,
        output_dir=None,
        seed=None
    ):

        self.api = InspectraAPI(base_url or DEFAULT_API_URL)

        self.output_dir = Path(output_dir or OUTPUT_DIR)

        self.report_dir = self.output_dir / "inspections"

        self.capture_root = self.output_dir / "captures"

        self.rng = random.Random(seed)

        # board_id -> backend scan plan, for designs ready this run.
        self.scan_plans = {}

        # RunEvents (backend/event_logger) when the run logs node
        # events; set by the batch runner.
        self.events = None

    # ==========================================
    # VERIFY LOCAL AND BACKEND SCAN PLANS
    # ==========================================

    def verify_scan_plan(self, camera, board_id):

        scan_plan = self.scan_plans.get(board_id)

        if scan_plan is None:

            raise RuntimeError(
                f"Prepare board design {board_id} first"
            )

        local_regions = camera.plan.regions

        remote_regions = scan_plan["regions"]

        if len(local_regions) != len(remote_regions):

            raise RuntimeError(
                "Local and backend region counts differ"
            )

        for local, remote in zip(local_regions, remote_regions):

            if local.region_no != remote["region_no"]:
                raise RuntimeError("Region numbering mismatch")

            if not math.isclose(local.x_mm, remote["x_mm"], abs_tol=0.001):
                raise RuntimeError("Camera position mismatch")

            if not math.isclose(
                local.width_mm, remote["width_mm"], abs_tol=0.001
            ):
                raise RuntimeError("Region width mismatch")

        return True

    # ==========================================
    # REGISTER A BOARD DESIGN AND ITS GOLDEN REFERENCES
    # ==========================================

    def prepare_design(self, board):
        """
        Registers board["board_id"] (if needed) and uploads golden
        references captured from board["golden_path"]: clean, at the
        planned positions. Done once per design per run, so the
        references always match this simulator's camera model.
        """

        board_id = board["board_id"]

        if board_id in self.scan_plans:
            return self.scan_plans[board_id]

        print(f"\nPREPARING PCB DESIGN {board_id}")

        registered = self.api.get_boards()

        existing = next(
            (
                item
                for item in registered["boards"]
                if item["board_id"] == board_id
            ),
            None
        )

        if existing is None:

            self.api.register_board(
                board_id=board_id,
                board_name=board.get("board_name", board_id),
                width_mm=board["width_mm"],
                height_mm=board["height_mm"]
            )

            print("PCB design registered")

        elif not (
            math.isclose(existing["width_mm"], board["width_mm"])
            and math.isclose(existing["height_mm"], board["height_mm"])
        ):

            raise RuntimeError(
                f"Registered board {board_id} is "
                f"{existing['width_mm']} x {existing['height_mm']} mm, "
                f"not {board['width_mm']} x {board['height_mm']} mm"
            )

        else:

            print("PCB design already registered")

        self.scan_plans[board_id] = self.api.get_scan_plan(board_id)

        reference_camera = VirtualCamera(
            image_path=board["golden_path"],
            board_width_mm=board["width_mm"],
            board_height_mm=board["height_mm"]
        )

        # Golden references must be clean and at ideal positions.
        reference_camera.enable_effects = False
        reference_camera.enable_position_error = False
        reference_camera.prepare_scan()

        self.verify_scan_plan(reference_camera, board_id)

        reference_dir = self.output_dir / "references" / board_id

        reference_dir.mkdir(parents=True, exist_ok=True)

        for region in reference_camera.plan.regions:

            # Board area only: region width x board height.
            image, metadata = reference_camera.capture_region(
                region.region_no,
                board_only=True
            )

            image_path = reference_dir / f"region_{region.region_no:02d}.png"

            if not cv2.imwrite(str(image_path), image):
                raise IOError(f"Cannot save {image_path}")

            self.api.upload_reference(
                board_id=board_id,
                image_path=image_path,
                region_no=region.region_no,
                scan_x_mm=metadata["scan_x_mm"]
            )

        print(
            f"Golden references uploaded "
            f"({reference_camera.plan.total_regions} regions)"
        )

        return self.scan_plans[board_id]

    # ==========================================
    # CREATE CAMERA FOR A TEST PCB
    # ==========================================

    def create_camera(self, board):

        self.prepare_design(board)

        camera = VirtualCamera(
            image_path=board["image_path"],
            board_width_mm=board["width_mm"],
            board_height_mm=board["height_mm"],
            seed=self.rng.randrange(2 ** 32)
        )

        self.verify_scan_plan(camera, board["board_id"])

        return camera

    # ==========================================
    # CREATE INSPECTION RECORD
    # ==========================================

    def create_inspection(self, board_id):

        response = self.api.create_inspection(board_id)

        inspection_id = response["inspection_id"]

        print(f"\nInspection created: {inspection_id}")

        return inspection_id

    # ==========================================
    # UPLOAD CAPTURED REGIONS
    # ==========================================

    def upload_captures(
        self,
        inspection_id,
        board_id,
        captures,
        capture_dir
    ):

        capture_dir = Path(capture_dir)

        expected_regions = {
            region["region_no"]
            for region in self.scan_plans[board_id]["regions"]
        }

        actual_regions = {
            capture["region_no"]
            for capture in captures
        }

        if (
            actual_regions != expected_regions
            or len(captures) != len(expected_regions)
        ):

            raise RuntimeError(
                "Incomplete or duplicate camera captures"
            )

        for metadata in captures:

            region_no = metadata["region_no"]

            response = self.api.upload_region(
                inspection_id=inspection_id,
                image_path=capture_dir / metadata["filename"],
                region_no=region_no,
                scan_x_mm=metadata["scan_x_mm"]
            )

            print(
                f"Uploaded region {region_no} | "
                f"X = {metadata['scan_x_mm']:.2f} mm | "
                f"{response['regions_received']}/"
                f"{response['total_regions']}"
            )

    # ==========================================
    # RUN BACKEND INSPECTION
    # ==========================================

    def process_inspection(self, inspection_id):

        self.api.run_inspection(inspection_id)

        print("Backend processing started")

        result = self.api.wait_for_result(
            inspection_id,
            poll_interval=0.5,
            timeout=120
        )

        print(f"Decision: {result['decision']}")
        print(f"Model: {result.get('model_version')}")
        print(f"AI defects: {len(result.get('defects') or [])}")
        print(f"CV differences: {len(result.get('cv_candidates') or [])}")

        return result

    # ==========================================
    # CONFIRM SORTING
    # ==========================================

    def confirm_sorting(self, inspection_id, tray):

        return self.api.record_sorted(inspection_id, tray)

    # ==========================================
    # SAVE FINAL INSPECTION REPORT
    # ==========================================

    def save_report(self, board, result, tray, timings, scan=None, identification=None):

        report = {
            "sample_id": board["sample_id"],
            "board_id": board["board_id"],
            "inspection_id": result["inspection_id"],
            "dataset": board["dataset"],
            "ground_truth": board,
            "expected_decision": board["expected_decision"],
            "actual_decision": result["decision"],
            "sorted_tray": tray,
            "model_version": result.get("model_version"),
            "ai_defect_count": len(result.get("defects") or []),
            "cv_candidate_count": len(result.get("cv_candidates") or []),
            "review_reasons": result.get("review_reasons") or [],
            "scan": scan or {},
            "timings": timings,
            "identification": identification,
            "backend_result": result
        }

        self.report_dir.mkdir(parents=True, exist_ok=True)

        report_path = self.report_dir / f"{result['inspection_id']}.json"

        with report_path.open("w", encoding="utf-8") as file:
            json.dump(report, file, indent=4)

        print(f"Report saved: {report_path}")

        return report

    # ==========================================
    # IDENTIFY AN UNKNOWN BOARD (overview sweep)
    # ==========================================

    def physical_camera(self, board):
        """
        The camera over a board lying on the fixture. The board's true
        size only shapes the simulated scene (what the camera sees);
        nothing about the board is sent to the identification.
        """

        return VirtualCamera(
            image_path=board["image_path"],
            board_width_mm=board["width_mm"],
            board_height_mm=board["height_mm"],
            seed=self.rng.randrange(2 ** 32)
        )

    def identify(self, camera, capture_root):
        """
        Sweeps the camera over the board from the stopper until the
        board's far edge is seen (inspection/overview_scanner.py),
        retrying a failed sweep once (overview.max_attempts), uploads
        the frames of the last sweep with its status and lets the
        backend identify the board. Returns the backend's
        identification; after a failed last sweep it is a refusal
        (status "sweep_failed"), never an identified board.
        """

        sweeps = sweep_with_retry(self.overview_scanner(), camera.capture_at)
        scan = sweeps.scan

        for attempt in sweeps.attempts:
            print(
                f"Overview sweep {attempt.attempt}: {len(attempt.frames)} frames, "
                f"{attempt.status} ({attempt.reason})"
            )

        return self.send_identification(scan.frames, capture_root, sweep=scan)

    def overview_scanner(self):
        """The sweep for an unknown board, from machine.yaml."""

        return OverviewScanner(
            load_camera_config(), OverviewSettings.from_config(load_config())
        )

    def send_identification(self, frames, capture_root, sweep=None):
        """
        Uploads overview frames (OverviewFrame: frame_no, camera_x_mm,
        image) to a new identification and runs it, with the status of
        the sweep they come from (an OverviewScan). Returns the backend's
        identification. A sweep that is not complete is refused by the
        backend (422): the identification is then returned with status
        "sweep_failed" and the reason, and has no board_id.
        """

        report = None
        if sweep is not None:
            report = {"status": sweep.status, "reason": sweep.reason,
                      "attempts": getattr(sweep, "attempt", 1)}

        identification_id = self.api.create_identification()["identification_id"]

        frame_dir = Path(capture_root) / identification_id
        frame_dir.mkdir(parents=True, exist_ok=True)

        for frame in frames:

            path = frame_dir / f"frame_{frame.frame_no:02d}.png"

            if not cv2.imwrite(str(path), frame.image):
                raise IOError(f"Cannot save {path}")

            # The simulator's positions are simulated, not an encoder's.
            self.api.upload_overview_frame(
                identification_id, path, frame.frame_no, frame.camera_x_mm,
                position_source="simulated",
            )

        try:
            result = self.api.run_identification(identification_id, sweep=report)
        except APIError as exc:
            if exc.status_code != 422:
                raise
            result = self.api.get_identification(identification_id)
            if result.get("status") != "sweep_failed":
                raise
            print(f"Identification {identification_id} refused: {result.get('error')}")
            return result

        outcome = (result.get("result") or {}).get("result", result["status"])
        boundary = (result.get("overview") or {}).get("boundary") or {}

        if boundary.get("width_mm") is not None:
            print(
                f"Measured {boundary['width_mm']:.2f} x {boundary['height_mm']:.2f} mm, "
                f"leading edge at {boundary['x_start_mm']:.2f} mm "
                f"(confidence {boundary['confidence']:.2f})"
            )

        print(
            f"Identification {identification_id}: {outcome} "
            f"{result.get('board_id') or ''}".rstrip()
        )

        for reason in (result.get("result") or {}).get("reasons") or []:
            print(f"  - {reason}")

        return result

    def open_identified_inspection(self, identification, camera):
        """
        For a settled identification (MATCH, or the operator's choice):
        opens the inspection and aims the camera at the registered
        design's plan, relative to where the overview measured the
        board. Returns the created inspection, or None when the board
        was not identified (then nothing is opened).
        """

        board_id = identification.get("board_id")

        if board_id is None:
            return None

        matched = identification["matched_board"]

        self.scan_plans[board_id] = matched["scan_plan"]

        created = self.api.create_inspection(
            identification_id=identification["identification_id"]
        )

        print(f"\nInspection created: {created['inspection_id']} ({board_id})")

        camera.aim(
            board_offset_mm=created["board_offset_mm"],
            plan=plan_scan(
                matched["width_mm"], matched["height_mm"], load_camera_config()
            )
        )

        self.verify_scan_plan(camera, board_id)

        return created

    # ==========================================
    # HEADLESS INSPECTION CYCLE
    # Used by the batch runner
    # ==========================================

    def sort(self, decision):
        """Runs the simulated servo; returns (tray, simulated ms)."""

        servo = ServoController()

        servo.start(decision)

        simulated_servo_time = 0.0

        dt = 0.01

        while not servo.completed:

            servo.update(dt)

            simulated_servo_time += dt

            if simulated_servo_time > 10.0:
                raise RuntimeError("Servo operation timed out")

        return servo.tray, round(simulated_servo_time * 1000, 2)

    def emit(self, node, action, board, status="SUCCESS", **ids_and_data):
        """A node event about this board, when the run logs events."""

        if self.events is None:
            return None

        return self.events.emit(
            node, action, sample_id=board["sample_id"], status=status,
            **ids_and_data
        )

    def inspect_board(self, board, overshoot_mm=None, identify=False):
        """
        One board through the machine. identify=True: the machine is not
        told which design it is; it sweeps, identifies the board, and
        inspects it only if the identification settled (a MATCH). Any
        other outcome sends the board to the FAIL tray for the operator,
        with no inspection against a guessed golden reference.

        With self.events set, each step is logged as a camera / tray
        event (the batch runner has no conveyor model, so no conveyor
        events); a failed step is logged FAILED before its error is
        raised.
        """

        cycle_start = time.perf_counter()

        timings = {}

        identification = None

        # What the machine knows: (board_id, inspection_id,
        # identification_id), updated as they become known.
        known = {"board_id": None if identify else board["board_id"],
                 "inspection_id": None, "identification_id": None}

        def emit(node, action, status="SUCCESS", **data):
            return self.emit(node, action, board, status=status, **known, **data)

        def failed(node, action, exc, **extra):
            emit(node, action, status="FAILED", output_data=error_output(exc, **extra))

        if identify:

            camera = self.physical_camera(board)

            # The board stops on the fixture and stays there for both
            # the overview sweep and the detailed scan.
            camera.prepare_scan(overshoot_mm=overshoot_mm)

            emit("camera", "scan_started",
                 input_data={"design_known": False},
                 output_data={"scan_stage": "overview", "identification_enabled": True})

            start = time.perf_counter()

            try:
                identification = self.identify(camera, self.capture_root / "overview")
            except Exception as exc:
                failed("camera", "pcb_identification_failed", exc)
                raise

            timings["identification_ms"] = round(
                (time.perf_counter() - start) * 1000, 2
            )

            known["identification_id"] = identification.get("identification_id")

            board_id = identification.get("board_id")

            if board_id is None:

                emit("camera", "pcb_identification_completed", status="HELD",
                     output_data=identification_output(identification, False))

                tray, timings["simulated_servo_ms"] = self.sort("REVIEW")

                emit("tray", "sorting_started", status="HELD",
                     input_data={"inspection_decision": None,
                                 "sort_reason": "UNIDENTIFIED",
                                 "servo_required": True},
                     output_data={"assigned_tray": tray, "servo_status": "ACTIVATED",
                                  "simulated_servo_ms": timings["simulated_servo_ms"]})

                timings["headless_wall_clock_ms"] = round(
                    (time.perf_counter() - cycle_start) * 1000, 2
                )

                report = self.save_unidentified_report(
                    board, identification, tray, timings, camera
                )

                emit("tray", "pcb_sorting_completed", status="HELD",
                     input_data={"assigned_tray": tray, "inspection_decision": None},
                     output_data={
                         "final_tray": tray, "confirmed_tray": None,
                         "sorting_verified": False,
                         "verification": "none: no backend inspection to confirm "
                                         "against; held for the operator",
                         "board_held": True,
                         "report_decision": report["actual_decision"],
                         "report_path": str(self.report_dir / f"{known['identification_id']}.json"),
                     })

                return report

            # Follow the registered design's plan, aimed at where the
            # overview measured the board.
            try:
                created = self.open_identified_inspection(identification, camera)
            except Exception as exc:
                failed("camera", "pcb_identification_failed", exc,
                       stage="opening the inspection")
                raise

            inspection_id = created["inspection_id"]
            known.update(board_id=board_id, inspection_id=inspection_id)

            emit("camera", "pcb_identification_completed",
                 output_data=identification_output(identification, True))

        else:

            camera = self.create_camera(board)

            board_id = board["board_id"]

            emit("camera", "scan_started",
                 input_data={"design_known": True,
                             "board_width_mm": board["width_mm"],
                             "board_height_mm": board["height_mm"],
                             "planned_regions": camera.plan.total_regions},
                 output_data={"scan_stage": "regions", "identification_enabled": False})

            inspection_id = self.create_inspection(board_id)
            known["inspection_id"] = inspection_id

        # Each inspection gets its own capture folder.
        capture_dir = self.capture_root / inspection_id

        start = time.perf_counter()

        try:
            captures = camera.capture_all(
                capture_dir,
                overshoot_mm=overshoot_mm,
                place=not identify
            )
        except Exception as exc:
            failed("camera", "scan_failed", exc)
            raise

        timings["capture_ms"] = round(
            (time.perf_counter() - start) * 1000, 2
        )

        emit("camera", "scan_completed",
             output_data={"captured_regions": len(captures),
                          "region_numbers": [c["region_no"] for c in captures],
                          "capture_dir": str(capture_dir)})

        try:

            start = time.perf_counter()

            self.upload_captures(
                inspection_id=inspection_id,
                board_id=board_id,
                captures=captures,
                capture_dir=capture_dir
            )

            timings["upload_ms"] = round(
                (time.perf_counter() - start) * 1000, 2
            )

            start = time.perf_counter()

            result = self.process_inspection(inspection_id)

        except Exception as exc:
            failed("camera", "inspection_failed", exc)
            raise

        timings["backend_wait_ms"] = round(
            (time.perf_counter() - start) * 1000, 2
        )

        emit("camera", "inspection_completed",
             input_data={"capture_count": len(captures)},
             output_data=inspection_output(result))

        decision = result["decision"]

        tray, timings["simulated_servo_ms"] = self.sort(decision)

        emit("tray", "sorting_started",
             input_data={"inspection_decision": decision, "sort_reason": decision,
                         "servo_required": decision != "PASS"},
             output_data={"assigned_tray": tray,
                          "servo_status": "ACTIVATED" if decision != "PASS" else "NOT_REQUIRED",
                          "simulated_servo_ms": timings["simulated_servo_ms"]})

        emit("tray", "sorting_confirmation_started",
             input_data={"assigned_tray": tray})

        try:
            sorting_response = self.confirm_sorting(inspection_id, tray)
        except Exception as exc:
            failed("tray", "sorting_confirmation_failed", exc)
            raise

        confirmation = confirmation_output(sorting_response, tray)

        emit("tray", "sorting_confirmation_completed",
             status="SUCCESS" if confirmation["matches_assigned_tray"] else "FAILED",
             input_data={"assigned_tray": tray},
             output_data=confirmation)

        if not confirmation["matches_assigned_tray"]:
            raise RuntimeError("Backend sorting confirmation mismatch")

        timings["headless_wall_clock_ms"] = round(
            (time.perf_counter() - cycle_start) * 1000, 2
        )

        report = self.save_report(
            board=board,
            result=result,
            tray=tray,
            timings=timings,
            scan={
                "overshoot_mm": camera.overshoot_mm,
                "aimed_offset_mm": camera.aimed_offset_mm,
                "skew_deg": camera.skew_deg,
                "capture_dir": str(capture_dir)
            },
            identification=identification
        )

        emit("tray", "pcb_sorting_completed",
             input_data={"assigned_tray": tray, "inspection_decision": decision},
             output_data={
                 "final_tray": tray,
                 "confirmed_tray": confirmation["confirmed_tray"],
                 "sorting_verified": True,
                 "verification": "backend sorting record",
                 "board_held": False,
                 "report_decision": report["actual_decision"],
                 "report_path": str(self.report_dir / f"{inspection_id}.json"),
             })

        return report

    def save_unidentified_report(self, board, identification, tray, timings, camera):
        """Report for a board that was not inspected (not identified)."""

        outcome = (identification.get("result") or {}).get("result") or identification["status"]

        report = {
            "sample_id": board["sample_id"],
            # Ground truth, kept for evaluation only.
            "board_id": board["board_id"],
            "inspection_id": None,
            "dataset": board["dataset"],
            "ground_truth": board,
            "expected_decision": board["expected_decision"],
            "actual_decision": "UNIDENTIFIED",
            "sorted_tray": tray,
            "model_version": None,
            "ai_defect_count": None,
            "cv_candidate_count": None,
            "review_reasons": [f"Identification {outcome}: held for the operator"],
            "scan": {
                "overshoot_mm": camera.overshoot_mm,
                "skew_deg": camera.skew_deg,
            },
            "timings": timings,
            "identification": identification,
            "backend_result": None
        }

        self.report_dir.mkdir(parents=True, exist_ok=True)

        report_path = self.report_dir / f"{identification['identification_id']}.json"

        with report_path.open("w", encoding="utf-8") as file:
            json.dump(report, file, indent=4)

        print(f"Not inspected ({outcome}); board sent to the {tray} tray for the operator")

        return report

    def close(self):

        self.api.close()
