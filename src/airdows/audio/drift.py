"""Small, continuous playback-clock corrections at the output sample rate."""

import math

import numpy as np

BLOCK_SIZE = 512
_PAST = 31
_PHASES = 2048
_MAX_PREVIEW = 1024
_SAMPLES = np.arange(BLOCK_SIZE + _MAX_PREVIEW)


def _kernel():
    frac = np.arange(_PHASES + 1, dtype=np.float64)[:, None] / _PHASES
    taps = np.sinc(np.arange(64) - _PAST - frac) * np.kaiser(64, 10)
    return (taps / taps.sum(axis=1, keepdims=True)).astype(np.float32)


_TAPS = _kernel()
_DIFFERENCE = np.diff(_TAPS, axis=0)


class ClockSlew:
    """Read slightly faster or slower while keeping both channels in phase.

    The integer read position stays in the player's queue. A fractional
    position and the past 31 unprocessed frames persist across callbacks.
    """

    def __init__(self):
        self._buffer = np.zeros((BLOCK_SIZE + _MAX_PREVIEW + 67, 2), np.float32)
        self.reset()

    def reset(self):
        self._buffer[:_PAST] = 0
        self.phase = self.speed = 0.0
        self._ready = False

    def remember(self, samples):
        self.reset()
        if len(samples) >= _PAST:
            self._buffer[:_PAST] = samples[-_PAST:]
            self._ready = True

    def render(self, target, error_seconds, read, preview, available):
        """Render one block and as much continuous limiter preview as possible."""
        if not self._ready:
            return False
        # Ignore the last millisecond of callback jitter. Beyond that, steer
        # toward the sender over several seconds, changing at most 12 ppm
        # per callback. If idle, settle gently back onto a whole sample.
        excess = max(0.0, abs(error_seconds) - 0.001)
        wanted = -math.copysign(min(0.001, excess * 0.25), error_seconds)
        self.speed += max(-12e-6, min(12e-6, wanted - self.speed))
        delta = self.speed * BLOCK_SIZE
        if not delta:
            if not self.phase:
                return False
            delta = max(-0.04, min(0.04, round(self.phase) - self.phase))

        advance = math.floor(self.phase + delta)
        count = BLOCK_SIZE + advance
        source = self._buffer
        read(count, source[_PAST : _PAST + count])
        # The limiter must see the same fractional clock position as the
        # music. Splicing uncorrected PCM onto a shifted block would create
        # a false intersample peak at every boundary, especially on treble.
        size = min(len(target), available - 34)
        preview(source[_PAST + count : size + 65])

        # Interpolate adjacent sinc kernels to avoid quantizing the phase.
        position = self.phase + _SAMPLES[:size] * (1 + delta / BLOCK_SIZE)
        base = position.astype(np.intp)
        index = (position - base) * _PHASES
        phase = index.astype(np.intp)
        blend = (index - phase).astype(np.float32)[:, None]
        weights = _TAPS[phase] + blend * _DIFFERENCE[phase]
        windows = np.lib.stride_tricks.sliding_window_view(source, 64, axis=0)
        np.einsum("nct,nt->nc", windows[base], weights, out=target[:size])
        source[:_PAST] = source[count : count + _PAST]
        self.phase = self.phase + delta - advance
        return size
