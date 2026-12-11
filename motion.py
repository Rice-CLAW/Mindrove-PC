"""Session-local EMG gate and body-relative forearm motion detection."""

import math
from collections import deque
from dataclasses import dataclass
from itertools import combinations
from statistics import median

from wrist import WRIST_LABELS, WristModel, wrist_features

IMU_HZ = 50
WINDOW_SECONDS = 0.15
TEST_DIRECTIONS = {
    "anterior_dorsal": ("anterior", "dorsal"),
    "tilt": ("up", "down"),
    "elevation": ("up", "down"),
    "vertical": ("up", "down"),
    "rotation": ("left", "right"),
}
TESTS = (*TEST_DIRECTIONS, "wrist")
DIRECTION_MARGIN = .075
MOTION_COLUMNS = (
    "emg_rms_uv", "emg_threshold_uv", "emg_gate_open", "anterior_accel_g", "motion_event",
    "motion_source", "anterior_angular_velocity_dps",
    "motion_test", "test_result", "test_angular_velocity_dps",
    "emg_gate_enabled", "emg_threshold_percent", "emg_calibrated_threshold_uv",
    "vertical_accel_g", "forearm_elevation_deg", "forearm_elevation_change_deg",
)


def dot(a, b):
    return sum(x * y for x, y in zip(a, b))


def subtract(a, b):
    return tuple(x - y for x, y in zip(a, b))


def cross(a, b):
    ax, ay, az = a
    bx, by, bz = b
    return (ay * bz - az * by, az * bx - ax * bz, ax * by - ay * bx)


def elevation_angle(forearm_axis, up):
    return math.degrees(math.asin(max(-1.0, min(1.0, dot(forearm_axis, up)))))


def magnitude(a):
    return math.sqrt(dot(a, a))


def unit(a):
    size = magnitude(a)
    if size < 1e-9:
        raise ValueError("Calibration could not find a consistent direction. Repeat the movement trials.")
    return tuple(x / size for x in a)


def mean(vectors):
    return tuple(sum(axis) / len(vectors) for axis in zip(*vectors))


def percentile(values, fraction):
    sorted_values = sorted(values)
    return sorted_values[round(fraction * (len(sorted_values) - 1))]


@dataclass
class DirectionModel:
    source: str
    axis: tuple
    templates: dict
    minimums: dict
    score: float


def train_direction_model(source, trials, noise):
    directions = tuple(trials)
    normalized = {}
    matching = {}
    templates = {}
    for direction in directions:
        vectors = trials[direction]
        if len(vectors) < 2:
            return None, f"too few clear {direction} movements"
        units = [unit(vector) for vector in vectors]
        first, second = max(combinations(units, 2), key=lambda pair: dot(*pair))
        if dot(first, second) < .7:
            return None, f"the {direction} trials varied too much"
        center = unit(mean([first, second]))
        matching[direction] = [vector for vector in vectors if dot(center, unit(vector)) >= .85]
        normalized[direction] = [unit(vector) for vector in matching[direction]]
        templates[direction] = unit(mean(normalized[direction]))

    anterior, dorsal = (templates[name] for name in directions)
    separation = subtract(anterior, dorsal)
    angle = round(math.degrees(math.acos(max(-1, min(1, dot(anterior, dorsal))))))
    if magnitude(separation) < 2 * DIRECTION_MARGIN:
        return None, f"directions overlap ({angle}° apart)"

    # Ask each retained repetition to match a center learned from the others.
    # Scoring against the normalized separating axis measures distance from the
    # decision boundary even when the template directions are close together.
    scores = []
    for direction, other in (directions, directions[::-1]):
        vectors = normalized[direction]
        for i, vector in enumerate(vectors):
            center = unit(mean(vectors[:i] + vectors[i + 1:]))
            split = subtract(center, templates[other])
            score = dot(vector, unit(split)) if magnitude(split) > 1e-9 else 0
            scores.append(score)
    if min(scores) < DIRECTION_MARGIN:
        return None, f"directions overlap across repetitions ({angle}° apart)"

    minimums = {
        name: max(noise, .4 * median([dot(vector, templates[name]) for vector in vectors]))
        for name, vectors in matching.items()
    }
    return DirectionModel(source, unit(separation), templates, minimums, min(scores)), ""


def match_direction(model, directions, motion, projection):
    direction = directions[0 if projection > 0 else 1]
    size = magnitude(motion)
    if (
        dot(motion, model.templates[direction]) < max(model.minimums[direction], .63 * size)
        or abs(projection) < DIRECTION_MARGIN * size
    ):
        return None
    return direction


class GravityFilter:
    def __init__(self):
        self.gravity = None
        self.bias = (0, 0, 0)
        self.strength = 1.0
        self.recent = deque(maxlen=3)

    def update(self, acceleration, gyro, correct=True):
        size = magnitude(acceleration)
        if self.gravity is None:
            if 0.8 <= size <= 1.2:
                self.gravity = unit(acceleration)
            return (0, 0, 0)

        # A rotating sensor sees the gravity vector move in the opposite direction.
        x, y, z = (math.radians(v) / IMU_HZ for v in subtract(gyro, self.bias))
        a, b, c = self.gravity
        predicted = unit((a - y * c + z * b, b - z * a + x * c, c - x * b + y * a))
        residual = subtract(acceleration, predicted)
        if correct and 0.9 < size < 1.1 and magnitude(residual) < 0.12 and magnitude(subtract(gyro, self.bias)) < 15:
            predicted = unit(tuple(0.97 * p + 0.03 * m / size for p, m in zip(predicted, acceleration)))
        self.gravity = predicted
        self.recent.append(subtract(acceleration, self.gravity))
        return mean(self.recent)


class VerticalGesture:
    """Recognize one acceleration onset and suppress its braking lobe."""

    def __init__(self):
        self.reset()

    def reset(self):
        self.sign = 0
        self.quiet = 0
        self.age = 0
        self.candidate = 0
        self.count = 0
        self.impulse = 0.0
        self.peak = 0.0

    def update(self, acceleration, minimums):
        quiet = abs(acceleration) < .55 * min(minimums.values())
        if self.sign:
            self.age += 1
            self.impulse += self.sign * acceleration / IMU_HZ
            self.peak = max(self.peak, self.impulse)
            self.quiet = self.quiet + 1 if quiet else 0
            # Reset only after braking and a quiet interval. A time limit stops
            # integration error from locking the detector after an uneven stop.
            stopped = self.impulse <= max(.004, .35 * self.peak)
            if self.quiet >= 9 and (stopped or self.age >= 2 * IMU_HZ):
                self.sign = 0
                self.count = 0
            return None

        sign = 1 if acceleration > 0 else -1
        direction = "up" if sign > 0 else "down"
        if quiet:
            self.quiet += 1
        elif self.quiet < 9:
            self.quiet = 0
        if self.quiet < 9 or abs(acceleration) < minimums[direction]:
            self.count = 0
            return None
        if sign != self.candidate or not self.count:
            self.count = 0
            self.impulse = 0.0
        self.candidate = sign
        self.count += 1
        self.impulse += abs(acceleration) / IMU_HZ
        if self.count < 3:
            return None
        self.sign = sign
        self.age = self.quiet = 0
        self.peak = self.impulse
        return direction


class ElevationGesture:
    """Use local rest poses so gestures may start at different elevations."""

    def __init__(self):
        self.rest = deque(maxlen=10)
        self.angle = None
        self.baseline = None
        self.latched = False
        self.candidate = None
        self.count = 0

    @property
    def change(self):
        return self.angle - self.baseline if self.angle is not None and self.baseline is not None else None

    def update(self, model, up, acceleration, gyro):
        self.angle = elevation_angle(model.axis, up)
        stationary = magnitude(gyro) < 1.8 and magnitude(subtract(acceleration, up)) < .10
        if stationary:
            self.rest.append(self.angle)
            self.count = 0
            if len(self.rest) == self.rest.maxlen:
                self.baseline = median(self.rest)
                self.latched = False
            return None

        self.rest.clear()
        if self.baseline is None or self.latched:
            return None
        change = self.change
        direction = "up" if change > 0 else "down"
        # The instantaneous elevation axis is perpendicular to both the
        # forearm and gravity. There is no stable axis exactly at vertical.
        elevation_axis = cross(model.axis, up)
        observable = magnitude(elevation_axis)
        sign = 1 if direction == "up" else -1
        if (
            abs(change) < model.minimums[direction] or observable < .10
            or sign * dot(gyro, elevation_axis) < 2 * observable
        ):
            self.count = 0
            return None
        self.count = self.count + 1 if self.candidate == direction else 1
        self.candidate = direction
        if self.count < 3:
            return None
        self.latched = True
        return direction


class Calibration:
    READY_SECONDS = 2.5

    def __init__(self, start_tick, test, use_gate, emg_only=False):
        self.emg_only = emg_only
        self.wrist = test == "wrist" and not emg_only
        self.vertical = test == "vertical" and not emg_only
        self.elevation = test == "elevation" and not emg_only
        self.ready_acceleration = deque(maxlen=round(1.0 * IMU_HZ))
        self.level_up = None
        self.elevation_rest_strength = 1.0
        self.elevation_examples = {"up": [], "down": []}
        self.directions = TEST_DIRECTIONS.get(test, ())
        self.steps = ("rest",) + (("activate",) if use_gate else ()) + self.directions * 3
        if self.wrist:
            self.steps = (("emg_rest", "activate") if use_gate else ()) + WRIST_LABELS * 4
        elif self.emg_only:
            self.steps = ("emg_rest", "activate")
        self.repetitions = {label: [] for label in WRIST_LABELS}
        self.step = 0
        self.start_tick = start_tick
        self.samples = []
        self.notice = ""
        sources = {
            "anterior_dorsal": ("accelerometer", "gyroscope"),
            "vertical": ("vertical_accel",),
        }.get(test, ("gyroscope",))
        self.trials = {source: {direction: [] for direction in self.directions} for source in sources}
        self.noise = {}
        self.threshold = None

    @property
    def task(self):
        return self.steps[self.step]

    @property
    def duration(self):
        if self.task in ("emg_rest", "activate"):
            return 3
        if self.elevation and self.task in self.directions:
            return 4
        if self.task == "rest" or self.vertical:
            return 3
        return 2.3 if self.wrist else 1.8

    def elapsed(self, tick):
        return (tick - self.start_tick) / IMU_HZ

    def collect(self, tick, rms, linear, acceleration, gyro, gravity, feature=None):
        elapsed = self.elapsed(tick)
        if elapsed < self.READY_SECONDS:
            if self.elevation and self.task in self.directions:
                self.ready_acceleration.append((acceleration, gyro))
            return None
        if elapsed < self.READY_SECONDS + self.duration:
            self.samples.append((rms, linear, acceleration, gyro, feature))
            return None

        task = self.task
        if len(self.samples) < IMU_HZ * self.duration * .85:
            raise ValueError("Too few valid samples. Keep the band connected and recalibrate.")
        if task == "emg_rest":
            self.rest_rms = percentile([s[0] for s in self.samples], .95)
        elif task == "activate":
            active = percentile([s[0] for s in self.samples], .65)
            if active >= self.rest_rms + max(1.5, .25 * self.rest_rms):
                self.threshold = self.rest_rms + .32 * (active - self.rest_rms)
        elif self.wrist:
            features = [s[4] for s in self.samples[30:] if s[4] is not None]
            if len(features) < 12:
                raise ValueError("Too few EMG windows. Keep the band connected and recalibrate.")
            self.repetitions[task].append(features)
        elif task == "rest":
            self.rest_rms = percentile([s[0] for s in self.samples], .95)
            quiet = [sample for sample in self.samples if magnitude(sample[3]) <= 12]
            baseline = quiet or self.samples
            noise = 2.8 * percentile([magnitude(sample[1]) for sample in baseline], .95)
            self.noise["accelerometer"] = min(.18, max(.035, noise))
            if quiet:
                gravity.bias = mean([sample[3] for sample in quiet])
            if self.elevation:
                start = mean([sample[2] for sample in baseline])
                if .8 <= magnitude(start) <= 1.2:
                    self.level_up = unit(start)
                    self.elevation_rest_strength = median([magnitude(sample[2]) for sample in baseline])
                else:
                    self.samples.clear()
                    self.start_tick = tick
                    self.notice = "Hold your forearm roughly level and still for the gravity reference."
                    return None
            if self.vertical:
                gravity.strength = median([magnitude(sample[2]) for sample in baseline])
                values = [sample[1][0] for sample in baseline]
                center = median(values)
                deviation = median([abs(value - center) for value in values])
                self.noise["vertical_accel"] = min(.09, max(.014, 5 * deviation))
            gyro_noise = 2.8 * percentile([magnitude(subtract(sample[3], gravity.bias)) for sample in baseline], .95)
            self.noise["gyroscope"] = min(25, max(7, gyro_noise))
            # Reinitialize from the current orientation during the next countdown.
            gravity.gravity = None
            gravity.recent.clear()
        elif self.elevation:
            example, reason = self.elevation_trial(gravity.bias)
            if example is None:
                self.samples.clear()
                self.ready_acceleration.clear()
                self.start_tick = tick
                self.notice = reason
                return None
            self.elevation_examples[task].append(example)
        elif self.vertical:
            source = "vertical_accel"
            direction, strength = self.vertical_trial([sample[1][0] for sample in self.samples], self.noise[source])
            if direction != task:
                self.samples.clear()
                self.start_tick = tick
                wanted = "lift" if task == "up" else "drop"
                if direction:
                    observed = "lift" if direction == "up" else "drop"
                    self.notice = f"That looked like a {observed}. Repeat the {wanted} and hold at the end."
                else:
                    self.notice = f"No clear {wanted} yet. Start still, move once, then hold until the countdown."
                return None
            self.trials[source][task].append(strength)
        else:
            signals = {
                "accelerometer": [sample[1] for sample in self.samples],
                "gyroscope": [subtract(sample[3], gravity.bias) for sample in self.samples],
            }
            for source in self.trials:
                onset = self.first_motion(signals[source], self.noise[source])
                if onset is not None:
                    self.trials[source][task].append(onset)
        self.samples.clear()
        self.ready_acceleration.clear()
        self.notice = ""
        if self.step + 1 == len(self.steps):
            if self.emg_only:
                return self.threshold, None
            if self.wrist:
                return self.threshold, WristModel.fit(self.repetitions)
            if self.elevation:
                return self.threshold, self.elevation_model()
            return self.threshold, self.vertical_model() if self.vertical else self.direction_model()
        self.step += 1
        self.start_tick = tick
        return None

    @staticmethod
    def first_motion(vectors, noise):
        for window in zip(vectors, vectors[1:], vectors[2:]):
            lengths = [magnitude(vector) for vector in window]
            if min(lengths) < noise:
                continue
            onset = mean(window)
            if magnitude(onset) >= .85 * sum(lengths) / len(window):
                return onset
        return None

    def elevation_reference(self, frames, bias, latest):
        # An endpoint is a short stable window, selected from the nearby poses
        # so that one noisy or incomplete frame does not reject the trial.
        width = 7
        observed = []
        for acceleration, gyro in frames:
            size = magnitude(acceleration)
            if abs(size - self.elevation_rest_strength) <= .18 and size > .5:
                observed.append((unit(acceleration), magnitude(subtract(gyro, bias))))
            else:
                observed.append(None)
        frame_starts = range(len(observed) - width + 1)
        for i in reversed(frame_starts) if latest else frame_starts:
            window = observed[i:i + width]
            if any(frame is None for frame in window):
                continue
            vectors, rates = zip(*window)
            if median(rates) > 14:
                continue
            center = unit(mean(list(vectors)))
            if max(magnitude(subtract(vector, center)) for vector in vectors) <= .04:
                return center
        return None

    def elevation_trial(self, bias):
        frames = [(sample[2], sample[3]) for sample in self.samples]
        start = self.elevation_reference(list(self.ready_acceleration), bias, latest=True)
        if start is None:
            start = self.elevation_reference(frames[:round(.32 * IMU_HZ)], bias, latest=False)
        if start is None:
            return None, "Starting pose unclear. Hold still for the last part of the countdown."
        end = self.elevation_reference(frames[-round(1.0 * IMU_HZ):], bias, latest=True)
        if end is None:
            return None, "End position unclear. Finish the motion sooner and hold at the end."

        gravity_axis = cross(end, start)
        change = math.degrees(math.atan2(magnitude(gravity_axis), dot(start, end)))
        if change < 3:
            return None, f"Only {change:.1f}° of angle change. Raise or lower the hand end a little farther and hold."

        rates = [subtract(gyro, bias) for _, gyro in frames]
        rates = [rate for rate in rates if magnitude(rate) >= 2]
        turn = tuple(sum(column) / IMU_HZ for column in zip(*rates)) if rates else (0, 0, 0)
        net = magnitude(turn)
        travelled = sum(map(magnitude, rates)) / IMU_HZ
        if travelled > 8 and net < .4 * travelled:
            return None, "The movement doubled back. Lift or lower once, then wait for the countdown before returning."
        # Gravity supplies an independent axis estimate for small or slow arcs
        # when the net gyroscope turn would be too weak to fit reliably.
        axis = unit(gravity_axis)
        if net < 3.5 or dot(turn, axis) < .55 * net:
            turn = tuple(change * value for value in axis)
        return (turn, start, end), ""

    def elevation_model(self):
        # Functional calibration supplies a hinge axis. The gravity vector
        # in the roughly level starting pose supplies the second axis.
        trials = {name: [sample[0] for sample in examples]
                  for name, examples in self.elevation_examples.items()}
        hinge, reason = train_direction_model("gravity_elevation", trials, 0)
        if hinge is None:
            raise ValueError(f"Elevation calibration: {reason}. Repeat with one lift or drop per trial and keep the forearm twist steady.")
        forward = cross(self.level_up, hinge.axis)
        if magnitude(forward) < .65:
            raise ValueError("The calibrated rotation was too close to vertical. Start with your forearm roughly level.")
        forearm = unit(forward)
        minimums = {}
        for name, sign in (("up", 1), ("down", -1)):
            changes = [sign * (elevation_angle(forearm, end) - elevation_angle(forearm, start))
                       for _, start, end in self.elevation_examples[name]]
            usable = [change for change in changes if change >= 3]
            if len(usable) < 2:
                raise ValueError(f"Too few clear {name} elevation changes. Move at the elbow and hold the end position.")
            minimums[name] = max(2.5, min(12, .38 * median(usable)))
        return DirectionModel("gravity_elevation", forearm, {}, minimums, hinge.score)

    @staticmethod
    def vertical_trial(values, noise):
        # The prompted trial starts and ends at rest. Remove the offset at
        # the end, then constrain the integrated velocity to finish at zero.
        offset = median(values[-round(.24 * IMU_HZ):])
        acceleration = [value - offset for value in values]
        impulse = sum(acceleration)
        if abs(impulse) > .6 * sum(map(abs, acceleration)):
            return None, 0
        residual = impulse / len(acceleration)
        velocity = []
        speed = 0.0
        for value in acceleration:
            speed += (value - residual) / IMU_HZ
            velocity.append(speed)
        travel = sum(velocity) / IMU_HZ
        total_travel = sum(map(abs, velocity)) / IMU_HZ
        if abs(travel) < max(.0015, .52 * total_travel):
            return None, 0
        sign = 1 if travel > 0 else -1
        peak = max(range(len(velocity)), key=lambda i: sign * velocity[i])
        if peak < 2 or sign * velocity[peak] < max(.004, .08 * noise):
            return None, 0
        leading = [sign * value for value in acceleration[:peak + 1]]
        strength = max(median(window) for window in zip(leading, leading[1:], leading[2:]))
        if strength < max(.018, noise):
            return None, 0
        return ("up" if sign > 0 else "down"), strength

    def vertical_model(self):
        source = "vertical_accel"
        minimums = {
            direction: max(self.noise[source], .4 * median(strengths))
            for direction, strengths in self.trials[source].items()
        }
        return DirectionModel(source, (1, 0, 0), {}, minimums, 1.0)

    def direction_model(self):
        models = []
        failures = []
        for source, trials in self.trials.items():
            model, reason = train_direction_model(source, trials, self.noise[source])
            if model is not None:
                models.append(model)
            else:
                failures.append(f"{source.capitalize()}: {reason}")
        if not models:
            details = ". ".join(failures)
            raise ValueError(
                f"{details}. Repeat each motion from the same starting pose and hold at the end."
            )
        model = max(models, key=lambda candidate: candidate.score + (.03 if candidate.source == "accelerometer" else 0))
        return model

    def status(self, tick):
        elapsed = self.elapsed(tick)
        ready = elapsed < self.READY_SECONDS
        end = self.READY_SECONDS + (0 if ready else self.duration)
        return {
            "task": self.task, "ready": ready, "remaining": max(0, math.ceil(end - elapsed)),
            "step": self.step + 1, "steps": len(self.steps), "emg_only": self.emg_only,
            "notice": self.notice if ready else "",
        }


class MotionDetector:
    def __init__(self, sample_rate, test="anterior_dorsal", gate_enabled=None, threshold_percent=100):
        self.test = test
        self.directions = TEST_DIRECTIONS.get(test, ())
        self.gate_enabled = test == "anterior_dorsal" if gate_enabled is None else gate_enabled
        self.threshold_percent = threshold_percent
        self.is_wrist = test == "wrist"
        self.is_vertical = test == "vertical"
        self.is_elevation = test == "elevation"
        self.elevation_motion = ElevationGesture() if self.is_elevation else None
        self.vertical_motion = VerticalGesture() if self.is_vertical else None
        self.vertical_acceleration = deque(maxlen=3)
        self.wrist_model = None
        self.accuracy = None
        self.prediction = None
        self.prediction_candidate = None
        self.wrist_sample_tick = None
        self.prediction_count = 0
        self.step_size = sample_rate / IMU_HZ
        self.phase = 0
        self.tick = 0
        self.emg = deque(maxlen=round(sample_rate * (.25 if self.is_wrist else WINDOW_SECONDS)))
        self.gravity = GravityFilter()
        self.calibration = None
        self.calibration_error = ""
        self.model = None
        self.threshold = None
        self.gyro_recent = deque(maxlen=3)
        self.rms = None
        self.projection = None
        self.gate = False
        self.holdoff_until = 0
        self.latched = False
        self.quiet = 0
        self.candidate = None
        self.candidate_count = 0
        self.last_event = None
        self.event_tick = 0

    @property
    def effective_threshold(self):
        return None if self.threshold is None else self.threshold * self.threshold_percent / 100

    def configure_gate(self, enabled, percent):
        self.gate_enabled = enabled
        self.threshold_percent = percent
        self.gate = self.latched = False
        self.candidate_count = self.prediction_count = 0
        self.prediction = None

    def calibrate(self, emg_only=False):
        if emg_only and not (self.model or self.wrist_model):
            raise ValueError("Calibrate the movement test first.")
        self.calibration = Calibration(self.tick, self.test, self.gate_enabled, emg_only)
        self.calibration_error = ""
        if emg_only:
            return
        self.wrist_model = self.accuracy = self.prediction = self.prediction_candidate = None
        self.wrist_sample_tick = None
        self.prediction_count = 0
        self.model = self.threshold = self.projection = None
        self.gyro_recent.clear()
        self.gate = self.latched = False
        self.holdoff_until = 0
        self.quiet = self.candidate_count = 0
        self.last_event = None
        if self.vertical_motion:
            self.vertical_motion.reset()
        self.vertical_acceleration.clear()
        if self.is_elevation:
            self.elevation_motion = ElevationGesture()
        self.gravity = GravityFilter()

    def cancel(self):
        self.calibration = None

    def feed(self, row):
        channels = row[2:10]
        if all(map(math.isfinite, channels)):
            self.emg.append(channels)
        self.phase += 1
        event = None
        if self.phase >= self.step_size:
            self.phase -= self.step_size
            self.tick += 1
            if len(self.emg) == self.emg.maxlen and (self.is_wrist or all(map(math.isfinite, row[10:16]))):
                event = self.update(tuple(row[10:13]), tuple(row[13:16]))
            else:
                self.quiet = self.candidate_count = 0
                if self.vertical_motion:
                    self.vertical_motion.count = self.vertical_motion.quiet = 0
        source = "emg" if self.wrist_model else self.model.source if self.model else None
        is_original = self.test == "anterior_dorsal"
        return (
            self.rms, self.effective_threshold,
            int(self.gate) if self.gate_enabled and self.threshold is not None else None,
            self.projection if is_original and source == "accelerometer" else None, event, source,
            self.projection if is_original and source == "gyroscope" else None,
            self.test, self.prediction if self.is_wrist else self.last_event,
            self.projection if not is_original and source == "gyroscope" else None,
            int(self.gate_enabled), self.threshold_percent, self.threshold,
            self.projection if self.is_vertical else None,
            self.elevation_motion.angle if self.is_elevation else None,
            self.elevation_motion.change if self.is_elevation else None,
        )

    def update(self, acceleration, gyro):
        # The mean of the per-channel AC powers removes electrode DC offsets.
        power = 0
        channels = list(zip(*self.emg))
        length = len(self.emg)
        for values in channels:
            average = sum(values) / length
            power += sum((value - average) ** 2 for value in values) / length
        self.rms = math.sqrt(power / 8)
        if self.is_wrist:
            linear = (0, 0, 0)
        elif self.is_vertical:
            # Project each sample into the same gravity frame before smoothing.
            correcting = not self.vertical_motion.sign and abs(magnitude(acceleration) - self.gravity.strength) < .035
            self.gravity.update(acceleration, gyro, correct=correcting)
            if self.gravity.gravity is not None:
                current = dot(acceleration, self.gravity.gravity) - self.gravity.strength
                self.vertical_acceleration.append(current)
            else:
                self.vertical_acceleration.clear()
            vertical = sum(self.vertical_acceleration) / max(1, len(self.vertical_acceleration))
            linear = (vertical, 0, 0)
        else:
            linear = self.gravity.update(acceleration, gyro)
        feature = wrist_features(channels) if self.is_wrist and self.tick % 4 == 0 else None
        if self.calibration:
            calibration = self.calibration
            try:
                result = calibration.collect(self.tick, self.rms, linear, acceleration, gyro, self.gravity, feature)
                if result is not None:
                    threshold, model = result
                    if threshold is not None:
                        self.threshold = threshold
                    elif self.gate_enabled:
                        self.calibration_error = "Active EMG overlapped with rest. Try calibrating the EMG gate again with a clear contraction."
                    if not calibration.emg_only:
                        if self.is_wrist:
                            self.wrist_model, self.accuracy = model
                        else:
                            self.model = model
                            self.gyro_recent.clear()
                    self.calibration = None
            except ValueError as exc:
                self.calibration_error = str(exc)
                self.calibration = None
            return None

        threshold = self.effective_threshold
        self.gate = self.gate_enabled and threshold is not None and self.rms >= threshold * (.7 if self.gate else 1)
        if self.is_wrist:
            if self.wrist_model and feature is not None:
                return self.classify_wrist(feature)
            return None
        if self.model is None:
            return None
        model = self.model
        if self.is_elevation:
            if self.gravity.gravity is None:
                return None
            direction = self.elevation_motion.update(
                model, self.gravity.gravity, acceleration, subtract(gyro, self.gravity.bias)
            )
            self.projection = self.elevation_motion.angle
            if direction and (self.gate or not self.gate_enabled):
                self.last_event, self.event_tick = direction, self.tick
                return direction
            return None
        if self.is_vertical:
            self.projection = linear[0]
            direction = self.vertical_motion.update(self.projection, model.minimums)
            if direction and (self.gate or not self.gate_enabled):
                self.last_event, self.event_tick = direction, self.tick
                return direction
            return None
        if model.source == "gyroscope":
            self.gyro_recent.append(subtract(gyro, self.gravity.bias))
            motion = mean(self.gyro_recent)
        else:
            motion = linear
        self.projection = dot(motion, model.axis)
        size = magnitude(motion)
        quiet = size < min(model.minimums.values()) * .65
        if quiet:
            self.quiet += 1
        elif self.quiet < 10:
            self.quiet = 0
        if self.tick < self.holdoff_until or self.quiet < 10:
            return None
        if self.latched:
            if not self.gate and quiet:
                self.latched = False
            return None

        direction = match_direction(model, self.directions, motion, self.projection)
        if direction is None:
            self.candidate_count = 0
            return None
        self.candidate_count = self.candidate_count + 1 if self.candidate == direction else 1
        self.candidate = direction
        if self.candidate_count < 3:
            return None
        self.quiet = self.candidate_count = 0
        self.holdoff_until = self.tick + 25
        if self.gate or not self.gate_enabled:
            self.latched = self.gate_enabled and self.test == "anterior_dorsal"
            self.last_event, self.event_tick = direction, self.tick
            return direction
        return None

    def classify_wrist(self, feature):
        self.wrist_sample_tick = self.tick
        candidate, _ = self.wrist_model.classify(feature)
        if candidate in ("flexion", "extension") and self.gate_enabled and not self.gate:
            candidate = "gated"
        self.prediction_count = self.prediction_count + 1 if candidate == self.prediction_candidate else 1
        self.prediction_candidate = candidate
        if self.prediction_count >= 2 and candidate != self.prediction:
            self.prediction = candidate
            self.event_tick = self.tick
            return candidate
        return None

    def status(self):
        return {
            "test": self.test, "accuracy": self.accuracy, "prediction": self.prediction,
            "calibrated": self.model is not None or self.wrist_model is not None,
            "source": "emg" if self.wrist_model else self.model.source if self.model else None,
            "calibration": self.calibration.status(self.tick) if self.calibration else None,
            "error": self.calibration_error, "rms": self.rms, "threshold": self.effective_threshold,
            "calibrated_threshold": self.threshold,
            "projection": self.projection, "gate": self.gate,
            "elevation_change": self.elevation_motion.change if self.is_elevation else None,
            "direction": self.last_event if self.tick - self.event_tick < IMU_HZ else None,
            "last_event": self.last_event,
        }
