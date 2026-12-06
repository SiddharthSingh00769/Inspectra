
import argparse
import time
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import cv2
import pygame

from sim.config import (
    OUTPUT_DIR,
    BELT_SPEED_MM_S,
    IR_TO_STOP_MM,
    STOP_TO_REJECT_MM
)

from sim.conveyor import Conveyor
from sim.scanner import ScanController
from sim.servo import ServoController
from sim.board_builder import BoardBuilder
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

SCALE = 2.2

START_X = 180
IR_X = 340
STOP_X = IR_X + IR_TO_STOP_MM * SCALE
SORT_X = STOP_X + STOP_TO_REJECT_MM * SCALE

BELT_Y = 270
BOARD_Y = 325

BOARD_W = int(53 * SCALE)
BOARD_H = int(27 * SCALE)

BOARD_SPACING_MM = 80


class IntegratedSimulator:

    def __init__(self, boards, runner):

        self.boards = boards
        self.runner = runner

        self.executor = ThreadPoolExecutor(
            max_workers=1
        )

        self.run_dir = (
            OUTPUT_DIR
            / "runs"
            / uuid4().hex[:12]
        )

        self.run_dir.mkdir(
            parents=True,
            exist_ok=True
        )

        self.conveyor = Conveyor()
        self.servo = ServoController()

        self.index = 0

        self.state = "READY"
        self.paused = True

        self.scanner = None
        self.future = None
        self.result = None

        self.error = ""
        self.decision = "-"
        self.tray = "-"

        self.pass_count = 0
        self.fail_count = 0
        self.review_count = 0

        self.completed = 0

        self.board_x = START_X
        self.travel_target = None

        self.cycle_start = None
        self.stage_start = None
        self.timings = {}

        self.board_surface = None
        self.next_surface = None
        self.preview = None

        self.load_board()

    @property
    def board(self):
        return self.boards[self.index]

    def image_surface(self, path):

        image = cv2.imread(str(path))

        if image is None:
            raise IOError(f"Cannot load {path}")

        return self.cv_surface(image)

    @staticmethod
    def cv_surface(image):

        rgb = cv2.cvtColor(
            image,
            cv2.COLOR_BGR2RGB
        )

        return pygame.surfarray.make_surface(
            rgb.swapaxes(0, 1)
        )

    def load_board(self):

        self.conveyor.reset()
        self.servo.reset()

        self.scanner = None
        self.future = None
        self.result = None

        self.preview = None
        self.decision = "-"
        self.tray = "-"

        self.board_x = START_X
        self.timings = {}

        self.board_surface = pygame.transform.scale(
            self.image_surface(
                self.board["image_path"]
            ),
            (BOARD_W, BOARD_H)
        )

        self.next_surface = None

        if self.index + 1 < len(self.boards):

            next_board = self.boards[
                self.index + 1
            ]

            self.next_surface = (
                pygame.transform.scale(
                    self.image_surface(
                        next_board["image_path"]
                    ),
                    (BOARD_W, BOARD_H)
                )
            )

    def begin_board(self):

        self.cycle_start = time.perf_counter()
        self.stage_start = self.cycle_start

        self.conveyor.start()

        self.state = "FEEDING"

    def record_stage(self, name):

        now = time.perf_counter()

        self.timings[name] = round(
            (now - self.stage_start) * 1000,
            2
        )

        self.stage_start = now

    def begin_scan(self):

        self.record_stage("feed_ms")

        camera = self.runner.create_camera(
            self.board
        )

        self.scanner = ScanController(camera)

        self.scanner.capture_dir = (
            self.run_dir
            / self.board["sample_id"]
            / "captures"
        )

        self.scanner.capture_dir.mkdir(
            parents=True,
            exist_ok=True
        )

        self.scanner.start()

        self.state = "SCANNING"

    def backend_job(self, captures, capture_dir):

        inspection_id = (
            self.runner.create_inspection()
        )

        self.runner.upload_captures(
            inspection_id,
            captures,
            capture_dir
        )

        return self.runner.process_inspection(
            inspection_id
        )

    def begin_backend(self):

        self.record_stage("scan_ms")

        self.future = self.executor.submit(
            self.backend_job,
            list(self.scanner.results),
            self.scanner.capture_dir
        )

        self.state = "INSPECTING"

    def begin_transport(self):

        self.record_stage("backend_ms")

        self.decision = self.result["decision"]

        # Clear inspection stopping target
        # before restarting the conveyor.

        self.conveyor.actual_stop_mm = None
        self.conveyor.target_stop_mm = None
        self.conveyor.ir_triggered = False

        self.conveyor.state = "IDLE"

        self.conveyor.start()

        self.travel_target = SORT_X

        self.state = "TRANSPORTING"

    def begin_sorting(self):

        self.record_stage("transport_ms")

        self.servo.start(self.decision)

        if self.decision == "PASS":

            self.travel_target = WIDTH + BOARD_W

            self.state = "PASS_EXIT"

        else:

            self.conveyor.stop()

            self.state = "REJECTING"

    def begin_confirmation(self):

        self.record_stage("sorting_ms")

        self.tray = self.servo.tray

        self.conveyor.stop()

        self.future = self.executor.submit(
            self.runner.confirm_sorting,
            self.result["inspection_id"],
            self.tray
        )

        self.state = "CONFIRMING"

    def finish_board(self):

        self.record_stage("confirmation_ms")

        self.timings["cycle_wall_clock_ms"] = (
            round(
                (
                    time.perf_counter()
                    - self.cycle_start
                ) * 1000,
                2
            )
        )

        self.runner.save_report(
            self.board,
            self.result,
            self.tray,
            self.timings
        )

        if self.tray == "PASS":
            self.pass_count += 1
        else:
            self.fail_count += 1

        if self.decision == "REVIEW":
            self.review_count += 1

        self.completed += 1

        if self.completed == len(self.boards):

            self.state = "COMPLETE"

            self.paused = True

            print("\nALL PCBs COMPLETED")
            print(f"PASS tray: {self.pass_count}")
            print(f"FAIL tray: {self.fail_count}")
            print(f"REVIEW: {self.review_count}")

            return

        self.index += 1

        self.load_board()

        self.begin_board()

    def move_to_target(self, dt):

        remaining = max(
            0.0,
            self.travel_target - self.board_x
        )

        distance = min(
            remaining,
            BELT_SPEED_MM_S * SCALE * dt
        )

        self.board_x += distance

        self.conveyor.encoder_mm += (
            distance / SCALE
        )

        return (
            self.board_x
            >= self.travel_target - 0.001
        )

    def update(self, dt):

        if self.paused:
            return

        if self.state in ("COMPLETE", "ERROR"):
            return

        try:

            self.update_machine(dt)

        except Exception as exc:

            self.error = str(exc)

            self.conveyor.stop()

            self.state = "ERROR"

            self.paused = True

            print(f"\nSIMULATOR ERROR: {exc}")

    def update_machine(self, dt):

        if self.state == "READY":

            self.begin_board()

        elif self.state == "FEEDING":

            distance = self.conveyor.update(dt)

            self.board_x += distance * SCALE

            if (
                self.board_x + BOARD_W / 2
                >= IR_X
                and not self.conveyor.ir_triggered
            ):

                self.conveyor.trigger_ir()

            if (
                self.conveyor.state
                == "INSPECTION_READY"
            ):

                self.begin_scan()

        elif self.state == "SCANNING":

            previous_count = (
                self.scanner.captured_regions
            )

            self.scanner.update(dt)

            if (
                self.scanner.captured_regions
                != previous_count
            ):

                self.preview = self.cv_surface(
                    self.scanner.latest_image
                )

            if self.scanner.state == "SCAN_COMPLETE":

                self.begin_backend()

        elif self.state == "INSPECTING":

            if self.future.done():

                self.result = self.future.result()

                self.future = None

                self.begin_transport()

        elif self.state == "TRANSPORTING":

            if self.move_to_target(dt):

                self.begin_sorting()

        elif self.state == "PASS_EXIT":

            if self.move_to_target(dt):

                self.begin_confirmation()

        elif self.state == "REJECTING":

            self.servo.update(dt)

            if self.servo.completed:

                self.begin_confirmation()

        elif self.state == "CONFIRMING":

            if self.future.done():

                response = self.future.result()

                self.future = None

                if response["sorted_tray"] != self.tray:

                    raise RuntimeError(
                        "Sorting confirmation mismatch"
                    )

                self.finish_board()

    def toggle_pause(self):

        if self.state not in ("COMPLETE", "ERROR"):

            self.paused = not self.paused

    def close(self):

        self.executor.shutdown(wait=True)

        self.runner.close()


def draw_text(
    screen,
    font,
    value,
    x,
    y,
    color=WHITE
):

    screen.blit(
        font.render(str(value), True, color),
        (int(x), int(y))
    )


def draw_board(screen, surface, x, y):

    screen.blit(
        surface,
        (int(x), int(y))
    )

    pygame.draw.rect(
        screen,
        GREEN,
        (
            int(x),
            int(y),
            BOARD_W,
            BOARD_H
        ),
        2
    )


def draw_ui(screen, sim, fonts):

    small, normal, large = fonts

    screen.fill(BG)

    draw_text(
        screen,
        large,
        "INSPECTRA | Intelligent PCB Inspection",
        30,
        18
    )

    draw_text(
        screen,
        small,
        "M1 Simulation - Backend Connected",
        32,
        58,
        MUTED
    )

    # Top status panels

    cards = [
        ("PROCESSED",
         f"{sim.completed}/{len(sim.boards)}",
         BLUE),

        ("PASS TRAY",
         sim.pass_count,
         GREEN),

        ("FAIL TRAY",
         sim.fail_count,
         RED),

        ("REVIEW",
         sim.review_count,
         YELLOW)
    ]

    for i, (label, value, color) in enumerate(cards):

        x = 30 + i * 290

        pygame.draw.rect(
            screen,
            PANEL,
            (x, 92, 270, 82),
            border_radius=8
        )

        draw_text(
            screen, small, label,
            x + 15, 103, MUTED
        )

        draw_text(
            screen, large, value,
            x + 15, 125, color
        )

    # Machine state

    draw_text(
        screen,
        normal,
        f"STATE: {sim.state}",
        30,
        194,
        BLUE
    )

    draw_text(
        screen,
        normal,
        "PAUSED" if sim.paused else "RUNNING",
        980,
        194,
        YELLOW if sim.paused else GREEN
    )

    # Conveyor belt

    pygame.draw.rect(
        screen,
        PANEL,
        (30, BELT_Y, 1140, 165),
        border_radius=8
    )

    for x in range(45, 1170, 30):

        pygame.draw.line(
            screen,
            (51, 65, 85),
            (x, BELT_Y + 5),
            (x, BELT_Y + 160),
            2
        )

    # IR sensor

    pygame.draw.line(
        screen,
        RED if sim.conveyor.ir_triggered else GREEN,
        (int(IR_X), BELT_Y),
        (int(IR_X), BELT_Y + 165),
        2
    )

    draw_text(
        screen, small,
        "IR SENSOR",
        IR_X - 40, 245
    )

    # Inspection station

    pygame.draw.line(
        screen,
        BLUE,
        (int(STOP_X), BELT_Y),
        (int(STOP_X), BELT_Y + 165),
        2
    )

    draw_text(
        screen, small,
        "SCAN STATION",
        STOP_X - 45, 225
    )

    # Queued second PCB

    if (
        sim.next_surface is not None
        and sim.state != "COMPLETE"
    ):

        next_x = (
            sim.board_x
            - BOARD_SPACING_MM * SCALE
        )

        # The queued board is held upstream
        # of the inspection station.

        next_x = min(
            next_x,
            IR_X - BOARD_W - 15
        )

        if next_x >= 30:

            draw_board(
                screen,
                sim.next_surface,
                next_x,
                BOARD_Y
            )

            draw_text(
                screen, small, "NEXT",
                next_x, BOARD_Y - 22,
                MUTED
            )

    # Active PCB

    visible = sim.state not in (
        "COMPLETE",
        "CONFIRMING"
    )

    if visible:

        y = BOARD_Y

        if sim.state == "REJECTING":

            if sim.servo.board_rejected:
                y += 125
            else:
                y += int(
                    125 * sim.servo.extension
                )

        draw_board(
            screen,
            sim.board_surface,
            sim.board_x,
            y
        )

    # Moving virtual camera

    camera_x = STOP_X - BOARD_W / 2

    if (
        sim.scanner is not None
        and sim.state == "SCANNING"
    ):

        camera_x = (
            sim.board_x
            + sim.scanner.camera_x_mm * SCALE
        )

    pygame.draw.rect(
        screen,
        BLUE,
        (int(camera_x), 277, 38, 35),
        border_radius=5
    )

    pygame.draw.circle(
        screen,
        BG,
        (int(camera_x + 19), 294),
        10
    )

    if sim.state == "SCANNING":

        pygame.draw.rect(
            screen,
            BLUE,
            (
                int(camera_x),
                BOARD_Y,
                38,
                BOARD_H
            ),
            2
        )

    # Servo and rejection tray

    pygame.draw.rect(
        screen,
        YELLOW,
        (int(SORT_X + 40), 277, 35, 30),
        border_radius=4
    )

    extension = int(
        125 * sim.servo.extension
    )

    pygame.draw.rect(
        screen,
        YELLOW,
        (
            int(SORT_X + 52),
            307,
            12,
            12 + extension
        )
    )

    draw_text(
        screen, small, "SERVO",
        SORT_X + 30, 245, YELLOW
    )

    pygame.draw.rect(
        screen,
        RED,
        (
            int(SORT_X - 10),
            440,
            BOARD_W + 20,
            75
        ),
        2,
        border_radius=6
    )

    draw_text(
        screen, small, "FAIL TRAY",
        SORT_X + 10, 520, RED
    )

    # Camera preview

    pygame.draw.rect(
        screen,
        PANEL,
        (30, 460, 245, 180),
        border_radius=8
    )

    draw_text(
        screen, small, "CAMERA PREVIEW",
        45, 470, BLUE
    )

    if sim.preview is not None:

        preview = pygame.transform.scale(
            sim.preview,
            (88, 138)
        )

        screen.blit(preview, (108, 493))

    # Inspection telemetry

    pygame.draw.rect(
        screen,
        PANEL,
        (290, 460, 600, 180),
        border_radius=8
    )

    captured = (
        sim.scanner.captured_regions
        if sim.scanner else 0
    )

    total = (
        sim.scanner.total_regions
        if sim.scanner else 0
    )

    telemetry = [
        f"PCB: {sim.board['sample_id']}",
        f"Encoder: {sim.conveyor.encoder_mm:.2f} mm",
        f"Overshoot: {sim.conveyor.overshoot_mm:.2f} mm",
        f"Regions captured: {captured}/{total}",
        f"Backend decision: {sim.decision}",
        f"Sorted tray: {sim.tray}"
    ]

    for i, value in enumerate(telemetry):

        draw_text(
            screen, normal, value,
            305, 470 + i * 25
        )

    if sim.error:

        draw_text(
            screen, small,
            sim.error[:120],
            30, 645, RED
        )

    draw_text(
        screen,
        small,
        "SPACE: Start/Pause     ESC: Exit",
        30,
        675,
        MUTED
    )

    pygame.display.flip()


def main():

    parser = argparse.ArgumentParser()

    parser.add_argument(
        "--boards",
        type=int,
        default=3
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

    runner = InspectionRunner()

    sim = None

    try:

        runner.prepare_board()

        builder = BoardBuilder(seed=args.seed)

        manifest = builder.build_batch(
            total_boards=args.boards,
            defect_rate=args.defect_rate
        )

        pygame.init()

        screen = pygame.display.set_mode(
            (WIDTH, HEIGHT)
        )

        pygame.display.set_caption(
            "INSPECTRA - Integrated Simulator"
        )

        fonts = (
            pygame.font.SysFont("consolas", 15),
            pygame.font.SysFont("consolas", 18),
            pygame.font.SysFont("consolas", 28)
        )

        clock = pygame.time.Clock()

        sim = IntegratedSimulator(
            manifest["boards"],
            runner
        )

        running = True

        while running:

            dt = min(
                clock.tick(FPS) / 1000.0,
                0.05
            )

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

    finally:

        if sim is not None:

            sim.close()

        else:

            runner.close()

        pygame.quit()


if __name__ == "__main__":

    main()
