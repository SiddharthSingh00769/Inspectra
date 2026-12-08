"""
Visual simulation of the inspection line, against the real backend.

    python -m sim visual --boards 5
    python -m sim visual --api http://<ec2-host>:8000
    python -m sim visual --headless       (no window; for checks)
    python -m sim visual --view 3d        (3D view in the dashboard:
                                           Simulator 3D page)

Each board arrives unidentified (default; --no-identify gives the
machine the design, as before). At the scan station the camera sweeps
it from the stopper until its far edge is seen, the backend identifies
it against the registered designs, and only a MATCH is scanned region
by region and inspected against that design's golden references. An
UNCERTAIN / UNKNOWN board is not inspected: it is held for the operator
and the servo puts it in the FAIL tray. Several designs are registered
(plus unregistered ones, --designs / --unknown-boards).

The belt carries at most conveyor.max_boards_on_belt boards (1 on the
MVP prototype: the next board is fed once the previous one is sorted).
It stops while a board is being scanned, while the servo rejects a
board, and when a board reaches the sorter before its decision has
arrived. A scanned board's backend inspection runs in the background
while it travels to the sorter.

Board positions are in belt millimetres; x is a board's left (trailing)
edge, so its leading edge is x + width.

Every run writes to one folder, sim/output/runs/<run_id>/: the four
node event CSVs (backend/event_logger), run.json (settings and
outcome), the boards, references, captures and inspection reports.
Events record what each node did and what the machine knew at the
time: with identification on, board_id stays blank until the backend
identified the board. See contracts/events.md.
"""

import argparse
import json
import os
import random
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional
from uuid import uuid4

import cv2

from backend.event_logger.event_schema import SCHEMA_VERSION, now_ist
from backend.event_logger.event_service import RunEvents
from sim.events import (
    confirmation_output,
    error_output,
    identification_output,
    inspection_output,
    pcb_input_data,
)
from sim.config import (
    OUTPUT_DIR,
    BELT_SPEED_MM_S,
    IR_SENSOR_MM,
    IR_TO_STOP_MM,
    OVERVIEW_MAX_ATTEMPTS,
    STOP_TO_REJECT_MM,
    BOARD_SPACING_MM,
    MAX_BOARDS_ON_BELT,
    MAX_POSITION_ERROR_MM,
    FOV_HEIGHT_MM,
)
from sim.scanner import ScanController
from sim.servo import ServoController
from sim.inspection_runner import InspectionRunner


WIDTH = 1200
HEIGHT = 700
FPS = 60

BG = (15, 23, 42)
PANEL = (30, 41, 59)
WHITE = (241, 245, 249)
MUTED = (148, 163, 184)
GREEN = (34, 197, 94)
RED = (239, 68, 68)
YELLOW = (234, 179, 8)
BLUE = (56, 189, 248)
VIOLET = (167, 139, 250)

# Screen pixels per belt millimetre, and where belt x = 0 is drawn.
SCALE = 2.0
ORIGIN_X = 40

# Belt positions (mm) of the IR sensor, the nominal stop of a board's
# leading edge at the scan station, and the sorter.
IR_MM = IR_SENSOR_MM
STOP_MM = IR_MM + IR_TO_STOP_MM
SORT_MM = STOP_MM + STOP_TO_REJECT_MM

# A passed board is done once it has run off the end of the belt.
EXIT_MM = SORT_MM + 120

BELT_Y = 270
BOARD_Y = 325


def screen_x(belt_mm):

    return ORIGIN_X + belt_mm * SCALE


@dataclass
class SimBoard:

    meta: dict
    x_mm: float = 0.0
    state: str = "TO_STATION"

    ir_triggered: bool = False
    overshoot_mm: float = 0.0
    stop_mm: Optional[float] = None

    # The design as the machine knows it: given up front without
    # identification, otherwise only once the backend identified the
    # board (None while unknown, and for a held board).
    board_id: Optional[str] = None

    scanner: Optional[ScanController] = None
    # The backend inspection (upload, run, wait for the decision).
    future: object = None

    # Identification (when the machine is not told the design).
    id_future: object = None
    identification: Optional[dict] = None
    inspection: Optional[dict] = None
    # Not identified: not inspected, held for the operator. Such a
    # board is routed like a REVIEW (the FAIL tray); it has no
    # inspection decision of its own.
    held: bool = False
    result: Optional[dict] = None
    decision: Optional[str] = None
    tray: Optional[str] = None

    # The backend's sorting confirmation.
    confirm_future: object = None
    confirmation: Optional[dict] = None

    surface: object = None
    timings: dict = field(default_factory=dict)
    stage_start: float = 0.0
    placed_at: float = 0.0
    scan_end: float = 0.0
    sorted_at: float = 0.0

    @property
    def sample_id(self):

        return self.meta["sample_id"]

    @property
    def identification_id(self):

        return (self.identification or {}).get("identification_id")

    @property
    def inspection_id(self):

        if self.inspection is not None:
            return self.inspection["inspection_id"]

        return (self.result or {}).get("inspection_id")

    @property
    def width_mm(self):

        return self.meta["width_mm"]

    @property
    def lead_mm(self):

        return self.x_mm + self.width_mm


class IntegratedSimulator:

    def __init__(self, boards, runner, seed=None, surfaces=True, hub=None,
                 identify=False, run_info=None):

        self.boards = boards
        self.runner = runner

        # True: boards arrive without their design (sweep, identify,
        # then inspect).
        self.identify = identify
        self.identified_count = 0
        self.held_count = 0
        self.rng = random.Random(seed)
        self.make_surfaces = surfaces

        # StateHub for the 3D view (sim/state_server.py), or None.
        self.hub = hub

        # Inspections of consecutive boards may overlap.
        self.executor = ThreadPoolExecutor(max_workers=2)

        # One folder per run, shared with the runner: events, reports,
        # references, captures. Its name is the run id.
        self.run_dir = Path(runner.output_dir)
        self.run_id = self.run_dir.name
        self.run_dir.mkdir(parents=True, exist_ok=True)

        self.events = RunEvents(
            self.run_id,
            self.run_dir,
            simulation=True,
            clock=lambda: self.clock_s,
        )

        self.servo = ServoController()

        self.on_belt = []
        self.next_index = 0

        self.clock_s = 0.0
        self.belt_running = False
        self.max_on_belt = 0

        self.state = "READY"
        self.paused = True
        self.error = ""

        self.preview = None
        self.last_decision = "-"
        self.last_tray = "-"

        self.pass_count = 0
        self.fail_count = 0
        self.review_count = 0
        self.completed = 0

        # Sorted boards, oldest first (for the 3D trays).
        self.sorted_history = []
        self.capture_count = 0

        self.run_record = {
            "run_id": self.run_id,
            "schema_version": SCHEMA_VERSION,
            "simulation": True,
            "identify": identify,
            "seed": seed,
            "boards": len(boards),
            **(run_info or {}),
            "started_at": now_ist(),
            "finished_at": None,
            "status": "RUNNING",
            "error": None,
            "results": None,
        }
        self.write_run_record()

        if identify:
            # Every registered design and its golden references are set
            # up once, before the run; unregistered designs never are.
            prepared = set()
            for meta in boards:
                if meta.get("registered", True) and meta["board_id"] not in prepared:
                    self.runner.prepare_design(meta)
                    prepared.add(meta["board_id"])
            print(f"\nRegistered designs: {', '.join(sorted(prepared))}")

    # ======================================
    # HELPERS
    # ======================================

    def surface_for(self, meta):

        if not self.make_surfaces:
            return None

        image = cv2.imread(str(meta["image_path"]))

        if image is None:
            raise IOError(f"Cannot load {meta['image_path']}")

        image = cv2.resize(
            image,
            (
                max(1, round(meta["width_mm"] * SCALE)),
                max(1, round(meta["height_mm"] * SCALE))
            ),
            interpolation=cv2.INTER_AREA
        )

        return self.cv_surface(image)

    @staticmethod
    def cv_surface(image):

        import pygame

        rgb = cv2.cvtColor(image, cv2.COLOR_BGR2RGB)

        return pygame.surfarray.make_surface(rgb.swapaxes(0, 1))

    def stage(self, board, name):

        board.timings[name] = round(
            (self.clock_s - board.stage_start) * 1000, 2
        )

        board.stage_start = self.clock_s

    def station_board(self):

        return next(
            (b for b in self.on_belt if b.state == "SCANNING"),
            None
        )

    # ======================================
    # EVENTS
    # ======================================

    def emit(self, node, action, board, input_data=None, output_data=None,
             status="SUCCESS"):
        """One node event about one board, with every id known so far."""

        return self.events.emit(
            node,
            action,
            sample_id=board.sample_id,
            board_id=board.board_id,
            inspection_id=board.inspection_id,
            identification_id=board.identification_id,
            input_data=input_data,
            output_data=output_data,
            status=status,
        )

    def result_of(self, future, board, node, action, input_data=None):
        """
        A finished background job's result. If the job failed, the
        failure is recorded as a FAILED event before the error stops
        the run, so no lifecycle ends without its reason.
        """

        try:
            return future.result()
        except Exception as exc:
            self.emit(node, action, board, input_data=input_data,
                      output_data=error_output(exc), status="FAILED")
            raise

    def write_run_record(self):
        """run.json: the run's settings, then its outcome."""

        path = self.run_dir / "run.json"
        temporary = path.with_suffix(".json.tmp")
        temporary.write_text(json.dumps(self.run_record, indent=2), encoding="utf-8")
        os.replace(temporary, path)

    def end_run(self, status, error=None):

        self.run_record.update({
            "finished_at": now_ist(),
            "status": status,
            "error": error,
            "simulated_s": round(self.clock_s, 3),
            "results": {
                "completed": self.completed,
                "pass_tray": self.pass_count,
                "fail_tray": self.fail_count,
                "review": self.review_count,
                "identified": self.identified_count,
                "held": self.held_count,
                "max_on_belt": self.max_on_belt,
            },
        })
        self.write_run_record()

    # ======================================
    # FEEDING
    # ======================================

    def feed_next_board(self):
        """Puts the next board on the belt once there is room."""

        if self.next_index >= len(self.boards):
            return

        if len(self.on_belt) >= MAX_BOARDS_ON_BELT:
            return

        if self.on_belt:

            upstream = min(self.on_belt, key=lambda b: b.x_mm)

            if upstream.x_mm < BOARD_SPACING_MM:
                return

        meta = self.boards[self.next_index]

        self.next_index += 1

        # Register the design and its references before it arrives
        # (with identification, all designs were registered up front).
        if not self.identify:
            self.runner.prepare_design(meta)

        board = SimBoard(
            meta=meta,
            x_mm=-meta["width_mm"],
            # Without identification the machine is told the design.
            board_id=None if self.identify else meta["board_id"],
            surface=self.surface_for(meta),
            stage_start=self.clock_s,
            placed_at=self.clock_s
        )

        self.on_belt.append(board)

        # The PCB input record, including its source design (ground
        # truth the machine does not see when it identifies boards).
        input_data, output_data = pcb_input_data(meta, self.identify)

        self.events.emit(
            "pcb_input",
            "pcb_received",
            sample_id=meta["sample_id"],
            board_id=meta["board_id"],
            input_data=input_data,
            output_data=output_data,
        )

        self.emit(
            "conveyor",
            "board_loaded",
            board,
            output_data={
                "position_mm": round(board.x_mm, 3),
                "board_state": board.state,
                "belt_boards": len(self.on_belt),
            },
        )

        if self.hub is not None:
            self.hub.add_board(meta["sample_id"], meta["image_path"])

        self.max_on_belt = max(self.max_on_belt, len(self.on_belt))

    # ======================================
    # BELT
    # ======================================

    def belt_step(self, dt):
        """
        How far the belt may move this tick. It stands still during a
        scan and a reject; otherwise a board must stop exactly at its
        scan stop, and at the sorter until its decision is known (and
        for a reject).
        """

        if self.servo.busy or self.station_board() is not None:
            return 0.0

        step = BELT_SPEED_MM_S * dt

        for board in self.on_belt:

            if board.state == "TO_STATION" and board.stop_mm is not None:
                step = min(step, max(0.0, board.stop_mm - board.lead_mm))

            if board.state in ("TO_SORTER", "AT_SORTER"):
                if board.decision != "PASS":
                    step = min(step, max(0.0, SORT_MM - board.lead_mm))

        return step

    def move_belt(self, step):

        for board in self.on_belt:

            if board.state in ("REJECTING", "REJECTED", "CONFIRMING"):
                continue

            before = board.lead_mm
            board.x_mm += step

            # IR sensor: the stop is planned when the leading edge passes
            # it; the belt then overshoots by 0..max mm.
            if (
                not board.ir_triggered
                and before < IR_MM <= board.lead_mm
            ):
                board.ir_triggered = True
                board.overshoot_mm = self.rng.uniform(
                    0.0, MAX_POSITION_ERROR_MM
                )
                board.stop_mm = STOP_MM + board.overshoot_mm

                # overshoot_mm is the simulated stopping error (a real
                # conveyor would not know it).
                self.emit(
                    "conveyor",
                    "ir_sensor_triggered",
                    board,
                    input_data={
                        "sensor_position_mm": IR_MM,
                        "previous_position_mm": round(before, 3),
                        "current_position_mm": round(board.lead_mm, 3),
                    },
                    output_data={
                        "sensor_detected": True,
                        "nominal_stop_position_mm": round(STOP_MM, 3),
                        "simulated_overshoot_mm": round(board.overshoot_mm, 3),
                        "target_stop_position_mm": round(board.stop_mm, 3),
                    },
                )

    # ======================================
    # BOARD STAGES
    # ======================================

    def begin_scan(self, board):

        self.stage(board, "feed_ms")

        self.emit(
            "conveyor",
            "conveyor_stopped_for_inspection",
            board,
            input_data={
                "target_stop_position_mm": round(board.stop_mm, 3),
            },
            output_data={
                "actual_position_mm": round(board.lead_mm, 3),
                "simulated_overshoot_mm": round(board.overshoot_mm, 3),
                "board_state": "AT_STATION",
            },
        )

        if self.identify:

            # Only the board itself is on the fixture: nothing about its
            # design goes to the sweep or the identification.
            camera = self.runner.physical_camera(board.meta)

            board.scanner = ScanController(
                camera,
                self.run_dir / board.meta["sample_id"] / "captures"
            )

            board.scanner.start_overview(
                self.runner.overview_scanner(),
                overshoot_mm=board.overshoot_mm
            )

        else:

            camera = self.runner.create_camera(board.meta)

            board.scanner = ScanController(
                camera,
                self.run_dir / board.meta["sample_id"] / "captures"
            )

            # The camera sees the board shifted by this board's overshoot.
            board.scanner.start(overshoot_mm=board.overshoot_mm)

        board.state = "SCANNING"

        if self.identify:
            # The camera knows nothing about the board yet: it sweeps.
            scan_input = {
                "board_position_mm": round(board.lead_mm, 3),
                "design_known": False,
            }
            stage = "overview"
        else:
            plan = board.scanner.camera.plan
            scan_input = {
                "board_position_mm": round(board.lead_mm, 3),
                "design_known": True,
                "board_width_mm": board.meta["width_mm"],
                "board_height_mm": board.meta["height_mm"],
                "planned_regions": plan.total_regions,
            }
            stage = "regions"

        self.emit(
            "camera",
            "scan_started",
            board,
            input_data=scan_input,
            output_data={
                "scan_stage": stage,
                "camera_state": "SCANNING",
                "identification_enabled": self.identify,
            },
        )

    def identification_job(self, board):
        """Backend identification of the swept frames; opens the
        inspection if the board was identified (MATCH)."""

        # A failed sweep is still sent, with its status, so the backend
        # records why this board was not identified; the backend refuses
        # to identify it (and so does the runner).
        identification = self.runner.send_identification(
            board.scanner.sweep.frames,
            self.run_dir / board.meta["sample_id"] / "overview",
            sweep=board.scanner.sweep.result,
        )

        created = self.runner.open_identified_inspection(
            identification, board.scanner.camera
        )

        return identification, created

    def update_identification(self, board):
        """At the station: send the sweep, then act on the answer."""

        scanner = board.scanner

        if scanner.state == "OVERVIEW_COMPLETE":

            self.stage(board, "overview_ms")

            sweep = scanner.sweep.result
            self.emit(
                "camera",
                "overview_completed",
                board,
                output_data={
                    "overview_frames": len(scanner.sweep.frames),
                    "frame_positions_mm": [
                        round(frame.camera_x_mm, 3) for frame in scanner.sweep.frames
                    ],
                    "sweep_status": getattr(sweep, "status", None),
                    "sweep_reason": getattr(sweep, "reason", None),
                    "attempt": scanner.overview_attempt,
                },
                status="SUCCESS" if sweep.complete else "FAILED",
            )

            if not sweep.complete and scanner.overview_attempt < OVERVIEW_MAX_ATTEMPTS:
                # One automatic retry (overview.max_attempts), never more.
                self.emit(
                    "camera",
                    "overview_retry",
                    board,
                    input_data={
                        "failed_attempt": scanner.overview_attempt,
                        "max_attempts": OVERVIEW_MAX_ATTEMPTS,
                    },
                    output_data={
                        "sweep_status": sweep.status,
                        "sweep_reason": sweep.reason,
                        "next_attempt": scanner.overview_attempt + 1,
                    },
                    status="FAILED",
                )
                scanner.retry_overview()
                return

            board.id_future = self.executor.submit(self.identification_job, board)
            scanner.state = "IDENTIFYING"

        elif scanner.state == "IDENTIFYING" and board.id_future.done():

            future, board.id_future = board.id_future, None
            board.identification, board.inspection = self.result_of(
                future, board, "camera", "pcb_identification_failed",
                input_data={"overview_frames": len(scanner.sweep.frames)},
            )
            self.stage(board, "identification_ms")

            identification = board.identification
            outcome = identification.get("result") or {}
            identified = board.inspection is not None

            if identified:
                # From here on the machine knows the design.
                board.board_id = board.inspection["board_id"]

            self.emit(
                "camera",
                "pcb_identification_completed",
                board,
                input_data={
                    "overview_frames": len(scanner.sweep.frames),
                },
                output_data=identification_output(identification, identified),
                status="SUCCESS" if identified else "HELD",
            )

            if identified:

                self.identified_count += 1
                scanner.start_regions()

            else:

                # Fail safe: no inspection against a guessed golden
                # reference. The board leaves the station for the FAIL
                # tray (routed like a REVIEW); an operator takes it
                # from there.
                result = outcome.get("result") or identification.get("status")
                sweep = identification.get("sweep") or {}
                if sweep.get("status") not in (None, "complete"):
                    reason = (
                        f"overview sweep {sweep['status']} after "
                        f"{sweep.get('attempts') or scanner.overview_attempt} attempt(s): "
                        f"{sweep.get('reason')}; held for the operator"
                    )
                else:
                    reason = "not identified: held for the operator"
                board.held = True
                board.decision = "REVIEW"
                scanner.state = "NOT_IDENTIFIED"
                self.held_count += 1
                self.last_decision = f"{board.meta['sample_id']}: {result} (held)"
                board.scan_end = self.clock_s
                board.state = "TO_SORTER"

                self.emit(
                    "conveyor",
                    "board_released_from_station",
                    board,
                    output_data={
                        "position_mm": round(board.lead_mm, 3),
                        "board_state": board.state,
                        "reason": reason,
                        "overview_attempts": scanner.overview_attempt,
                    },
                    status="HELD",
                )

    def inspection_job(self, board, board_id, captures, capture_dir, inspection_id=None):
        """Background: open (if needed), upload and run the inspection."""

        if inspection_id is None:
            inspection_id = self.runner.create_inspection(board_id)
            # Known from now on, also if a later step fails.
            board.inspection = {"inspection_id": inspection_id, "board_id": board_id}

        self.runner.upload_captures(
            inspection_id, board_id, captures, capture_dir
        )

        return self.runner.process_inspection(inspection_id)

    def end_scan(self, board):

        self.stage(board, "scan_ms")

        board.scan_end = self.clock_s

        captures = list(board.scanner.results)

        if board.inspection is not None:
            # Identified: the inspection is already open, for the
            # identified design (never the board's source).
            args = (
                board,
                board.inspection["board_id"],
                captures,
                board.scanner.capture_dir,
                board.inspection["inspection_id"]
            )
        else:
            args = (
                board,
                board.board_id,
                captures,
                board.scanner.capture_dir
            )

        self.emit(
            "camera",
            "scan_completed",
            board,
            output_data={
                "captured_regions": len(captures),
                "region_numbers": [capture["region_no"] for capture in captures],
                "capture_dir": str(board.scanner.capture_dir),
            },
        )

        board.future = self.executor.submit(self.inspection_job, *args)

        board.state = "TO_SORTER"

        self.emit(
            "conveyor",
            "board_released_from_station",
            board,
            output_data={
                "position_mm": round(board.lead_mm, 3),
                "board_state": board.state,
                "reason": "scan complete; inspection runs while the board travels",
            },
        )

    def collect_result(self, board):

        if board.decision is not None or board.future is None:
            return

        if not board.future.done():
            return

        future, board.future = board.future, None

        board.result = self.result_of(
            future, board, "camera", "inspection_failed",
            input_data={"capture_count": len(board.scanner.results)},
        )
        board.decision = board.result["decision"]

        result = board.result

        # The decision is the backend's, as returned (never the board's
        # ground truth).
        self.emit(
            "camera",
            "inspection_completed",
            board,
            input_data={
                "capture_count": len(board.scanner.results),
            },
            output_data=inspection_output(result),
        )

        # From end of scan to decision, while the board travels.
        board.timings["inspection_ms"] = round(
            (self.clock_s - board.scan_end) * 1000, 2
        )

        self.last_decision = f"{board.meta['sample_id']}: {board.decision}"

    def at_sorter(self, board):

        self.stage(board, "transit_ms")

        self.emit(
            "conveyor",
            "board_at_sorter",
            board,
            output_data={
                "position_mm": round(board.lead_mm, 3),
                "sorter_position_mm": round(SORT_MM, 3),
            },
        )

        reject = board.decision != "PASS"

        if reject:
            self.servo.reset()
            self.servo.start(board.decision)
            board.tray = "FAIL"
            board.state = "REJECTING"
        else:
            # Passes straight through, confirmed while it runs off the
            # belt.
            board.tray = "PASS"
            board.state = "PASS_EXIT"

        self.emit(
            "tray",
            "sorting_started",
            board,
            input_data={
                # A held board was never inspected: it has no decision.
                "inspection_decision": None if board.held else board.decision,
                "sort_reason": "UNIDENTIFIED" if board.held else board.decision,
                "servo_required": reject,
            },
            output_data={
                "assigned_tray": board.tray,
                "board_state": board.state,
                "servo_status": "ACTIVATED" if reject else "NOT_REQUIRED",
            },
            status="HELD" if board.held else "SUCCESS",
        )

        if not reject:
            self.confirm(board)

    def confirm(self, board):
        """Asks the backend to record the tray (inspected boards only)."""

        self.stage(board, "sorting_ms")

        board.sorted_at = self.clock_s

        board.confirm_future = self.executor.submit(
            self.runner.confirm_sorting,
            board.inspection_id,
            board.tray
        )

        if board.state != "PASS_EXIT":
            board.state = "CONFIRMING"

        self.emit(
            "tray",
            "sorting_confirmation_started",
            board,
            input_data={"assigned_tray": board.tray},
            output_data={"board_state": board.state},
        )

    def complete_confirmation(self, board):
        """The backend's sorting record must name the assigned tray."""

        future, board.confirm_future = board.confirm_future, None

        response = self.result_of(
            future, board, "tray", "sorting_confirmation_failed",
            input_data={"assigned_tray": board.tray},
        )

        output = confirmation_output(response, board.tray)
        confirmed = output["confirmed_tray"]
        matches = output["matches_assigned_tray"]

        self.emit(
            "tray",
            "sorting_confirmation_completed",
            board,
            input_data={"assigned_tray": board.tray},
            output_data=output,
            status="SUCCESS" if matches else "FAILED",
        )

        if not matches:
            raise RuntimeError(
                f"Sorting confirmation mismatch for {board.sample_id}: "
                f"assigned {board.tray}, backend recorded {confirmed}"
            )

        board.confirmation = response

    def finish(self, board):

        board.timings["cycle_ms"] = round(
            (board.sorted_at - board.placed_at) * 1000, 2
        )

        if board.held:
            report = self.runner.save_unidentified_report(
                board.meta,
                board.identification,
                board.tray,
                board.timings,
                board.scanner.camera
            )
            report_name = board.identification_id
        else:
            report = self.runner.save_report(
                board.meta,
                board.result,
                board.tray,
                board.timings,
                scan={
                    "overshoot_mm": board.overshoot_mm,
                    "capture_dir": str(board.scanner.capture_dir)
                },
                identification=board.identification
            )
            report_name = board.inspection_id

        # Final record, once the tray is verified and the report saved.
        self.emit(
            "tray",
            "pcb_sorting_completed",
            board,
            input_data={
                "assigned_tray": board.tray,
                "inspection_decision": None if board.held else board.decision,
            },
            output_data={
                "final_tray": board.tray,
                "confirmed_tray": (
                    None if board.held else board.confirmation["sorted_tray"]
                ),
                "sorting_verified": not board.held,
                "verification": (
                    "none: no backend inspection to confirm against; "
                    "held for the operator"
                    if board.held else "backend sorting record"
                ),
                "board_held": board.held,
                "report_decision": report["actual_decision"],
                "report_path": str(self.runner.report_dir / f"{report_name}.json"),
                "cycle_ms": board.timings["cycle_ms"],
            },
            status="HELD" if board.held else "SUCCESS",
        )

        if board.tray == "PASS":
            self.pass_count += 1
        else:
            self.fail_count += 1

        if board.decision == "REVIEW" and not board.held:
            self.review_count += 1

        self.last_tray = f"{board.meta['sample_id']}: {board.tray}"

        self.sorted_history.append({
            "sample_id": board.meta["sample_id"],
            "tray": board.tray,
            "decision": board.decision,
            "held": board.held,
            "identified_as": self.identified_as(board),
            "inspection_id": None if board.held else board.inspection_id,
            "image_url": f"/boards/{board.meta['sample_id']}.png",
            "width_mm": board.width_mm,
            "height_mm": board.meta["height_mm"]
        })

        self.completed += 1

        self.on_belt.remove(board)

        if self.completed == len(self.boards):

            self.state = "COMPLETE"
            self.paused = True
            self.end_run("COMPLETE")

            print("\nALL PCBs COMPLETED")
            print(f"PASS tray: {self.pass_count}")
            print(f"FAIL tray: {self.fail_count}")
            print(f"REVIEW: {self.review_count}")
            if self.identify:
                print(f"Identified: {self.identified_count}")
                print(f"Held (not identified): {self.held_count}")
            print(f"Most boards on the belt at once: {self.max_on_belt}")
            print(
                f"Throughput: "
                f"{self.completed / (self.clock_s / 60):.1f} boards/min "
                f"({self.clock_s:.1f} s simulated)"
            )
            print(f"Run folder: {self.run_dir}")

    # ======================================
    # MAIN UPDATE
    # ======================================

    def update(self, dt):

        if self.paused or self.state in ("COMPLETE", "ERROR"):
            return

        try:

            self.update_machine(dt)

        except Exception as exc:

            self.error = str(exc)
            self.state = "ERROR"
            self.paused = True
            self.end_run("ERROR", self.error)

            print(f"\nSIMULATOR ERROR: {exc}")

    def update_machine(self, dt):

        self.state = "RUNNING"
        self.clock_s += dt

        self.feed_next_board()

        for board in self.on_belt:
            self.collect_result(board)

        step = self.belt_step(dt)
        self.belt_running = step > 0
        self.move_belt(step)

        self.servo.update(dt)

        # Scan station: one board at a time.
        scanning = self.station_board()

        if scanning is not None:

            scanner = scanning.scanner
            before = scanner.captured_regions + len(scanner.overview_frames)

            try:
                scanner.update(dt)
            except Exception as exc:
                self.emit("camera", "scan_failed", scanning,
                          output_data=error_output(exc, scanner_state=scanner.state),
                          status="FAILED")
                raise

            if self.identify:
                self.update_identification(scanning)

            if scanner.captured_regions + len(scanner.overview_frames) != before:

                self.capture_count += 1

                if self.make_surfaces:
                    self.preview = self.cv_surface(
                        scanning.scanner.latest_image
                    )

                if self.hub is not None:
                    self.hub.set_preview(scanning.scanner.latest_image)

            if scanner.state == "SCAN_COMPLETE":
                self.end_scan(scanning)

        for board in list(self.on_belt):

            if (
                board.state == "TO_STATION"
                and board.stop_mm is not None
                and board.lead_mm >= board.stop_mm - 1e-6
                and self.station_board() is None
            ):
                self.begin_scan(board)

            elif (
                board.state == "TO_SORTER"
                and board.lead_mm >= SORT_MM - 1e-6
            ):
                board.state = "AT_SORTER"

            if board.state == "AT_SORTER" and board.decision is not None:
                self.at_sorter(board)

            elif board.state == "PASS_EXIT":

                if board.confirm_future is not None and board.confirm_future.done():
                    self.complete_confirmation(board)

                if board.confirmation is not None and board.x_mm >= EXIT_MM:
                    self.finish(board)

            elif board.state == "REJECTING" and self.servo.board_rejected:

                board.state = "REJECTED"

                self.emit(
                    "tray",
                    "servo_extended",
                    board,
                    output_data={"board_pushed_to": board.tray,
                                 "servo_state": self.servo.state},
                    status="HELD" if board.held else "SUCCESS",
                )

            elif board.state == "REJECTED" and self.servo.completed:

                self.servo.reset()

                self.emit(
                    "tray",
                    "servo_returned",
                    board,
                    output_data={"servo_state": self.servo.state},
                    status="HELD" if board.held else "SUCCESS",
                )

                if board.held:
                    # Nothing to confirm with the backend: no inspection.
                    self.stage(board, "sorting_ms")
                    board.sorted_at = self.clock_s
                    self.finish(board)
                else:
                    self.confirm(board)

            elif (
                board.state == "CONFIRMING"
                and board.confirm_future is not None
                and board.confirm_future.done()
            ):
                self.complete_confirmation(board)
                self.finish(board)

    # ======================================
    # SNAPSHOT FOR THE 3D VIEW
    # ======================================

    @staticmethod
    def identified_as(board):
        identification = board.identification or {}
        return identification.get("board_id")

    @staticmethod
    def identification_summary(board):
        """What the station knows about the board's identity."""

        scanner = board.scanner

        if board.identification is None:
            if scanner is None or scanner.stage != "overview":
                return None
            return {
                "status": "sweeping" if scanner.state.startswith("OVERVIEW_M")
                or scanner.state == "OVERVIEW_CAPTURING" else "identifying",
                "result": None, "board_id": None, "confidence": None,
                "width_mm": None, "height_mm": None, "reasons": [],
                "identification_id": None,
            }

        identification = board.identification
        result = identification.get("result") or {}
        boundary = (identification.get("overview") or {}).get("boundary") or {}

        return {
            "status": "done" if identification.get("status") == "done" else "failed",
            "result": result.get("result"),
            "board_id": identification.get("board_id"),
            "confidence": result.get("confidence"),
            "width_mm": boundary.get("width_mm"),
            "height_mm": boundary.get("height_mm"),
            "reasons": result.get("reasons") or [],
            "identification_id": identification.get("identification_id"),
        }

    def snapshot(self):
        """Everything the 3D view draws, in belt millimetres."""

        boards = []

        for board in self.on_belt:

            item = {
                "sample_id": board.meta["sample_id"],
                "board_id": board.meta["board_id"],
                "x_mm": round(board.x_mm, 3),
                "width_mm": board.width_mm,
                "height_mm": board.meta["height_mm"],
                "state": board.state,
                "decision": board.decision,
                "tray": board.tray,
                "inspecting": board.future is not None
                and board.state in ("TO_SORTER", "AT_SORTER"),
                "overshoot_mm": round(board.overshoot_mm, 3),
                "inspection_id": (
                    board.result["inspection_id"] if board.result
                    else (board.inspection or {}).get("inspection_id")
                ),
                "held": board.held,
                "identification": self.identification_summary(board),
                "image_url": f"/boards/{board.meta['sample_id']}.png",
                "camera": None
            }

            if board.state == "SCANNING":

                scanner = board.scanner
                overview = scanner.stage == "overview"

                item["camera"] = {
                    # Camera window's left edge, in board mm.
                    "x_mm": round(scanner.camera_x_mm, 3),
                    "fov_width_mm": (
                        scanner.camera.camera.fov_width_mm if overview
                        else scanner.camera.plan.regions[0].width_mm
                    ),
                    # "overview": identification sweep; "inspection":
                    # region scan of the identified design.
                    "stage": scanner.stage,
                    "phase": scanner.state,
                    "captured": scanner.captured_regions,
                    "total": None if overview else scanner.total_regions,
                    "overview_frames": scanner.overview_frames,
                    "regions": [
                        {
                            "region_no": r["region_no"],
                            "x_mm": r["scan_x_mm"],
                            "width_mm": r["width_mm"]
                        }
                        for r in scanner.results
                    ]
                }

            boards.append(item)

        return {
            "connected": True,
            "ready": True,
            "backend": self.runner.api.base_url,
            "layout": {
                "ir_mm": IR_MM,
                "stop_mm": STOP_MM,
                "sort_mm": SORT_MM,
                "exit_mm": EXIT_MM,
                "belt_speed_mm_s": BELT_SPEED_MM_S,
                "fov_height_mm": FOV_HEIGHT_MM,
                "max_position_error_mm": MAX_POSITION_ERROR_MM,
                "max_boards_on_belt": MAX_BOARDS_ON_BELT
            },
            "clock_s": round(self.clock_s, 3),
            "state": self.state,
            "paused": self.paused,
            "error": self.error,
            "belt_running": self.belt_running,
            "servo": {
                "state": self.servo.state,
                "extension": round(self.servo.extension, 4)
            },
            "total_boards": len(self.boards),
            "fed": self.next_index,
            "completed": self.completed,
            "pass_count": self.pass_count,
            "fail_count": self.fail_count,
            "review_count": self.review_count,
            "identify": self.identify,
            "identified_count": self.identified_count,
            "held_count": self.held_count,
            "capture_count": self.capture_count,
            "last_decision": self.last_decision,
            "last_tray": self.last_tray,
            "boards": boards,
            "sorted": self.sorted_history[-40:]
        }

    def toggle_pause(self):

        if self.state not in ("COMPLETE", "ERROR"):
            self.paused = not self.paused

    def close(self):

        self.executor.shutdown(wait=True)

        if self.run_record["status"] == "RUNNING":
            # Closed before the last board (window closed, Ctrl+C).
            self.end_run("STOPPED")

        self.runner.close()


# ==========================================
# DRAWING
# ==========================================

def draw_text(screen, font, value, x, y, color=WHITE):

    screen.blit(font.render(str(value), True, color), (int(x), int(y)))


def board_label(sim, board):
    """Decision, or what the station knows about the board's design."""

    if board.held:
        return "HELD (not identified)"

    if board.decision:
        identified = sim.identified_as(board)
        return f"{board.decision}" + (f" [{identified}]" if identified else "")

    summary = sim.identification_summary(board)

    if summary is None:
        return ""

    if summary["result"] == "MATCH":
        return f"= {summary['board_id']}"

    return "identifying..." if summary["status"] == "identifying" else "unknown design"


def station_phase(board):
    scanner = board.scanner

    if scanner.stage == "overview":
        if scanner.state in ("OVERVIEW_COMPLETE", "IDENTIFYING"):
            return f"identifying ({len(scanner.overview_frames)} overview frames)"
        return f"overview sweep, frame {len(scanner.overview_frames) + 1}"

    return f"region {scanner.captured_regions}/{scanner.total_regions}"


def draw_ui(screen, sim, fonts):

    import pygame

    small, normal, large = fonts

    screen.fill(BG)

    draw_text(screen, large, "INSPECTRA | Intelligent PCB Inspection", 30, 18)
    draw_text(
        screen, small,
        f"M1 Simulation - Backend {sim.runner.api.base_url}",
        32, 58, MUTED
    )

    cards = [
        ("PROCESSED", f"{sim.completed}/{len(sim.boards)}", BLUE),
        ("PASS TRAY", sim.pass_count, GREEN),
        ("FAIL TRAY", sim.fail_count, RED),
        ("REVIEW", sim.review_count, YELLOW)
    ]

    for i, (label, value, color) in enumerate(cards):

        x = 30 + i * 290
        pygame.draw.rect(screen, PANEL, (x, 92, 270, 82), border_radius=8)
        draw_text(screen, small, label, x + 15, 103, MUTED)
        draw_text(screen, large, value, x + 15, 125, color)

    draw_text(
        screen, normal,
        f"STATE: {sim.state}  |  BELT: "
        f"{'MOVING' if sim.belt_running else 'STOPPED'}  |  "
        f"t = {sim.clock_s:.1f} s",
        30, 194, BLUE
    )
    draw_text(
        screen, normal,
        "PAUSED" if sim.paused else "RUNNING",
        1060, 194,
        YELLOW if sim.paused else GREEN
    )

    # Belt
    pygame.draw.rect(screen, PANEL, (30, BELT_Y, 1140, 165), border_radius=8)

    for x in range(45, 1170, 30):
        pygame.draw.line(
            screen, (51, 65, 85), (x, BELT_Y + 5), (x, BELT_Y + 160), 2
        )

    # IR sensor
    ir_blocked = any(b.x_mm <= IR_MM <= b.lead_mm for b in sim.on_belt)
    ir_x = int(screen_x(IR_MM))
    pygame.draw.line(
        screen, RED if ir_blocked else GREEN,
        (ir_x, BELT_Y), (ir_x, BELT_Y + 165), 2
    )
    draw_text(screen, small, "IR", ir_x - 8, 250)

    # Inspection area: where a board sits while it is scanned, between
    # the IR sensor and the stop
    area = pygame.Surface((int(70 * SCALE), 165), pygame.SRCALPHA)
    area.fill((56, 189, 248, 28))
    screen.blit(area, (int(screen_x(STOP_MM - 65)), BELT_Y))
    draw_text(screen, small, "INSPECTION AREA", screen_x(STOP_MM - 62), 440, BLUE)

    # Scan station: nominal stop of a board's leading edge
    stop_x = int(screen_x(STOP_MM))
    pygame.draw.line(screen, BLUE, (stop_x, BELT_Y), (stop_x, BELT_Y + 165), 2)
    draw_text(screen, small, "SCAN STOP", stop_x - 40, 232)

    # Sorter
    sort_x = screen_x(SORT_MM)
    pygame.draw.rect(
        screen, YELLOW, (int(sort_x - 20), 277, 35, 30), border_radius=4
    )
    extension = int(125 * sim.servo.extension)
    pygame.draw.rect(
        screen, YELLOW, (int(sort_x - 8), 307, 12, 12 + extension)
    )
    draw_text(screen, small, "SERVO", sort_x - 25, 250, YELLOW)
    pygame.draw.rect(
        screen, RED, (int(sort_x - 90), 440, 140, 75), 2, border_radius=6
    )
    draw_text(screen, small, "FAIL TRAY", sort_x - 60, 520, RED)

    # Boards
    for board in sim.on_belt:

        if board.state == "CONFIRMING" and board.tray == "FAIL":
            continue

        x = screen_x(board.x_mm)
        y = BOARD_Y

        if board.state == "REJECTING":
            y += int(125 * sim.servo.extension)
        elif board.state == "REJECTED":
            y += 125

        w = round(board.width_mm * SCALE)
        h = round(board.meta["height_mm"] * SCALE)

        if board.surface is not None:
            screen.blit(board.surface, (int(x), int(y)))

        colour = {
            "PASS": GREEN, "FAIL": RED, "REVIEW": YELLOW
        }.get(board.decision, BLUE)

        pygame.draw.rect(screen, colour, (int(x), int(y), w, h), 2)
        draw_text(
            screen, small,
            f"{board.meta['sample_id']} {board_label(sim, board)}",
            x, y - 20, VIOLET if board.held else colour
        )

        # Camera over the board being scanned
        if board.state == "SCANNING":

            scanner = board.scanner
            overview = scanner.stage == "overview"
            camera_x = x + scanner.camera_x_mm * SCALE
            fov_w = (
                scanner.camera.camera.fov_width_mm if overview
                else scanner.camera.plan.regions[0].width_mm
            ) * SCALE

            # Identification sweep: the frames taken so far.
            for frame in scanner.overview_frames:
                pygame.draw.rect(
                    screen, VIOLET,
                    (int(x + frame["x_mm"] * SCALE), y - 4,
                     int(frame["width_mm"] * SCALE), h + 8), 1
                )

            pygame.draw.rect(
                screen, BLUE, (int(camera_x), 277, 38, 35), border_radius=5
            )
            pygame.draw.circle(screen, BG, (int(camera_x + 19), 294), 10)
            pygame.draw.rect(
                screen, BLUE, (int(camera_x), y, int(fov_w), h), 2
            )

    # Camera preview
    pygame.draw.rect(screen, PANEL, (30, 460, 245, 180), border_radius=8)
    draw_text(screen, small, "CAMERA PREVIEW", 45, 470, BLUE)

    if sim.preview is not None:
        screen.blit(
            pygame.transform.scale(sim.preview, (88, 138)), (108, 493)
        )

    # Telemetry
    # (kept left of the FAIL tray under the sorter)
    pygame.draw.rect(screen, PANEL, (290, 460, 390, 180), border_radius=8)

    station = sim.station_board()

    inspecting = ", ".join(
        b.meta["sample_id"]
        for b in sim.on_belt
        if b.future is not None and b.state in ("TO_SORTER", "AT_SORTER")
    ) or "-"

    telemetry = [
        f"On belt: {len(sim.on_belt)}  |  fed {sim.next_index}/{len(sim.boards)}"
        + (f"  |  identified {sim.identified_count}, held {sim.held_count}"
           if sim.identify else ""),
        (
            f"Station: {station.meta['sample_id']} - {station_phase(station)}, "
            f"overshoot {station.overshoot_mm:.2f} mm"
            if station else "Station: -"
        ),
        f"Inspecting: {inspecting}",
        f"Last decision: {sim.last_decision}",
        f"Last sorted: {sim.last_tray}"
    ]

    for i, value in enumerate(telemetry):
        draw_text(screen, small, value, 305, 475 + i * 28)

    if sim.error:
        draw_text(screen, small, sim.error[:120], 30, 645, RED)

    draw_text(
        screen, small, "SPACE: Start/Pause     ESC: Exit", 30, 675, MUTED
    )

    pygame.display.flip()


# ==========================================
# ENTRY POINT
# ==========================================

def new_run_dir():
    """sim/output/runs/<run_id>: everything a run writes."""

    return OUTPUT_DIR / "runs" / uuid4().hex[:12]


def run_info(args, view, runner):
    """How the run was started, for run.json."""

    return {
        "mode": "visual",
        "view": view,
        "api": runner.api.base_url,
        "requested_boards": args.boards,
        "defect_rate": args.defect_rate,
        "designs": getattr(args, "designs", None),
        "unknown_boards": getattr(args, "unknown_boards", None),
    }


def main():

    from sim.batch_runner import (
        add_common_arguments,
        build_boards,
        validate_arguments,
    )

    parser = argparse.ArgumentParser(
        prog="python -m sim visual",
        description="INSPECTRA visual simulation"
    )

    add_common_arguments(parser, default_boards=3, identify_default=True)

    parser.add_argument(
        "--headless",
        action="store_true",
        help="Run without a window and start immediately"
    )

    parser.add_argument(
        "--view",
        choices=("2d", "3d"),
        default="2d",
        help="2d: pygame window; 3d: serve live state to the dashboard's "
             "Simulator 3D page"
    )

    parser.add_argument(
        "--port",
        type=int,
        default=8765,
        help="Port of the live state server for --view 3d"
    )

    parser.add_argument(
        "--autostart",
        action="store_true",
        help="With --view 3d: start without waiting for Start"
    )

    args = parser.parse_args()

    validate_arguments(parser, args)

    if args.view == "3d":
        return run_3d(args)

    if args.headless:
        os.environ.setdefault("SDL_VIDEODRIVER", "dummy")

    import pygame

    run_dir = new_run_dir()

    runner = InspectionRunner(
        base_url=args.api,
        output_dir=run_dir,
        seed=args.seed
    )

    sim = None

    try:

        runner.api.health()

        manifest = build_boards(args, run_dir)

        pygame.init()

        screen = pygame.display.set_mode((WIDTH, HEIGHT))
        pygame.display.set_caption("INSPECTRA - Integrated Simulator")

        fonts = (
            pygame.font.SysFont("consolas", 15),
            pygame.font.SysFont("consolas", 18),
            pygame.font.SysFont("consolas", 28)
        )

        clock = pygame.time.Clock()

        sim = IntegratedSimulator(
            manifest["boards"], runner, seed=args.seed, identify=args.identify,
            run_info=run_info(args, "headless" if args.headless else "2d", runner)
        )

        if args.headless:
            sim.paused = False

        running = True

        while running:

            dt = min(clock.tick(FPS) / 1000.0, 0.05)

            for event in pygame.event.get():

                if event.type == pygame.QUIT:
                    running = False

                elif event.type == pygame.KEYDOWN:

                    if event.key == pygame.K_ESCAPE:
                        running = False

                    elif event.key == pygame.K_SPACE:
                        sim.toggle_pause()

            sim.update(dt)

            draw_ui(screen, sim, fonts)

            if args.headless and sim.state in ("COMPLETE", "ERROR"):
                running = False

        return 1 if sim.state == "ERROR" else 0

    finally:

        if sim is not None:
            sim.close()
        else:
            runner.close()

        pygame.quit()


def run_3d(args):
    """
    Runs the machine without a window and publishes its state for the
    dashboard's 3D view (/simulator). Keeps serving after the last
    board, until Ctrl+C.
    """

    from sim.batch_runner import build_boards
    from sim.state_server import StateHub, start_server

    run_dir = new_run_dir()

    runner = InspectionRunner(
        base_url=args.api,
        output_dir=run_dir,
        seed=args.seed
    )

    hub = StateHub()
    server = None
    sim = None

    try:

        runner.api.health()

        server = start_server(hub, args.port)

        manifest = build_boards(args, run_dir)

        sim = IntegratedSimulator(
            manifest["boards"],
            runner,
            seed=args.seed,
            surfaces=False,
            hub=hub,
            identify=args.identify,
            run_info=run_info(args, "3d", runner)
        )

        sim.paused = not args.autostart

        hub.publish(sim.snapshot())

        print("\nINSPECTRA 3D SIMULATION")
        print(f"Live state: http://127.0.0.1:{args.port}/state")
        print(
            "Open the dashboard's Simulator 3D page "
            "(http://localhost:3000/simulator)"
            + ("" if args.autostart else " and press Start")
        )
        print("Ctrl+C to stop")

        last = time.perf_counter()
        announced = False

        while True:

            for action in hub.take_actions():

                if action == "start":
                    if sim.state not in ("COMPLETE", "ERROR"):
                        sim.paused = False
                elif action == "pause":
                    sim.paused = True

            now = time.perf_counter()
            dt = min(now - last, 0.05)
            last = now

            sim.update(dt)

            hub.publish(sim.snapshot())

            if sim.state in ("COMPLETE", "ERROR") and not announced:
                announced = True
                print("\nRun finished; still serving the final state. Ctrl+C to stop.")

            time.sleep(1 / 120)

    except KeyboardInterrupt:

        print("\nStopped")

    finally:

        if server is not None:
            server.shutdown()

        if sim is not None:
            sim.close()
        else:
            runner.close()

    return 1 if sim is not None and sim.state == "ERROR" else 0


if __name__ == "__main__":

    raise SystemExit(main())
