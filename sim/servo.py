
from sim.config import (
    SERVO_OUT_TIME,
    SERVO_RETURN_TIME
)


class ServoController:

    def __init__(self):

        self.reset()

    def reset(self):

        self.state = "IDLE"

        self.decision = None

        self.tray = None

        self.extension = 0.0

        self.elapsed = 0.0

        self.board_rejected = False

    @property
    def busy(self):

        return self.state in (
            "EXTENDING",
            "RETURNING"
        )

    @property
    def completed(self):

        return self.state == "SORT_COMPLETE"

    def start(self, decision):

        if self.state != "IDLE":

            raise RuntimeError(
                "Reset servo before starting"
            )

        if decision not in (
            "PASS",
            "FAIL",
            "REVIEW"
        ):

            raise ValueError(
                f"Invalid decision: {decision}"
            )

        self.decision = decision

        self.elapsed = 0.0

        if decision == "PASS":

            self.tray = "PASS"

            self.state = "SORT_COMPLETE"

            print(
                "PASS: Board continues on conveyor"
            )

        else:

            self.tray = "FAIL"

            self.state = "EXTENDING"

            print(
                f"{decision}: Servo rejection started"
            )

    def update(self, dt):

        if dt < 0:
            raise ValueError(
                "Time step cannot be negative"
            )

        remaining = dt

        while remaining > 0 and self.busy:

            if self.state == "EXTENDING":

                duration = SERVO_OUT_TIME

                consumed = min(
                    remaining,
                    duration - self.elapsed
                )

                self.elapsed += consumed

                remaining -= consumed

                self.extension = min(
                    1.0,
                    self.elapsed / duration
                )

                if self.elapsed >= duration:

                    self.extension = 1.0

                    self.board_rejected = True

                    self.elapsed = 0.0

                    self.state = "RETURNING"

            elif self.state == "RETURNING":

                duration = SERVO_RETURN_TIME

                consumed = min(
                    remaining,
                    duration - self.elapsed
                )

                self.elapsed += consumed

                remaining -= consumed

                self.extension = max(
                    0.0,
                    1.0 - self.elapsed / duration
                )

                if self.elapsed >= duration:

                    self.extension = 0.0

                    self.state = "SORT_COMPLETE"

                    print(
                        "Servo returned. "
                        "Rejection complete."
                    )


if __name__ == "__main__":

    servo = ServoController()

    for decision in (
        "PASS",
        "FAIL",
        "REVIEW"
    ):

        servo.reset()

        servo.start(decision)

        elapsed = 0.0

        while (
            not servo.completed
            and elapsed < 10.0
        ):

            servo.update(0.01)

            elapsed += 0.01

        assert servo.completed

        assert servo.extension == 0.0

        assert servo.tray == (
            "PASS"
            if decision == "PASS"
            else "FAIL"
        )

        assert servo.board_rejected == (
            decision != "PASS"
        )

        print(
            f"{decision} -> {servo.tray} | "
            f"Servo time: {elapsed:.2f}s"
        )

    print("All servo tests passed!")
