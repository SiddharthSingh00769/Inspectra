
import pygame
import cv2

from sim.config import (
    ROOT_DIR,
    WINDOW_WIDTH,
    WINDOW_HEIGHT,
    FPS,
    BELT_SPEED_MM_S,
    IR_TO_STOP_MM,
    STOP_TO_REJECT_MM,
)

from sim.conveyor import Conveyor
from sim.camera import VirtualCamera
from sim.scanner import ScanController


# ==========================================
# INITIALIZATION
# ==========================================

pygame.init()

screen = pygame.display.set_mode(
    (WINDOW_WIDTH, WINDOW_HEIGHT)
)

pygame.display.set_caption(
    "INSPECTRA | Intelligent PCB Inspection"
)

clock = pygame.time.Clock()

# Colours
BACKGROUND = (15, 23, 42)
PANEL = (30, 41, 59)
WHITE = (241, 245, 249)
GREY = (71, 85, 105)
LIGHT_GREY = (148, 163, 184)
GREEN = (34, 197, 94)
RED = (239, 68, 68)
BLUE = (56, 189, 248)
YELLOW = (250, 204, 21)

# Fonts
title_font = pygame.font.SysFont(
    "Arial", 32, bold=True
)

font = pygame.font.SysFont("Arial", 20)
small_font = pygame.font.SysFont("Arial", 16)

# Visual scale
PIXELS_PER_MM = 2.5

# Conveyor dimensions
BELT_X = 50
BELT_Y = 280
BELT_WIDTH = 1100
BELT_HEIGHT = 180

# Machine positions
IR_X = 300

STOP_X = round(
    IR_X + IR_TO_STOP_MM * PIXELS_PER_MM
)

SERVO_X = round(
    STOP_X + STOP_TO_REJECT_MM * PIXELS_PER_MM
)

# Test board dimensions
BOARD_WIDTH_MM = 53.0
BOARD_HEIGHT_MM = 27.0

PCB_WIDTH = round(
    BOARD_WIDTH_MM * PIXELS_PER_MM
)

PCB_HEIGHT = round(
    BOARD_HEIGHT_MM * PIXELS_PER_MM
)

START_X = 70.0

pcb_y = BELT_Y + (
    BELT_HEIGHT - PCB_HEIGHT
) // 2

IR_TRIGGER_MM = (
    IR_X - START_X - PCB_WIDTH
) / PIXELS_PER_MM


# ==========================================
# CREATE SIMULATION MODULES
# ==========================================

conveyor = Conveyor()

camera = VirtualCamera(
    image_path=(
        ROOT_DIR / "data" / "golden_board.png"
    ),
    board_width_mm=BOARD_WIDTH_MM,
    board_height_mm=BOARD_HEIGHT_MM
)

scanner = ScanController(camera)

# Load real PCB image for Pygame
pcb_surface = pygame.image.load(
    str(camera.image_path)
).convert()

pcb_surface = pygame.transform.smoothscale(
    pcb_surface,
    (PCB_WIDTH, PCB_HEIGHT)
)

preview_surface = None
last_capture_count = 0

running = True
paused = False


# ==========================================
# DRAWING HELPERS
# ==========================================

def draw_text(
    text, x, y,
    color=WHITE,
    selected_font=font
):

    surface = selected_font.render(
        text, True, color
    )

    screen.blit(surface, (x, y))


def draw_pcb(x, y):

    screen.blit(
        pcb_surface,
        (int(x), int(y))
    )

    pygame.draw.rect(
        screen,
        GREEN,
        (
            int(x),
            int(y),
            PCB_WIDTH,
            PCB_HEIGHT
        ),
        width=2
    )


def make_preview(image):

    # OpenCV uses BGR, Pygame uses RGB
    rgb_image = cv2.cvtColor(
        image,
        cv2.COLOR_BGR2RGB
    )

    height, width = rgb_image.shape[:2]

    surface = pygame.image.fromstring(
        rgb_image.tobytes(),
        (width, height),
        "RGB"
    )

    # Fit image inside preview area
    scale = min(
        100 / width,
        155 / height
    )

    new_width = max(
        1, round(width * scale)
    )

    new_height = max(
        1, round(height * scale)
    )

    return pygame.transform.smoothscale(
        surface,
        (new_width, new_height)
    )


# ==========================================
# MAIN SIMULATION LOOP
# ==========================================

while running:

    dt = min(
        clock.tick(FPS) / 1000.0,
        0.05
    )

    # --------------------------------------
    # KEYBOARD CONTROLS
    # --------------------------------------

    for event in pygame.event.get():

        if event.type == pygame.QUIT:
            running = False

        if event.type == pygame.KEYDOWN:

            if event.key == pygame.K_ESCAPE:

                running = False

            elif event.key == pygame.K_r:

                conveyor.reset()
                scanner.reset()

                preview_surface = None
                last_capture_count = 0
                paused = False

                print("\nSimulation reset.")

            elif event.key == pygame.K_SPACE:

                if scanner.state == "SCAN_COMPLETE":

                    pass

                elif conveyor.state == "INSPECTION_READY":

                    paused = not paused

                elif conveyor.running:

                    conveyor.stop()

                else:

                    conveyor.start()

    # --------------------------------------
    # CONVEYOR CONTROL
    # --------------------------------------

    previous_state = conveyor.state

    if conveyor.running:

        if not conveyor.ir_triggered:

            remaining_to_ir = max(
                0.0,
                IR_TRIGGER_MM
                - conveyor.encoder_mm
            )

            time_to_ir = (
                remaining_to_ir
                / BELT_SPEED_MM_S
            )

            if dt >= time_to_ir:

                conveyor.update(time_to_ir)

                conveyor.trigger_ir()

                print("\nIR SENSOR TRIGGERED")

                print(
                    f"IR position: "
                    f"{conveyor.ir_position_mm:.2f} mm"
                )

                print(
                    f"Target stop: "
                    f"{conveyor.target_stop_mm:.2f} mm"
                )

                print(
                    f"Overshoot: "
                    f"{conveyor.overshoot_mm:.2f} mm"
                )

                conveyor.update(
                    dt - time_to_ir
                )

            else:

                conveyor.update(dt)

        else:

            conveyor.update(dt)

    # Calculate PCB position
    pcb_x = (
        START_X
        + conveyor.encoder_mm * PIXELS_PER_MM
    )

    belt_offset = (
        conveyor.encoder_mm * PIXELS_PER_MM
    )

    ir_detected = (
        pcb_x <= IR_X <= pcb_x + PCB_WIDTH
    )

    sensor_color = (
        GREEN if ir_detected else RED
    )

    # --------------------------------------
    # AUTOMATIC SCANNER CONTROL
    # --------------------------------------

    if (
        previous_state != "INSPECTION_READY"
        and conveyor.state == "INSPECTION_READY"
    ):

        print("\nCONVEYOR STOPPED")

        print(
            f"Actual stop: "
            f"{conveyor.encoder_mm:.2f} mm"
        )

        print(
            f"Position error: "
            f"{conveyor.overshoot_mm:.2f} mm"
        )

        scanner.start()

    if (
        conveyor.state == "INSPECTION_READY"
        and not paused
    ):

        scanner.update(dt)

    # Update preview only after a new capture
    if (
        scanner.captured_regions
        != last_capture_count
    ):

        if scanner.latest_image is not None:

            preview_surface = make_preview(
                scanner.latest_image
            )

        last_capture_count = (
            scanner.captured_regions
        )

    # --------------------------------------
    # DETERMINE DISPLAY STATE
    # --------------------------------------

    if paused:

        display_state = "PAUSED"
        state_color = YELLOW

    elif scanner.state == "SCAN_COMPLETE":

        display_state = "SCAN_COMPLETE"
        state_color = GREEN

    elif scanner.state != "IDLE":

        display_state = scanner.state
        state_color = BLUE

    else:

        display_state = conveyor.state

        state_color = (
            GREEN if conveyor.running
            else YELLOW
        )

    # ======================================
    # DRAW INTERFACE
    # ======================================

    screen.fill(BACKGROUND)

    # Header
    draw_text(
        "INSPECTRA",
        30, 20,
        WHITE,
        title_font
    )

    draw_text(
        "Intelligent PCB Inspection Simulator",
        30, 65,
        LIGHT_GREY
    )

    draw_text(
        display_state,
        880, 30,
        state_color
    )

    # --------------------------------------
    # CONVEYOR
    # --------------------------------------

    pygame.draw.rect(
        screen,
        GREY,
        (
            BELT_X,
            BELT_Y,
            BELT_WIDTH,
            BELT_HEIGHT
        ),
        border_radius=10
    )

    for x in range(-35, BELT_WIDTH, 35):

        roller_x = (
            BELT_X + x
            + int(belt_offset % 35)
        )

        roller = pygame.Rect(
            roller_x,
            BELT_Y + 10,
            20,
            BELT_HEIGHT - 20
        )

        clipped = roller.clip(
            pygame.Rect(
                BELT_X,
                BELT_Y,
                BELT_WIDTH,
                BELT_HEIGHT
            )
        )

        if clipped.width > 0:

            pygame.draw.rect(
                screen,
                LIGHT_GREY,
                clipped,
                border_radius=3
            )

    # Draw actual PCB image
    draw_pcb(pcb_x, pcb_y)

    # --------------------------------------
    # IR SENSOR
    # --------------------------------------

    pygame.draw.rect(
        screen,
        sensor_color,
        (IR_X - 6, BELT_Y - 12, 12, 20)
    )

    pygame.draw.rect(
        screen,
        sensor_color,
        (
            IR_X - 6,
            BELT_Y + BELT_HEIGHT - 8,
            12,
            20
        )
    )

    pygame.draw.line(
        screen,
        sensor_color,
        (IR_X, BELT_Y),
        (IR_X, BELT_Y + BELT_HEIGHT),
        2
    )

    draw_text(
        "IR SENSOR",
        IR_X - 45,
        245,
        sensor_color,
        small_font
    )

    # --------------------------------------
    # CAMERA RAIL AND MOVEMENT
    # --------------------------------------

    fov_width_mm = (
        camera.plan.regions[0].width_mm
    )

    fov_width_px = (
        fov_width_mm * PIXELS_PER_MM
    )

    # Nominal stopped board position
    nominal_board_left = (
        STOP_X - PCB_WIDTH
    )

    rail_start = round(
        nominal_board_left
        + fov_width_px / 2
    )

    rail_end = round(
        rail_start
        + camera.plan.regions[-1].x_mm
        * PIXELS_PER_MM
    )

    # Camera rail
    pygame.draw.line(
        screen,
        GREY,
        (rail_start - 25, 135),
        (rail_end + 25, 135),
        8
    )

    draw_text(
        "CAMERA X-AXIS",
        rail_start - 45,
        105,
        BLUE,
        small_font
    )

    # Camera follows board-relative scan position
    if conveyor.state == "INSPECTION_READY":

        camera_center_x = round(
            pcb_x
            + scanner.camera_x_mm
            * PIXELS_PER_MM
            + fov_width_px / 2
        )

    else:

        camera_center_x = rail_start

    # Camera housing
    pygame.draw.rect(
        screen,
        GREY,
        (
            camera_center_x - 23,
            145,
            46,
            45
        ),
        border_radius=6
    )

    pygame.draw.circle(
        screen,
        BACKGROUND,
        (camera_center_x, 167),
        15
    )

    pygame.draw.circle(
        screen,
        BLUE,
        (camera_center_x, 167),
        10,
        2
    )

    # --------------------------------------
    # ACTIVE CAMERA FIELD OF VIEW
    # --------------------------------------

    if conveyor.state == "INSPECTION_READY":

        scan_left = round(
            pcb_x
            + scanner.camera_x_mm
            * PIXELS_PER_MM
        )

        scan_right = round(
            scan_left + fov_width_px
        )

        scan_color = (
            GREEN
            if scanner.state == "SCAN_COMPLETE"
            else BLUE
        )

        pygame.draw.line(
            screen,
            scan_color,
            (camera_center_x - 12, 190),
            (scan_left, pcb_y),
            2
        )

        pygame.draw.line(
            screen,
            scan_color,
            (camera_center_x + 12, 190),
            (scan_right, pcb_y),
            2
        )

        pygame.draw.rect(
            screen,
            scan_color,
            (
                scan_left,
                pcb_y,
                round(fov_width_px),
                PCB_HEIGHT
            ),
            width=2
        )

    # Nominal stopping line
    pygame.draw.line(
        screen,
        YELLOW,
        (STOP_X, BELT_Y),
        (STOP_X, BELT_Y + BELT_HEIGHT),
        2
    )

    draw_text(
        "STOP POSITION",
        STOP_X - 55,
        465,
        YELLOW,
        small_font
    )

    # --------------------------------------
    # LIVE CAMERA PREVIEW PANEL
    # --------------------------------------

    pygame.draw.rect(
        screen,
        PANEL,
        (550, 90, 350, 180),
        border_radius=8
    )

    if preview_surface is not None:

        screen.blit(
            preview_surface,
            (565, 102)
        )

    else:

        pygame.draw.rect(
            screen,
            GREY,
            (565, 102, 100, 155),
            border_radius=4
        )

        draw_text(
            "No image",
            575, 170,
            LIGHT_GREY,
            small_font
        )

    draw_text(
        "LIVE CAMERA",
        680, 105,
        BLUE
    )

    draw_text(
        f"Captured: "
        f"{scanner.captured_regions}"
        f"/{scanner.total_regions}",
        680, 140
    )

    draw_text(
        f"X: {scanner.camera_x_mm:.2f} mm",
        680, 170,
        LIGHT_GREY,
        small_font
    )

    draw_text(
        f"{scanner.progress * 100:.0f}% complete",
        680, 200,
        GREEN,
        small_font
    )

    # Progress bar
    pygame.draw.rect(
        screen,
        GREY,
        (680, 230, 200, 12),
        border_radius=5
    )

    progress_width = round(
        200 * scanner.progress
    )

    if progress_width > 0:

        pygame.draw.rect(
            screen,
            BLUE,
            (
                680,
                230,
                progress_width,
                12
            ),
            border_radius=5
        )

    # --------------------------------------
    # SERVO PLACEHOLDER
    # --------------------------------------

    pygame.draw.rect(
        screen,
        GREY,
        (SERVO_X - 30, 205, 60, 40),
        border_radius=5
    )

    pygame.draw.rect(
        screen,
        LIGHT_GREY,
        (SERVO_X - 5, 245, 10, 30)
    )

    pygame.draw.rect(
        screen,
        LIGHT_GREY,
        (SERVO_X - 25, 270, 50, 8)
    )

    draw_text(
        "SERVO",
        SERVO_X - 35,
        170
    )

    # Reject tray
    pygame.draw.rect(
        screen,
        PANEL,
        (SERVO_X - 65, 480, 130, 65),
        border_radius=5
    )

    pygame.draw.rect(
        screen,
        RED,
        (SERVO_X - 65, 480, 130, 65),
        width=2,
        border_radius=5
    )

    draw_text(
        "REJECT TRAY",
        SERVO_X - 55,
        500,
        RED
    )

    # --------------------------------------
    # STATUS MESSAGE
    # --------------------------------------

    if scanner.state == "SCAN_COMPLETE":

        draw_text(
            "SCAN COMPLETE - ALL REGIONS CAPTURED",
            30, 510,
            GREEN
        )

        draw_text(
            "Waiting for backend inspection integration",
            30, 540,
            LIGHT_GREY,
            small_font
        )

    elif scanner.state != "IDLE":

        draw_text(
            "AUTOMATIC PCB SCANNING IN PROGRESS",
            30, 510,
            BLUE
        )

    # --------------------------------------
    # TELEMETRY PANEL
    # --------------------------------------

    pygame.draw.rect(
        screen,
        PANEL,
        (30, 570, 1140, 110),
        border_radius=8
    )

    current_speed = (
        BELT_SPEED_MM_S
        if conveyor.running
        else 0
    )

    draw_text(
        f"Encoder: {conveyor.encoder_mm:.2f} mm",
        50, 580
    )

    draw_text(
        f"Speed: {current_speed} mm/s",
        350, 580
    )

    draw_text(
        "IR: DETECTED"
        if ir_detected
        else "IR: CLEAR",
        700, 580,
        sensor_color
    )

    target_text = (
        f"{conveyor.target_stop_mm:.2f} mm"
        if conveyor.target_stop_mm is not None
        else "--"
    )

    draw_text(
        f"Target stop: {target_text}",
        50, 615,
        BLUE
    )

    draw_text(
        f"Overshoot: {conveyor.overshoot_mm:.2f} mm",
        350, 615,
        YELLOW
    )

    draw_text(
        f"Regions: "
        f"{scanner.captured_regions}"
        f"/{scanner.total_regions}",
        700, 615,
        GREEN
    )

    draw_text(
        "SPACE: Start/Pause    R: Reset    ESC: Exit",
        50, 650,
        LIGHT_GREY,
        small_font
    )

    pygame.display.flip()

pygame.quit()
