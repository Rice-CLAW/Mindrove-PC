"""Wrist EMG classes learned from labeled repetitions."""

import math
from statistics import mean

WRIST_LABELS = ("rest", "flexion", "extension")


def wrist_features(channels):
    features = []
    for values in channels:
        center = sum(values) / len(values)
        rms = math.sqrt(sum((value - center) ** 2 for value in values) / len(values))
        wavelength = sum(abs(b - a) for a, b in zip(values, values[1:])) / (len(values) - 1)
        features.extend((math.log1p(rms), math.log1p(wavelength)))
    return features


class WristModel:
    def __init__(self, repetitions):
        self.centers = {}
        variances = []
        for label in WRIST_LABELS:
            # Each timed repetition contributes windows sampled at the same cadence.
            windows = [window for rep in repetitions[label] for window in rep]
            self.centers[label] = [mean(column) for column in zip(*windows)]
            variances.extend([
                [(value - center) ** 2 for value, center in zip(window, self.centers[label])]
                for window in windows
            ])
        pooled = [mean(column) for column in zip(*variances)]
        common = mean(pooled)
        self.scales = [.8 * variance + .2 * common + .025 for variance in pooled]

    def classify(self, feature):
        distances = sorted(
            (sum((a - b) ** 2 / scale for a, b, scale in zip(feature, center, self.scales)), label)
            for label, center in self.centers.items()
        )
        best, label = distances[0]
        next_best, _ = distances[1]
        # A relative distance margin is useful for rejecting borderline windows.
        margin = (next_best - best) / max(next_best, 1e-9)
        if margin < .12:
            return "uncertain", margin
        return label, margin

    @classmethod
    def fit(cls, repetitions):
        scores = []
        for label in WRIST_LABELS:
            for index, held_out in enumerate(repetitions[label]):
                train = repetitions | {label: repetitions[label][:index] + repetitions[label][index + 1:]}
                model = cls(train)
                scores.append(mean(model.classify(window)[0] == label for window in held_out))
        return cls(repetitions), mean(scores)
