
import random

from sim.config import (
    BELT_SPEED_MM_S,
    IR_TO_STOP_MM,
    MAX_POSITION_ERROR_MM,
)


class Conveyor:

    def __init__(self):
        self.reset()

    def reset(self):
        self.encoder_mm = 0.0
        self.running = False

        self.ir_triggered = False
        self.ir_position_mm = None

        self.target_stop_mm = None
        self.actual_stop_mm = None

        self.overshoot_mm = 0.0
        self.state = "IDLE"

    def start(self):

        if self.state == "INSPECTION_READY":
            return

        self.running = True

        if self.ir_triggered:
            self.state = "APPROACHING_CAMERA"
        else:
            self.state = "MOVING"

    def stop(self):
        self.running = False
        self.state = "PAUSED"

    def trigger_ir(self):

        # Trigger only once per PCB
        if self.ir_triggered:
            return

        self.ir_triggered = True

        # Record encoder position at detection
        self.ir_position_mm = self.encoder_mm

        # Calculate planned stopping position
        self.target_stop_mm = (
            self.ir_position_mm + IR_TO_STOP_MM
        )

        # Simulate mechanical overshoot
        self.overshoot_mm = random.uniform(
            0.0,
            MAX_POSITION_ERROR_MM
        )

        self.actual_stop_mm = (
            self.target_stop_mm
            + self.overshoot_mm
        )

        self.state = "APPROACHING_CAMERA"

    def update(self, dt):

        if not self.running:
            return 0.0

        # Calculate movement in millimetres
        distance_mm = BELT_SPEED_MM_S * dt

        # Prevent movement beyond stopping position
        if self.actual_stop_mm is not None:

            remaining_mm = max(
                0.0,
                self.actual_stop_mm - self.encoder_mm
            )

            distance_mm = min(
                distance_mm,
                remaining_mm
            )

        self.encoder_mm += distance_mm

        # Automatically stop at inspection station
        if self.actual_stop_mm is not None:

            if self.encoder_mm >= self.actual_stop_mm:

                self.running = False
                self.state = "INSPECTION_READY"

        return distance_mm


# Independent conveyor test
if __name__ == "__main__":

    conveyor = Conveyor()

    print("INSPECTRA Conveyor Test")
    print("-----------------------")

    conveyor.start()

    # Simulate movement for one second
    for _ in range(100):
        conveyor.update(0.01)

    print(
        f"IR detected at: "
        f"{conveyor.encoder_mm:.2f} mm"
    )

    conveyor.trigger_ir()

    print(
        f"Target stop: "
        f"{conveyor.target_stop_mm:.2f} mm"
    )

    print(
        f"Overshoot: "
        f"{conveyor.overshoot_mm:.2f} mm"
    )

    while conveyor.running:
        conveyor.update(0.01)

    print(
        f"Actual stop: "
        f"{conveyor.encoder_mm:.2f} mm"
    )

    print(f"Final state: {conveyor.state}")

    assert 0 <= conveyor.overshoot_mm <= MAX_POSITION_ERROR_MM

    assert abs(
        conveyor.encoder_mm - conveyor.actual_stop_mm
    ) < 0.000001

    assert not conveyor.running

    assert conveyor.state == "INSPECTION_READY"

    print("-----------------------")
    print("Conveyor test passed!")
