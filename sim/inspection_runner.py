
import json
import math
import time
from pathlib import Path

import cv2

from sim.config import ROOT_DIR, OUTPUT_DIR
from sim.api_client import InspectraAPI
from sim.camera import VirtualCamera
from sim.board_builder import BoardBuilder
from sim.servo import ServoController


class InspectionRunner:

    def __init__(
        self,
        base_url="http://127.0.0.1:8000",
        board_id="SIM-PCB-001",
        golden_path=None,
        width_mm=53.0,
        height_mm=27.0
    ):

        self.api = InspectraAPI(base_url)

        self.board_id = board_id

        self.width_mm = width_mm
        self.height_mm = height_mm

        self.golden_path = Path(
            golden_path
            or ROOT_DIR / "data" / "golden_board.png"
        )

        self.output_dir = OUTPUT_DIR / "inspections"

        self.output_dir.mkdir(
            parents=True,
            exist_ok=True
        )

        self.scan_plan = None

    # ==========================================
    # VERIFY LOCAL AND BACKEND SCAN PLANS
    # ==========================================

    def verify_scan_plan(self, camera):

        if self.scan_plan is None:

            raise RuntimeError(
                "Retrieve backend scan plan first"
            )

        local_regions = camera.plan.regions

        remote_regions = self.scan_plan["regions"]

        if len(local_regions) != len(remote_regions):

            raise RuntimeError(
                "Local and backend region counts differ"
            )

        for local, remote in zip(
            local_regions,
            remote_regions
        ):

            if local.region_no != remote["region_no"]:

                raise RuntimeError(
                    "Region numbering mismatch"
                )

            if not math.isclose(
                local.x_mm,
                remote["x_mm"],
                abs_tol=0.001
            ):

                raise RuntimeError(
                    "Camera position mismatch"
                )

            if not math.isclose(
                local.width_mm,
                remote["width_mm"],
                abs_tol=0.001
            ):

                raise RuntimeError(
                    "Region width mismatch"
                )

        return True

    # ==========================================
    # REGISTER GOLDEN PCB
    # ==========================================

    def prepare_board(self):

        print("\nPREPARING GOLDEN PCB")

        self.api.health()

        registered = self.api.get_boards()

        existing = next(
            (
                board
                for board in registered["boards"]
                if board["board_id"] == self.board_id
            ),
            None
        )

        if existing is None:

            self.api.register_board(
                board_id=self.board_id,
                board_name="INSPECTRA Simulation PCB",
                width_mm=self.width_mm,
                height_mm=self.height_mm
            )

            print("PCB design registered")

        else:

            if not (
                math.isclose(
                    existing["width_mm"],
                    self.width_mm
                )
                and math.isclose(
                    existing["height_mm"],
                    self.height_mm
                )
            ):

                raise RuntimeError(
                    "Registered board dimensions differ"
                )

            print("PCB design already registered")

        self.scan_plan = self.api.get_scan_plan(
            self.board_id
        )

        reference_camera = VirtualCamera(
            image_path=self.golden_path,
            board_width_mm=self.width_mm,
            board_height_mm=self.height_mm
        )

        # Golden references must be clean
        # and captured at ideal positions.

        reference_camera.enable_effects = False

        reference_camera.enable_position_error = False

        reference_camera.prepare_scan()

        self.verify_scan_plan(reference_camera)

        reference_dir = OUTPUT_DIR / "references"

        reference_dir.mkdir(
            parents=True,
            exist_ok=True
        )

        for region in reference_camera.plan.regions:

            image, metadata = (
                reference_camera.capture_region(
                    region.region_no
                )
            )

            image_path = (
                reference_dir
                / f"region_{region.region_no:02d}.png"
            )

            if not cv2.imwrite(
                str(image_path),
                image
            ):

                raise IOError(
                    f"Cannot save {image_path}"
                )

            self.api.upload_reference(
                board_id=self.board_id,
                image_path=image_path,
                region_no=region.region_no,
                scan_x_mm=metadata["scan_x_mm"]
            )

            print(
                f"Golden reference "
                f"{region.region_no}/"
                f"{reference_camera.plan.total_regions}"
                f" uploaded"
            )

        print("Golden PCB ready")

        return self.scan_plan

    # ==========================================
    # CREATE CAMERA FOR A TEST PCB
    # ==========================================

    def create_camera(self, board):

        if board["board_id"] != self.board_id:

            raise ValueError(
                "Test PCB design does not match reference"
            )

        if not (
            math.isclose(
                board["width_mm"],
                self.width_mm
            )
            and math.isclose(
                board["height_mm"],
                self.height_mm
            )
        ):

            raise ValueError(
                "Test PCB dimensions do not match reference"
            )

        camera = VirtualCamera(
            image_path=board["image_path"],
            board_width_mm=board["width_mm"],
            board_height_mm=board["height_mm"]
        )

        self.verify_scan_plan(camera)

        return camera

    # ==========================================
    # CREATE INSPECTION RECORD
    # ==========================================

    def create_inspection(self):

        response = self.api.create_inspection(
            self.board_id
        )

        inspection_id = response["inspection_id"]

        print(
            f"\nInspection created: "
            f"{inspection_id}"
        )

        return inspection_id

    # ==========================================
    # UPLOAD CAPTURED REGIONS
    # ==========================================

    def upload_captures(
        self,
        inspection_id,
        captures,
        capture_dir
    ):

        capture_dir = Path(capture_dir)

        expected_regions = {
            region["region_no"]
            for region in self.scan_plan["regions"]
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

            image_path = (
                capture_dir / metadata["filename"]
            )

            response = self.api.upload_region(
                inspection_id=inspection_id,
                image_path=image_path,
                region_no=region_no,
                scan_x_mm=metadata["scan_x_mm"]
            )

            print(
                f"Uploaded region "
                f"{region_no} | "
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

        print(
            f"Decision: {result['decision']}"
        )

        print(
            f"Model: {result.get('model_version')}"
        )

        print(
            f"Detected defects: "
            f"{len(result.get('defects', []))}"
        )

        return result

    # ==========================================
    # CONFIRM SORTING
    # ==========================================

    def confirm_sorting(
        self,
        inspection_id,
        tray
    ):

        return self.api.record_sorted(
            inspection_id,
            tray
        )

    # ==========================================
    # SAVE FINAL INSPECTION REPORT
    # ==========================================

    def save_report(
        self,
        board,
        result,
        tray,
        timings
    ):

        report = {
            "sample_id": board["sample_id"],
            "board_id": self.board_id,
            "inspection_id": result["inspection_id"],
            "dataset": board["dataset"],
            "ground_truth": board,
            "expected_decision": (
                board["expected_decision"]
            ),
            "actual_decision": result["decision"],
            "sorted_tray": tray,
            "model_version": result.get("model_version"),
            "timings": timings,
            "backend_result": result
        }

        report_path = (
            self.output_dir
            / f"{result['inspection_id']}.json"
        )

        with report_path.open(
            "w",
            encoding="utf-8"
        ) as file:

            json.dump(
                report,
                file,
                indent=4
            )

        print(
            f"Report saved: {report_path}"
        )

        return report

    # ==========================================
    # HEADLESS INSPECTION CYCLE
    # Used by the batch runner
    # ==========================================

    def inspect_board(self, board):

        cycle_start = time.perf_counter()

        timings = {}

        camera = self.create_camera(board)

        inspection_id = self.create_inspection()

        # Capture all camera regions

        start = time.perf_counter()

        captures = camera.capture_all()

        timings["capture_ms"] = round(
            (time.perf_counter() - start) * 1000,
            2
        )

        # Upload captured images

        start = time.perf_counter()

        self.upload_captures(
            inspection_id=inspection_id,
            captures=captures,
            capture_dir=OUTPUT_DIR / "captures"
        )

        timings["upload_ms"] = round(
            (time.perf_counter() - start) * 1000,
            2
        )

        # Receive real backend decision

        start = time.perf_counter()

        result = self.process_inspection(
            inspection_id
        )

        timings["backend_wait_ms"] = round(
            (time.perf_counter() - start) * 1000,
            2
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

                raise RuntimeError(
                    "Servo operation timed out"
                )

        timings["simulated_servo_ms"] = round(
            simulated_servo_time * 1000,
            2
        )

        sorting_response = self.confirm_sorting(
            inspection_id,
            servo.tray
        )

        if sorting_response["sorted_tray"] != servo.tray:

            raise RuntimeError(
                "Backend sorting confirmation mismatch"
            )

        timings["headless_wall_clock_ms"] = round(
            (time.perf_counter() - cycle_start) * 1000,
            2
        )

        return self.save_report(
            board=board,
            result=result,
            tray=servo.tray,
            timings=timings
        )

    def close(self):

        self.api.close()


# ==========================================
# END-TO-END INTEGRATION TEST
# ==========================================

if __name__ == "__main__":

    runner = InspectionRunner()

    try:

        print("INSPECTRA END-TO-END TEST")
        print("=============================")

        runner.prepare_board()

        builder = BoardBuilder(seed=42)

        test_boards = [
            builder.build_board(
                sample_id="TEST-CLEAN",
                defective=False
            ),
            builder.build_board(
                sample_id="TEST-DEFECTIVE",
                defective=True,
                defect_count=2
            )
        ]

        for board in test_boards:

            print("\n=============================")

            print(
                f"Inspecting: {board['sample_id']}"
            )

            report = runner.inspect_board(board)

            print(
                f"Expected: "
                f"{report['expected_decision']}"
            )

            print(
                f"Actual: "
                f"{report['actual_decision']}"
            )

            print(
                f"Sorted tray: "
                f"{report['sorted_tray']}"
            )

            expected_tray = (
                "PASS"
                if report["actual_decision"] == "PASS"
                else "FAIL"
            )

            assert (
                report["sorted_tray"]
                == expected_tray
            )

            saved = runner.api.get_inspection(
                report["inspection_id"]
            )

            assert saved["status"] == "done"

            assert (
                saved["sorted_tray"]
                == expected_tray
            )

            assert saved["sorted_at"] is not None

        print("\n=============================")

        print("Backend statistics:")

        print(
            json.dumps(
                runner.api.get_stats(),
                indent=4
            )
        )

        print("\nEND-TO-END TEST PASSED!")

    finally:

        runner.close()
