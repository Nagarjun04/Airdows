"""Measure audio payload bits per second of decoded media, independent of Wi-Fi bursts."""

from __future__ import annotations

from dataclasses import dataclass, replace

from ..protocol.session import AudioCodec, AudioStreamConfig


@dataclass(frozen=True, slots=True)
class AudioQuality:
    """Immutable format snapshot carried with the samples to the output callback."""

    codec: AudioCodec
    sample_rate: int
    channels: int
    bit_depth: int | None
    input_kbps: int | None
    output_rate: int
    output_format: str = "float32"

    @property
    def output_label(self) -> str:
        return {"float32": "32-bit float PCM", "int32": "32-bit PCM", "int24": "24-bit PCM"}[
            self.output_format
        ]

    @property
    def output_kbps(self) -> int:
        # Report the actual stream handed to the driver, not the internal mix.
        bits = 24 if self.output_format == "int24" else 32
        return round(self.output_rate * 2 * bits / 1000)


class PayloadMeter:
    def __init__(self, cfg: AudioStreamConfig, output_rate: int) -> None:
        depth = cfg.bit_depth if cfg.codec in (AudioCodec.PCM, AudioCodec.ALAC) else None
        pcm_rate = cfg.sample_rate * cfg.channels * cfg.bit_depth
        self.quality = AudioQuality(
            cfg.codec,
            cfg.sample_rate,
            cfg.channels,
            depth,
            round(pcm_rate / 1000) if cfg.codec == AudioCodec.PCM else None,
            output_rate,
        )
        self._bytes = self._samples = 0

    def record(self, size: int, samples: int) -> None:
        """Use frames per channel before resampling. Ignore failed decodes."""
        if samples <= 0:
            return
        self._bytes += size
        self._samples += samples
        rate = self.quality.sample_rate
        # Give early feedback, then average a second at a time for VBR audio.
        if self._samples >= (rate // 4 if self.quality.input_kbps is None else rate):
            kbps = round(self._bytes * 8 * rate / (self._samples * 1000))
            self.quality = replace(self.quality, input_kbps=kbps)
            self._bytes = self._samples = 0
