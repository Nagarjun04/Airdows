"""Producer-side stereo EQ. Flat bypasses processing entirely."""

import numpy as np

BANDS = (31, 63, 125, 250, 500, 1000, 2000, 4000, 8000, 16000)
PRESETS = {
    "Flat": [0] * 10,
    "Bass Boost": [6, 5, 4, 2, 0, 0, 0, 0, 0, 0],
    "Acoustic": [2, 2, 1, 0, -1, 1, 2, 3, 2, 1],
    "Cinema": [5, 4, 2, 0, -1, 1, 3, 2, 2, 1],
    "Vocal": [-4, -3, -2, 0, 2, 3, 4, 3, 1, 0],
}


class Equalizer:
    """Minimum-phase FIR via real cepstrum and overlap-save convolution."""

    def __init__(self, rate, levels):
        self.history = np.zeros((2048, 2), dtype=np.float32)
        self.filter = None
        if not any(levels):
            return
        hz = np.fft.rfftfreq(8192, 1 / rate)
        gains = np.interp(np.log2(hz.clip(min=1)), np.log2(BANDS), levels)
        # Reserve headroom for boosts. No automatic loudness increase.
        cep = np.fft.irfft((gains - max(0, max(levels))) * (np.log(10) / 20))
        cep[1:4096] *= 2
        cep[4097:] = 0
        taps = np.fft.irfft(np.exp(np.fft.rfft(cep)))[:2049]
        taps[-512:] *= np.hanning(1024)[512:]
        self.filter = np.fft.rfft(taps, n=4096)[:, None]

    def process(self, frames):
        if self.filter is None:
            return frames
        result = np.empty_like(frames)
        for pos in range(0, len(frames), 2048):
            chunk = frames[pos : pos + 2048]
            block = np.concatenate((self.history, chunk))
            self.history[:] = block[-2048:]
            audio = np.fft.rfft(block, n=4096, axis=0)
            result[pos : pos + len(chunk)] = np.fft.irfft(audio * self.filter, axis=0)[
                2048 : 2048 + len(chunk)
            ]
        return np.clip(result, -1, 1, out=result)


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
