"""Real-time audio packet decoder (PCM, ALAC, AAC-LC, AAC-ELD, OPUS) via PyAV."""

from __future__ import annotations

import logging
import struct
from dataclasses import replace

import av
import numpy as np

from ..protocol.session import STREAM_TYPE_BUFFERED, AudioCodec, AudioStreamConfig
from .quality import PayloadMeter

log = logging.getLogger("airdows.audio.decoder")


def build_alac_extradata(cfg: AudioStreamConfig) -> bytes:
    """Build the 36-byte FFmpeg ``alac`` atom extradata from fmtp or stream defaults."""
    vals = list(cfg.fmtp)
    if len(vals) >= 11:
        frame_len = vals[0]
        compat_ver = vals[1]
        bit_depth = vals[2]
        pb = vals[3]
        mb = vals[4]
        kb = vals[5]
        channels = vals[6]
        max_run = vals[7]
        max_frame_bytes = vals[8]
        avg_bitrate = vals[9]
        sample_rate = vals[10]
    else:
        frame_len = cfg.samples_per_frame or 352
        compat_ver = 0
        bit_depth = cfg.bit_depth or 16
        pb, mb, kb = 40, 10, 14
        channels = cfg.channels or 2
        max_run = 255
        max_frame_bytes = 0
        avg_bitrate = 0
        sample_rate = cfg.sample_rate or 44100

    return struct.pack(
        ">I4sIIBBBBBBHIII",
        36,
        b"alac",
        0,
        frame_len,
        compat_ver,
        bit_depth,
        pb,
        mb,
        kb,
        channels,
        max_run,
        max_frame_bytes,
        avg_bitrate,
        sample_rate,
    )


def build_aac_extradata(cfg: AudioStreamConfig) -> bytes:
    """Return AudioSpecificConfig extradata for AAC-LC or AAC-ELD."""
    if cfg.asc:
        return cfg.asc
    sr_table = {
        96000: 0,
        88200: 1,
        64000: 2,
        48000: 3,
        44100: 4,
        32000: 5,
        24000: 6,
        22050: 7,
        16000: 8,
    }
    sr_idx = sr_table.get(cfg.sample_rate, 4)
    ch = cfg.channels or 2
    if cfg.codec == AudioCodec.AAC_ELD:
        # AudioObjectType = 39 (escape 31 + 8), frameLengthFlag=0 -> 480 samples.
        return bytes.fromhex("f8e85000") if cfg.sample_rate == 44100 else bytes.fromhex("f8e65000")
    # AAC-LC: AOT=2 (5 bits), sr_idx (4 bits), ch (4 bits), 3 trailing zero bits.
    word = (2 << 11) | (sr_idx << 7) | (ch << 3)
    return word.to_bytes(2, "big")


class AudioDecoder:
    """Decodes AirPlay audio frames into float32 stereo PCM at ``target_sample_rate``."""

    def __init__(self, cfg: AudioStreamConfig, target_sample_rate: int = 44100) -> None:
        self.cfg = cfg
        self.target_sample_rate = target_sample_rate
        self.meter = PayloadMeter(cfg, target_sample_rate)
        self._input_frames = self._output_frames = 0
        self._codec_ctx: av.CodecContext | None = None
        self._long_alac: av.CodecContext | None = None
        self._prefer_long = False
        self._resampler: av.AudioResampler | None = None
        self._init_decoder()

    def _make_resampler(self) -> av.AudioResampler:
        if self.cfg.sample_rate != self.target_sample_rate:
            # Keep the filter state between packets. A longer filter reduces
            # high-frequency image/alias energy at 44.1 <-> 48 kHz.
            try:
                return av.AudioResampler(
                    format="flt",
                    layout="stereo",
                    rate=self.target_sample_rate,
                    options={
                        "filter_size": "384",
                        "cutoff": "0.97",
                        "kaiser_beta": "16",
                        "internal_sample_fmt": "dblp",
                    },
                    threads=1,
                )
            except TypeError:
                # Older supported PyAV versions lack the filter options argument.
                log.debug("Using the default PyAV resampling filter")
        return av.AudioResampler(format="flt", layout="stereo", rate=self.target_sample_rate)

    def _init_decoder(self) -> None:
        if self.cfg.codec == AudioCodec.PCM:
            self._codec_ctx = None
            if self.cfg.sample_rate != self.target_sample_rate:
                self._resampler = self._make_resampler()
            return

        codec_name = {
            AudioCodec.ALAC: "alac",
            AudioCodec.AAC_LC: "aac",
            AudioCodec.AAC_ELD: "aac",
            AudioCodec.OPUS: "opus",
        }.get(self.cfg.codec, "alac")

        ctx = av.CodecContext.create(codec_name, "r")
        ctx.sample_rate = self.cfg.sample_rate or 44100
        ctx.layout = "stereo" if (self.cfg.channels or 2) == 2 else "mono"

        if self.cfg.codec == AudioCodec.ALAC:
            ctx.extradata = build_alac_extradata(self.cfg)
        elif self.cfg.codec in (AudioCodec.AAC_LC, AudioCodec.AAC_ELD):
            ctx.extradata = build_aac_extradata(self.cfg)
        elif self.cfg.asc:
            ctx.extradata = self.cfg.asc

        ctx.open()
        self._codec_ctx = ctx
        self._resampler = self._make_resampler()

    def _decode_packet(self, payload: bytes) -> list[av.AudioFrame]:
        """Allow buffered ALAC to use full blocks after an in-band switch.

        SETUP often describes the *previous* AAC track. Short ALAC frames
        carry a count, while a full frame uses the codec's configured length.
        Keep the negotiated length for implicit AirPlay frames and retry a
        failed implicit frame at ALAC's normal 4096 only on buffered streams.
        """
        assert self._codec_ctx is not None
        packet = av.Packet(payload)
        cfg = self.cfg
        if (
            cfg.codec != AudioCodec.ALAC
            or cfg.stream_type != STREAM_TYPE_BUFFERED
            or cfg.samples_per_frame >= 4096
            or cfg.fmtp
            or len(payload) < 7
        ):
            return self._codec_ctx.decode(packet)

        explicit = bool(payload[2] & 0x10)
        if explicit:
            count = (int.from_bytes(payload[2:7], "big") >> 1) & 0xFFFFFFFF
            if count <= cfg.samples_per_frame:
                return self._codec_ctx.decode(packet)
            if count > 4096:
                return []
        elif not self._prefer_long:
            try:
                return self._codec_ctx.decode(packet)
            except av.FFmpegError:
                pass

        if self._long_alac is None:
            ctx = av.CodecContext.create("alac", "r")
            ctx.extradata = build_alac_extradata(replace(cfg, samples_per_frame=4096))
            ctx.open()
            self._long_alac = ctx
        try:
            frames = self._long_alac.decode(packet)
        except av.FFmpegError:
            if explicit or not self._prefer_long:
                raise
            self._prefer_long = False
            return self._codec_ctx.decode(packet)
        if frames and not explicit:
            self._prefer_long = True
        return frames

    @property
    def pending_samples(self) -> int:
        """Source frames retained by the resampler, in the sender's RTP timebase."""
        return self._input_frames - round(
            self._output_frames * self.cfg.sample_rate / self.target_sample_rate
        )

    def decode(self, payload: bytes) -> np.ndarray:
        pcm = self._decode(payload)
        self._output_frames += len(pcm)
        return pcm

    def _decode(self, payload: bytes) -> np.ndarray:
        """Decode one frame payload into a contiguous ``(samples, 2)`` float32 array."""
        if not payload:
            return np.empty((0, 2), dtype=np.float32)

        if self.cfg.codec == AudioCodec.PCM:
            return self._decode_pcm(payload)

        assert self._codec_ctx is not None
        assert self._resampler is not None
        try:
            frames = self._decode_packet(payload)
        except av.FFmpegError as exc:
            log.debug("Codec decode skipped frame (%s): %s", self.cfg.codec.name, exc)
            return np.empty((0, 2), dtype=np.float32)

        chunks: list[np.ndarray] = []
        samples = sum(
            round(frame.samples * self.cfg.sample_rate / (frame.sample_rate or self.cfg.sample_rate))
            for frame in frames
        )
        self.meter.record(len(payload), samples)
        self._input_frames += samples
        for frame in frames:
            for resampled in self._resampler.resample(frame):
                arr = resampled.to_ndarray()
                # Packed 'flt' stereo shape is (1, samples * 2).
                chunks.append(np.ascontiguousarray(arr.reshape(-1, 2), dtype=np.float32))
        if not chunks:
            return np.empty((0, 2), dtype=np.float32)
        return np.vstack(chunks) if len(chunks) > 1 else chunks[0]

    def flush(self) -> np.ndarray:
        """Drain any buffered frames from decoder and resampler."""
        chunks: list[np.ndarray] = []
        if self._codec_ctx is not None:
            try:
                for frame in self._codec_ctx.decode(None):
                    if self._resampler is not None:
                        for resampled in self._resampler.resample(frame):
                            chunks.append(
                                np.ascontiguousarray(
                                    resampled.to_ndarray().reshape(-1, 2), dtype=np.float32
                                )
                            )
            except av.FFmpegError:
                pass
        if self._resampler is not None:
            for resampled in self._resampler.resample(None):
                chunks.append(
                    np.ascontiguousarray(resampled.to_ndarray().reshape(-1, 2), dtype=np.float32)
                )
        if not chunks:
            return np.empty((0, 2), dtype=np.float32)
        return np.vstack(chunks) if len(chunks) > 1 else chunks[0]

    def _decode_pcm(self, payload: bytes) -> np.ndarray:
        channels = self.cfg.channels or 2
        if self.cfg.bit_depth == 24:
            usable = (len(payload) // (3 * channels)) * (3 * channels)
            if usable == 0:
                return np.empty((0, 2), dtype=np.float32)
            raw = np.frombuffer(payload[:usable], dtype=np.uint8).reshape(-1, 3)
            signed = (
                (raw[:, 0].astype(np.int32) << 24)
                | (raw[:, 1].astype(np.int32) << 16)
                | (raw[:, 2].astype(np.int32) << 8)
            ) >> 8
            samples = (signed.astype(np.float32) / 8388608.0).reshape(-1, channels)
        else:
            usable = (len(payload) // (2 * channels)) * (2 * channels)
            if usable == 0:
                return np.empty((0, 2), dtype=np.float32)
            samples = (
                np.frombuffer(payload[:usable], dtype=">i2").astype(np.float32) / 32768.0
            ).reshape(-1, channels)

        self._input_frames += len(samples)
        if channels == 1:
            samples = np.repeat(samples, 2, axis=1)
        elif channels > 2:
            samples = samples[:, :2]

        if self._resampler is not None:
            frame = av.AudioFrame.from_ndarray(
                np.ascontiguousarray(samples.reshape(1, -1), dtype=np.float32),
                format="flt",
                layout="stereo",
            )
            frame.sample_rate = self.cfg.sample_rate or 44100
            out_chunks = [
                np.ascontiguousarray(r.to_ndarray().reshape(-1, 2), dtype=np.float32)
                for r in self._resampler.resample(frame)
            ]
            return np.vstack(out_chunks) if out_chunks else np.empty((0, 2), dtype=np.float32)

        return np.ascontiguousarray(samples, dtype=np.float32)
