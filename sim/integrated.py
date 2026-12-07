"""
Visual simulation of the inspection line, against the real backend.

    python -m sim visual --boards 5
    python -m sim visual --api http://<ec2-host>:8000
    python -m sim visual --headless       (no window; for checks)
    python -m sim visual --view 3d        (3D view in the dashboard:
                                           Simulator 3D page)

The belt carries at most conveyor.max_boards_on_belt boards (1 on the
MVP prototype: the next board is fed once the previous one is sorted).
It stops while a board is being scanned, while the servo rejects a
board, and when a board reaches the sorter before its decision has
arrived. A scanned board's backend inspection runs in the background
while it travels to the sorter.

Board positions are in belt millimetres; x is a board's left (trailing)
edge, so its leading edge is x + width.
"""

import argparse
import os
import random
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Optional
from uuid import uuid4

import cv2

from sim.config import (
    OUTPUT_DIR,
    BELT_SPEED_MM_S,
    IR_TO_STOP_MM,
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

# Screen pixels per belt millimetre, and where belt x = 0 is drawn.
SCALE = 2.0
ORIGIN_X = 40

# Belt positions (mm) of the IR sensor, the nominal stop of a board's
# leading edge at the scan station, and the sorter.
IR_MM = 80.0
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

    scanner: Optional[ScanController] = None
    future: object = None
    result: Optional[dict] = None
    decision: Optional[str] = None
    tray: Optional[str] = None

    surface: object = None
    timings: dict = field(default_factory=dict)
    stage_start: float = 0.0
    placed_at: float = 0.0
    scan_end: float = 0.0
    sorted_at: float = 0.0

    @property
    def width_mm(self):

        return self.meta["width_mm"]

    @property
    def lead_mm(self):

        return self.x_mm + self.width_mm


class IntegratedSimulator:

    def __init__(self, boards, runner, seed=None, surfaces=True, hub=None):

        self.boards = boards
        self.runner = runner
        self.rng = random.Random(seed)
        self.make_surfaces = surfaces

        # StateHub for the 3D view (sim/state_server.py), or None.
        self.hub = hub

        # Inspections of consecutive boards may overlap.
        self.executor = ThreadPoolExecutor(max_workers=2)

        self.run_dir = OUTPUT_DIR / "runs" / uuid4().hex[:12]
        self.run_dir.mkdir(parents=True, exist_ok=True)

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

        # Register the design and its references before it arrives.
        self.runner.prepare_design(meta)

        board = SimBoard(
            meta=meta,
            x_mm=-meta["width_mm"],
            surface=self.surface_for(meta),
            stage_start=self.clock_s,
            placed_at=self.clock_s
        )

        self.on_belt.append(board)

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

    # ======================================
    # BOARD STAGES
    # ======================================

    def begin_scan(self, board):

        self.stage(board, "feed_ms")

        camera = self.runner.create_camera(board.meta)

        board.scanner = ScanController(
            camera,
            self.run_dir / board.meta["sample_id"] / "captures"
        )

        # The camera sees the board shifted by this board's overshoot.
        board.scanner.start(overshoot_mm=board.overshoot_mm)

        board.state = "SCANNING"

    def inspection_job(self, board_id, captures, capture_dir):

        inspection_id = self.runner.create_inspection(board_id)

        self.runner.upload_captures(
            inspection_id, board_id, captures, capture_dir
        )

        return self.runner.process_inspection(inspection_id)

    def end_scan(self, board):

        self.stage(board, "scan_ms")

        board.scan_end = self.clock_s

        board.future = self.executor.submit(
            self.inspection_job,
            board.meta["board_id"],
            list(board.scanner.results),
            board.scanner.capture_dir
        )

        board.state = "TO_SORTER"

    def collect_result(self, board):

        if board.decision is not None or board.future is None:
            return

        if not board.future.done():
            return

        board.result = board.future.result()
        board.future = None
        board.decision = board.result["decision"]

        # From end of scan to decision, while the board travels.
        board.timings["inspection_ms"] = round(
            (self.clock_s - board.scan_end) * 1000, 2
        )

        self.last_decision = f"{board.meta['sample_id']}: {board.decision}"

    def at_sorter(self, board):

        self.stage(board, "transit_ms")

        if board.decision == "PASS":

            # Passes straight through; confirmed now, removed from the
            # belt once it has left the window.
            board.tray = "PASS"
            self.confirm(board)
            board.state = "PASS_EXIT"

        else:

            self.servo.reset()
            self.servo.start(board.decision)
            board.tray = "FAIL"
            board.state = "REJECTING"

    def confirm(self, board):

        self.stage(board, "sorting_ms")

        board.sorted_at = self.clock_s

        board.future = self.executor.submit(
            self.runner.confirm_sorting,
            board.result["inspection_id"],
            board.tray
        )

        board.state = "CONFIRMING"

    def finish(self, board):

        response = board.future.result()
        board.future = None

        if response["sorted_tray"] != board.tray:
            raise RuntimeError("Sorting confirmation mismatch")

        board.timings["cycle_ms"] = round(
            (board.sorted_at - board.placed_at) * 1000, 2
        )

        self.runner.save_report(
            board.meta,
            board.result,
            board.tray,
            board.timings,
            scan={
                "overshoot_mm": board.overshoot_mm,
                "capture_dir": str(board.scanner.capture_dir)
            }
        )

        if board.tray == "PASS":
            self.pass_count += 1
        else:
            self.fail_count += 1

        if board.decision == "REVIEW":
            self.review_count += 1

        self.last_tray = f"{board.meta['sample_id']}: {board.tray}"

        self.sorted_history.append({
            "sample_id": board.meta["sample_id"],
            "tray": board.tray,
            "decision": board.decision,
            "inspection_id": board.result["inspection_id"],
            "image_url": f"/boards/{board.meta['sample_id']}.png",
            "width_mm": board.width_mm,
            "height_mm": board.meta["height_mm"]
        })

        self.completed += 1

        self.on_belt.remove(board)

        if self.completed == len(self.boards):

            self.state = "COMPLETE"
            self.paused = True

            print("\nALL PCBs COMPLETED")
            print(f"PASS tray: {self.pass_count}")
            print(f"FAIL tray: {self.fail_count}")
            print(f"REVIEW: {self.review_count}")
            print(f"Most boards on the belt at once: {self.max_on_belt}")
            print(
                f"Throughput: "
                f"{self.completed / (self.clock_s / 60):.1f} boards/min "
                f"({self.clock_s:.1f} s simulated)"
            )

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

            before = scanning.scanner.captured_regions
            scanning.scanner.update(dt)

            if scanning.scanner.captured_regions != before:

                self.capture_count += 1

                if self.make_surfaces:
                    self.preview = self.cv_surface(
                        scanning.scanner.latest_image
                    )

                if self.hub is not None:
                    self.hub.set_preview(scanning.scanner.latest_image)

            if scanning.scanner.state == "SCAN_COMPLETE":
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

            elif (
                board.state == "PASS_EXIT"
                and board.x_mm >= EXIT_MM
                and board.future.done()
            ):
                self.finish(board)

            elif board.state == "REJECTING" and self.servo.board_rejected:
                board.state = "REJECTED"

            elif board.state == "REJECTED" and self.servo.completed:
                self.servo.reset()
                self.confirm(board)

            elif (
                board.state == "CONFIRMING"
                and board.future is not None
                and board.future.done()
            ):
                self.finish(board)

    # ======================================
    # SNAPSHOT FOR THE 3D VIEW
    # ======================================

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
                    board.result["inspection_id"] if board.result else None
                ),
                "image_url": f"/boards/{board.meta['sample_id']}.png",
                "camera": None
            }

            if board.state == "SCANNING":

                scanner = board.scanner

                item["camera"] = {
                    # Camera window's left edge, in board mm.
                    "x_mm": round(scanner.camera_x_mm, 3),
                    "fov_width_mm": scanner.camera.plan.regions[0].width_mm,
                    "phase": scanner.state,
                    "captured": scanner.captured_regions,
                    "total": scanner.total_regions,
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
        self.runner.close()


# ==========================================
# DRAWING
# ==========================================

def draw_text(screen, font, value, x, y, color=WHITE):

    screen.blit(font.render(str(value), True, color), (int(x), int(y)))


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
            f"{board.meta['sample_id']} {board.decision or ''}",
            x, y - 20, colour
        )

        # Camera over the board being scanned
        if board.state == "SCANNING":

            camera_x = x + board.scanner.camera_x_mm * SCALE
            fov_w = board.scanner.camera.plan.regions[0].width_mm * SCALE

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
        f"On belt: {len(sim.on_belt)}  |  fed {sim.next_index}/{len(sim.boards)}",
        (
            f"Scanning: {station.meta['sample_id']} "
            f"({station.scanner.captured_regions}/"
            f"{station.scanner.total_regions}), "
            f"overshoot {station.overshoot_mm:.2f} mm"
            if station else "Scanning: -"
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

    add_common_arguments(parser, default_boards=3)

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

    run_dir = OUTPUT_DIR / "visual" / uuid4().hex[:8]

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

        sim = IntegratedSimulator(manifest["boards"], runner, seed=args.seed)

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

    run_dir = OUTPUT_DIR / "visual" / uuid4().hex[:8]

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
            hub=hub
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
