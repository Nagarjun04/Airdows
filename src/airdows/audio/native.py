"""Quantize the final stereo mix once for native WASAPI integer devices."""

import numpy as np

from .drift import BLOCK_SIZE


class IntegerOutput:
    """Convert after gain, EQ and peak protection, keeping native samples exact."""

    def __init__(self, render, bits):
        self.render = render
        self.bits = bits
        self.scale = 1 << (bits - 1)
        self.mix = np.empty((BLOCK_SIZE, 2), np.float32)
        self.scaled = np.empty_like(self.mix, dtype=np.float64)
        self.words = np.empty_like(self.mix, dtype="<i4")
        self._rng = np.random.default_rng()
        self.noise = np.empty((2, BLOCK_SIZE, 2), np.float64)

    def __call__(self, outdata, frames, time_info, status):
        mix = self.mix[:frames]
        scaled = self.scaled[:frames]
        words = self.words[:frames]
        if frames > BLOCK_SIZE:
            mix = np.empty((frames, 2), np.float32)
            scaled = np.empty_like(mix, dtype=np.float64)
            words = np.empty_like(mix, dtype="<i4")
        self.render(mix, frames, time_info, status)
        # Float64 also represents +2**31 - 1 exactly at the upper clamp.
        np.multiply(mix, self.scale, out=scaled, dtype=np.float64)
        if self.bits == 24 and np.any(scaled != np.rint(scaled)):
            # TPDF dither only when precision would actually be discarded.
            # Exact native PCM, silence and mute remain noise-free.
            noise = self.noise if frames <= BLOCK_SIZE else np.empty((2, frames, 2))
            self._rng.random(out=noise)
            np.add(scaled, noise[0, :frames] - noise[1, :frames], out=scaled, where=mix != 0)
        np.rint(scaled, out=scaled)
        np.clip(scaled, -self.scale, self.scale - 1, out=scaled)
        if self.bits == 24:
            words[:] = scaled
            packed = np.frombuffer(outdata, np.uint8).reshape(-1, 3)
            packed[:] = words.view(np.uint8).reshape(-1, 4)[:, :3]
        else:
            outdata[:] = scaled
