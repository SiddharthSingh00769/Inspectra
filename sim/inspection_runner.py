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
from sim.api_client import InspectraAPI
from sim.camera import VirtualCamera
from sim.servo import ServoController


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

    def save_report(self, board, result, tray, timings, scan=None):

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
            "backend_result": result
        }

        self.report_dir.mkdir(parents=True, exist_ok=True)

        report_path = self.report_dir / f"{result['inspection_id']}.json"

        with report_path.open("w", encoding="utf-8") as file:
            json.dump(report, file, indent=4)

        print(f"Report saved: {report_path}")

        return report

    # ==========================================
    # HEADLESS INSPECTION CYCLE
    # Used by the batch runner
    # ==========================================

    def inspect_board(self, board, overshoot_mm=None):

        cycle_start = time.perf_counter()

        timings = {}

        camera = self.create_camera(board)

        inspection_id = self.create_inspection(board["board_id"])

        # Each inspection gets its own capture folder.
        capture_dir = self.capture_root / inspection_id

        start = time.perf_counter()

        captures = camera.capture_all(
            capture_dir,
            overshoot_mm=overshoot_mm
        )

        timings["capture_ms"] = round(
            (time.perf_counter() - start) * 1000, 2
        )

        start = time.perf_counter()

        self.upload_captures(
            inspection_id=inspection_id,
            board_id=board["board_id"],
            captures=captures,
            capture_dir=capture_dir
        )

        timings["upload_ms"] = round(
            (time.perf_counter() - start) * 1000, 2
        )

        start = time.perf_counter()

        result = self.process_inspection(inspection_id)

        timings["backend_wait_ms"] = round(
            (time.perf_counter() - start) * 1000, 2
        )

        # Simulate sorting
        servo = ServoController()

        servo.start(result["decision"])

        simulated_servo_time = 0.0

        dt = 0.01

        while not servo.completed:

            servo.update(dt)

            simulated_servo_time += dt

            if simulated_servo_time > 10.0:
                raise RuntimeError("Servo operation timed out")

        timings["simulated_servo_ms"] = round(
            simulated_servo_time * 1000, 2
        )

        sorting_response = self.confirm_sorting(inspection_id, servo.tray)

        if sorting_response["sorted_tray"] != servo.tray:
            raise RuntimeError("Backend sorting confirmation mismatch")

        timings["headless_wall_clock_ms"] = round(
            (time.perf_counter() - cycle_start) * 1000, 2
        )

        return self.save_report(
            board=board,
            result=result,
            tray=servo.tray,
            timings=timings,
            scan={
                "overshoot_mm": camera.overshoot_mm,
                "skew_deg": camera.skew_deg,
                "capture_dir": str(capture_dir)
            }
        )

    def close(self):

        self.api.close()
