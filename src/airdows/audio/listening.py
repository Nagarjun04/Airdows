"""Stereo listening effects. State advances only for frames handed to the DAC."""

import math

import numpy as np


class Listening:
    def __init__(self, rate):
        self.rate = rate
        self.bass = self._pole(120, 0)
        self.feed = self._pole(700, round(rate * 0.00028))
        self.past = np.zeros((max(len(self.feed), len(self.bass)) - 1, 2), np.float32)
        self.reset()

    def _pole(self, hz, delay):
        t = np.arange(math.ceil(5 * self.rate / (2 * math.pi * hz)))
        weights = np.exp(-2 * math.pi * hz * t / self.rate)
        return np.pad(weights / weights.sum(), (delay, 0)).astype(np.float32)

    def reset(self):
        self.past.fill(0)
        self.power = self.ratio = 0.0
        self.level_db = 0.0
        self.mix = 0.0
        self.reference = 1.0
        self.adjusted = 1.0
        self.bass_mix = self.feed_mix = 0.0

    def ramp(self, key, goal, n, length, seconds):
        old = getattr(self, key)
        change = (goal - old) * min(1.0, n / (self.rate * seconds))
        if abs(goal - old) < 0.00001:
            setattr(self, key, goal)
            return goal
        setattr(self, key, old + change)
        return old + np.minimum(np.arange(length, dtype=np.float32), n)[:, None] * (change / n)

    def process(self, wet, dry, n, settings, level):
        normalize, bass, crossfeed, compare = settings
        if not (
            normalize
            or bass
            or crossfeed
            or compare
            or self.level_db
            or self.mix
            or self.bass_mix
            or self.feed_mix
            or self.adjusted != 1
        ):
            return wet
        size = len(wet)
        elapsed = n / self.rate
        energy = float(np.mean(wet[:n] ** 2, dtype=np.float64))
        # Gate silence. Slow positive gain and faster attenuation follow the
        # programme, never trying to undo the user's volume or phone mute.
        if energy > 1e-6:
            if not self.power:
                self.power = energy
            self.power += (energy - self.power) * (1 - math.exp(-elapsed / 1.6))
        db = 10 * math.log10(max(1e-12, self.power))
        target = max(-9.0, min(6.0, -18 - db)) if normalize and self.power else 0.0
        gain_db = self.ramp(
            "level_db",
            target,
            n,
            size,
            0.08 if not normalize else (1.2 if target > self.level_db else 0.25),
        )
        if bass or crossfeed or self.bass_mix or self.feed_mix:
            source = np.concatenate((self.past, wet))
            self.past[:] = source[n : n + len(self.past)]

            def lowpass(kernel):
                return np.column_stack([np.convolve(c, kernel, "valid")[-size:] for c in source.T])

            amount = np.clip((-db - 12 - 20 * math.log10(max(0.01, level))) / 30, 0, 1) if bass else 0.0
            strength = self.ramp("bass_mix", float(amount) * 0.58, n, size, 0.07)
            feed = self.ramp("feed_mix", 0.18 if crossfeed else 0.0, n, size, 0.03)
            if bass or self.bass_mix:
                wet += lowpass(self.bass) * strength
            if crossfeed or self.feed_mix:
                wet += (lowpass(self.feed)[:, ::-1] - wet) * feed
        wet *= 10 ** (gain_db / 20)
        if compare or self.mix or self.adjusted != 1:
            raw = float(np.mean(dry[:n] ** 2, dtype=np.float64))
            if raw > 1e-6:
                ratio = min(32.0, max(0.03, math.sqrt(float(np.mean(wet[:n] ** 2)) / raw)))
                self.ratio = (
                    self.ratio + (ratio - self.ratio) * (1 - math.exp(-elapsed / 0.5))
                    if self.ratio
                    else ratio
                )
            # Match by attenuating the louder side, never raising either one.
            ratio = self.ratio or 1.0
            a = self.ramp("reference", min(1.0, ratio), n, size, 0.04)
            b = self.ramp("adjusted", min(1.0, 1 / ratio) if compare else 1.0, n, size, 0.04)
            mix = self.ramp("mix", float(compare == "Original"), n, size, 0.01)
            wet *= b * (1 - mix)
            wet += dry * (a * mix)
        return wet
