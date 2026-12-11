"""Use detector results for fixed-speed, one-axis game controls."""

import math
import time

from motion import dot, match_direction, subtract

VERTICAL_TESTS = ("vertical", "elevation", "tilt", "rotation", "wrist")
GAME_DIRECTION = {"up": -1, "left": -1, "down": 1, "right": 1}
WRIST_DIRECTION = {"extension": -1, "flexion": 1}
DIRECT_GYRO_TESTS = ("rotation", "tilt")


def calibration_ready(detector):
    return bool(
        detector and (detector.model or detector.wrist_model) and not detector.calibration
        and (not detector.gate_enabled or detector.threshold is not None)
    )


class GameInput:
    def __init__(self, vertical):
        self.vertical = vertical
        self.start_tick = vertical.tick
        self.last_tick = vertical.tick
        self.last_sample = time.monotonic()
        self.direct_gyro = vertical.test in DIRECT_GYRO_TESTS
        self.direction = None
        self.gate_enabled = vertical.gate_enabled

    def gate_open(self):
        detector = self.vertical
        if not detector.gate_enabled:
            return True
        threshold = detector.effective_threshold
        return bool(detector.gate and threshold is not None and detector.rms is not None and detector.rms >= threshold)

    def update(self, row, now):
        detector = self.vertical
        if not detector.is_wrist and not all(math.isfinite(value) for value in row[10:16]):
            return
        self.last_sample = now
        if detector.tick == self.last_tick:
            return
        self.last_tick = detector.tick
        if self.gate_enabled != detector.gate_enabled:
            self.gate_enabled = detector.gate_enabled
            self.direction = None
            self.start_tick = detector.tick - 1
        if not calibration_ready(detector):
            return
        if detector.gate_enabled:
            if not self.gate_open():
                self.direction = None
                return
            if self.direction is not None:
                return
        elif not self.direct_gyro:
            return

        direction = self.fresh_direction(row)
        if direction is not None:
            self.direction = direction

    def fresh_direction(self, row):
        detector = self.vertical
        if self.direct_gyro:
            model = detector.model
            omega = subtract(row[13:16], detector.gravity.bias)
            return match_direction(model, detector.directions, omega, dot(omega, model.axis))
        if detector.is_wrist:
            if detector.wrist_sample_tick == detector.tick and detector.prediction_candidate in WRIST_DIRECTION:
                return detector.prediction_candidate
        elif detector.event_tick == detector.tick:
            return detector.last_event
        return None

    def status(self):
        detector = self.vertical
        if not calibration_ready(detector) or time.monotonic() - self.last_sample >= .5:
            return {"ready": False, "y": 0}
        if detector.gate_enabled != self.gate_enabled or not self.gate_open():
            return {"ready": True, "y": 0}

        if detector.gate_enabled:
            directions = WRIST_DIRECTION if detector.is_wrist else GAME_DIRECTION
            y = directions.get(self.direction, 0)
        elif self.direct_gyro:
            y = GAME_DIRECTION.get(self.direction, 0)
        elif detector.event_tick <= self.start_tick:
            y = 0
        elif detector.is_wrist:
            y = WRIST_DIRECTION.get(detector.prediction, 0)
        else:
            y = GAME_DIRECTION.get(detector.last_event, 0)
        return {"ready": True, "y": y}
