"""Stereo EQ and peak protection for the output stream."""

import numpy as np

BANDS = (31, 63, 125, 250, 500, 1000, 2000, 4000, 8000, 16000)
PRESETS = {
    "Flat": [0] * 10,
    "Laptop": [-4, -1, 4, 3, -2, 0, 2, 3, 1, 0],
    "Bass Boost": [7, 8, 6, 3, 0, -1, 0, 0, 0, 0],
    "Acoustic": [1, 2, 3, 0, -2, 1, 3, 2, 4, 2],
    "Cinema": [6, 5, 3, 0, -3, 1, 4, 3, 1, 2],
    "Vocal": [-6, -5, -3, -1, 1, 3, 5, 3, 0, -2],
    "Treble Boost": [0, 0, 0, -1, -1, 0, 1, 3, 5, 4],
}


def preset_name(levels):
    return next((name for name, values in PRESETS.items() if values == levels), "Custom")


def _fft_size(rate):
    return 4096 if rate <= 48000 else 8192


def design_filter(rate, levels, peaks=()):
    """Design a minimum-phase FIR away from the device callback.

    Smooth transitions in log frequency have zero slope at each band's center.
    Keep the requested dB response. Peak protection follows the volume controls.
    """
    if not any(levels) and not peaks:
        return None
    size = _fft_size(rate)
    hz = np.fft.rfftfreq(size * 4, 1 / rate)
    position = np.interp(np.log2(hz.clip(min=1)), np.log2(BANDS), np.arange(len(BANDS)))
    band = position.astype(int).clip(max=len(BANDS) - 2)
    mix = 0.5 - 0.5 * np.cos(np.pi * (position - band))
    db = np.asarray(levels, dtype=float)
    response = db[band] + (db[band + 1] - db[band]) * mix
    # Sum bell responses in dB, then synthesize one minimum-phase FIR.
    for center, gain, q in peaks:
        if center >= rate / 2 or not gain:
            continue
        x = np.maximum(hz, 1e-6) / center
        a = 10 ** (gain / 40)
        detuning = (q * (x - 1 / x)) ** 2
        response += 10 * np.log10((detuning + a * a) / (detuning + 1 / (a * a)))
    response = np.clip(response, -36, 24)
    cep = np.fft.irfft(response * (np.log(10) / 20))
    half = len(cep) // 2
    cep[1:half] *= 2
    cep[half + 1 :] = 0
    taps = np.fft.irfft(np.exp(np.fft.rfft(cep)))[: 3 * size // 4 + 1]
    taps[-512:] *= np.hanning(1024)[512:]
    return np.fft.rfft(taps, n=size)[:, None]


class Equalizer:
    """Overlap-save stereo FIR with shared input history across changes."""

    def __init__(self, rate, levels, peaks=()):
        self.rate = rate
        size = _fft_size(rate)
        self.history = np.zeros((3 * size // 4, 2), np.float32)
        self._block = np.empty((size, 2), np.float32)
        self.filter = design_filter(rate, levels, peaks)
        self._old = None
        self._length = max(2, round(0.025 * rate))
        self._fade = np.linspace(0, 1, self._length, dtype=np.float32)[:, None]
        self._step = self._length

    def reset(self):
        self.history.fill(0)
        self._old = None
        self._step = self._length

    def change(self, response, playing):
        if playing:
            if self._step < self._length:
                # Continue a fast slider drag from its current audible blend.
                mix = float(self._fade[max(0, self._step - 1), 0])
                a = 1.0 if self._old is None else self._old
                b = 1.0 if self.filter is None else self.filter
                self._old = (1 - mix) * a + mix * b
            else:
                self._old = self.filter
            self._step = 0
        else:
            self.reset()
        self.filter = response

    def process(self, frames, advance=None):
        """Return **unlimited** floats. Preview frames must not enter filter history."""
        count = len(frames) if advance is None else advance
        overlap = len(self.history)
        capacity = len(self._block) - overlap
        if self.filter is None and self._step >= self._length and count >= overlap:
            self.history[:] = frames[count - overlap : count]
            return frames
        if len(frames) > capacity:
            # Split large offline buffers, keeping all preview in the final block.
            parts = []
            pos = 0
            while len(frames) - pos > capacity:
                n = min(count - pos, capacity)
                if n <= 0:
                    raise ValueError("Preview too long")
                parts.append(self.process(frames[pos : pos + n]))
                pos += n
            parts.append(self.process(frames[pos:], count - pos))
            return np.concatenate(parts)
        if not len(frames):
            return frames
        block = self._block
        block[:overlap] = self.history
        block[overlap : overlap + len(frames)] = frames
        self.history[:] = block[count : count + overlap]
        fading = self._step < self._length
        if self.filter is None and not fading:
            return frames
        block[overlap + len(frames) :] = 0
        fft = np.fft.rfft(block, axis=0)

        def render(response):
            if response is None:
                return frames.copy()
            return np.fft.irfft(fft * response, axis=0)[overlap : overlap + len(frames)].astype(
                np.float32
            )

        result = render(self.filter)
        if fading:
            n = min(len(result), self._length - self._step)
            old = render(self._old)[:n]
            result[:n] = old + (result[:n] - old) * self._fade[self._step : self._step + n]
            self._step += count
            if self._step >= self._length:
                self._old = None
        return result


def _interpolation_kernel():
    # Evaluate the three points between each pair of samples. This is a
    # sidechain only, never a resampling pass over the audible signal.
    positions = np.arange(-23, 25)
    offsets = np.array([0.25, 0.5, 0.75])[:, None]
    kernel = np.sinc(positions - offsets) * np.kaiser(len(positions), 9)
    return (kernel / kernel.sum(axis=1, keepdims=True)).astype(np.float32)


_INTERPOLATION = _interpolation_kernel()
_INTERPOLATION_BOUND = np.abs(_INTERPOLATION).sum(axis=1).max()


class PlaybackBoost:
    """Optional stereo gain independent of the EQ curve and phone level."""

    def __init__(self, rate):
        # Raise gain at 12 dB/s. Reducing it is 8x faster. Preview gains
        # follow the same ramp but only rendered frames advance the cursor.
        self._step = round(rate / 12)
        self._curve = np.power(10.0, np.arange(12 * self._step + 1) / (20 * self._step)).astype(
            np.float32
        )
        self._indices = np.arange(2048)
        self.position = 0

    def apply(self, signal, count, db):
        target = self._step * db
        if self.position == target:
            if not target:
                return False
            signal *= self._curve[target]
            return True
        speed = 1 if target > self.position else -8
        low, high = sorted((self.position, target))
        indices = (
            self._indices[: len(signal)] if len(signal) <= len(self._indices) else np.arange(len(signal))
        )
        ramp = np.clip(self.position + speed * indices, low, high)
        signal *= self._curve[ramp, None]
        self.position = max(low, min(high, self.position + count * speed))
        return True


class PeakGuard:
    """Linked stereo gain with 4 ms of queued lookahead and gradual recovery.

    The preview comes from already decoded samples, so there is no added
    playback delay. The last block is still protected without a preview.
    """

    def __init__(self, rate):
        self.lookahead = max(1, min(1024, round(0.004 * rate)))
        self._release = 1 / (0.35 * rate)
        self._hold_frames = round(0.040 * rate)
        self._index = np.arange(2048, dtype=np.float64)
        self._history = np.empty((24, 2), np.float32)
        self._analysis = np.empty((2048 + 48, 2), np.float32)
        self.reset()

    def reset(self):
        self.gain = 1.0
        self._hold = 0
        self._has_history = False

    def _intersample_peaks(self, output, future, peak):
        """Estimate reconstructed peaks across packet and callback boundaries."""
        pad = len(self._history)
        n = len(peak)
        data = self._analysis[: n + 2 * pad]
        data[:pad] = self._history if self._has_history else output[0]
        data[pad : pad + len(output)] = output
        data[pad + len(output) : pad + n] = future
        data[pad + n :] = data[pad + n - 1]
        self._history[:] = data[len(output) : len(output) + pad]
        self._has_history = True
        # Skip convolution when the maximum possible peak is below full scale.
        if np.abs(data).max() * _INTERPOLATION_BOUND <= 1:
            return
        # Contiguous channels keep the filter's inner loop vectorizable.
        windows = np.lib.stride_tricks.sliding_window_view(data.T.copy(), 2 * pad, axis=1)
        interpolated = np.einsum("cnt,pt->cpn", windows, _INTERPOLATION)
        maxima = np.abs(interpolated).max(axis=(0, 1))
        np.maximum(peak, maxima[:-1], out=peak)
        np.maximum(peak, maxima[1:], out=peak)

    def apply(self, output, future, *, intersample=False):
        """Apply only the attenuation required by current or upcoming peaks."""
        if not len(output):
            return
        if len(output) > 1024:
            for i in range(0, len(output), 1024):
                part = output[i : i + 1024]
                preview = output[i + len(part) : i + len(part) + self.lookahead]
                self.apply(part, preview if len(preview) else future, intersample=intersample)
            return
        peak = np.maximum(np.abs(output[:, 0]), np.abs(output[:, 1]))
        if len(future):
            peak = np.concatenate((peak, np.maximum(np.abs(future[:, 0]), np.abs(future[:, 1]))))
        if intersample:
            self._intersample_peaks(output, future, peak)
        else:
            self._has_history = False
        if self.gain == 1.0 and peak.max() <= 1:
            return
        # Backward envelope bounds the attack slope. Each sample's own
        # constraint is included even when a stream ends unexpectedly.
        index = self._index[: len(peak)]
        limit = 1 / np.maximum(peak.astype(float), 1.0)
        ramp = index / self.lookahead
        envelope = np.minimum.accumulate((limit + ramp)[::-1])[::-1] - ramp
        envelope = envelope[: len(output)]
        # Hold through a sustained tone to avoid gain modulation at its pitch.
        if peak.max() > 1 and envelope.min() <= self.gain + 1e-5:
            self._hold = self._hold_frames
        if self._hold:
            self._hold = max(0, self._hold - len(output))
            gains = np.minimum.accumulate(np.minimum(self.gain, envelope))
        else:
            gains = np.minimum(
                np.minimum.accumulate(envelope), self.gain + (index[: len(output)] + 1) * self._release
            )
        self.gain = 1.0 if gains[-1] > 1 - 1e-12 else float(gains[-1])
        output *= gains[:, None]
        # Float32 rounding only. Scaling is shared by both channels.
        np.clip(output, -1.0, 1.0, out=output)


def spectrum(samples, rate):
    """Log-spaced stereo peak levels, normalized over a 60 dB range."""
    if samples is None or len(samples) < 2:
        return [0.0] * 24
    n = len(samples)
    bins = np.abs(np.fft.rfft(samples * np.hanning(n)[:, None], axis=0)).max(axis=1) * 4 / n
    edges = np.geomspace(40, min(20000, rate / 2), 25) * n / rate
    peaks = [
        bins[max(1, int(a)) : max(2, int(a) + 1, int(b))].max(initial=0)
        for a, b in zip(edges, edges[1:], strict=False)
    ]
    return np.clip(1 + np.log10(np.maximum(peaks, 1e-5)) / 3, 0, 1).tolist()
