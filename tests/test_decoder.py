"""Tests for PCM, ALAC, AAC-LC, and OPUS decoding and resampling."""

import av
import numpy as np

from airdows.audio.decoder import AudioDecoder, build_alac_extradata
from airdows.protocol.session import AudioCodec, AudioStreamConfig


def _sine_stereo(sample_rate: int, samples: int, freq: float = 440.0) -> np.ndarray:
    t = np.arange(samples, dtype=np.float32) / sample_rate
    wave = 0.5 * np.sin(2.0 * np.pi * freq * t)
    return np.column_stack([wave, wave]).astype(np.float32)


def test_pcm_16bit_decode_and_resample() -> None:
    stereo = _sine_stereo(44100, 441)
    s16_be = (stereo * 32767.0).astype(">i2").tobytes()
    cfg = AudioStreamConfig(codec=AudioCodec.PCM, sample_rate=44100, channels=2, bit_depth=16)
    dec = AudioDecoder(cfg, target_sample_rate=48000)
    out = dec.decode(s16_be)
    tail = dec.flush()
    combined = np.vstack([p for p in (out, tail) if p.size > 0])
    assert combined.dtype == np.float32
    assert combined.ndim == 2 and combined.shape[1] == 2
    assert 475 <= combined.shape[0] <= 485
    assert np.max(np.abs(combined)) > 0.35


def test_alac_encode_decode_roundtrip() -> None:
    cfg = AudioStreamConfig(
        codec=AudioCodec.ALAC,
        sample_rate=44100,
        channels=2,
        bit_depth=16,
        samples_per_frame=352,
        fmtp=[352, 0, 16, 40, 10, 14, 2, 255, 0, 0, 44100],
    )
    assert len(build_alac_extradata(cfg)) == 36

    enc = av.CodecContext.create("alac", "w")
    enc.sample_rate = 44100
    enc.layout = "stereo"
    enc.format = "s16p"
    enc.open()

    n = enc.frame_size or 4096
    stereo = _sine_stereo(44100, n)
    pcm_s16p = np.ascontiguousarray((stereo.T * 32767.0).astype(np.int16))
    frame = av.AudioFrame.from_ndarray(pcm_s16p, format="s16p", layout="stereo")
    frame.sample_rate = 44100
    frame.pts = 0
    pkts = enc.encode(frame) + enc.encode(None)
    assert pkts

    # Override fmtp with encoder's actual frame_size extradata format.
    alac_cfg = AudioStreamConfig(
        codec=AudioCodec.ALAC,
        sample_rate=44100,
        channels=2,
        bit_depth=16,
        samples_per_frame=n,
        fmtp=[n, 0, 16, 40, 10, 14, 2, 255, 0, 0, 44100],
    )
    dec = AudioDecoder(alac_cfg, target_sample_rate=44100)
    decoded = np.vstack([dec.decode(bytes(p)) for p in pkts])
    assert decoded.shape[1] == 2
    assert decoded.shape[0] == n
    assert np.max(np.abs(decoded)) > 0.4


def test_aac_lc_and_opus_decode_roundtrip() -> None:
    for codec_enum, ff_name in ((AudioCodec.AAC_LC, "aac"), (AudioCodec.OPUS, "opus")):
        sr = 44100 if codec_enum == AudioCodec.AAC_LC else 48000
        enc = av.CodecContext.create(ff_name, "w")
        enc.sample_rate = sr
        enc.layout = "stereo"
        enc.format = "fltp" if ff_name == "aac" else "s16"
        enc.open()

        n = enc.frame_size or 960
        all_pkts = []
        for idx in range(3):
            stereo = _sine_stereo(sr, n)
            if enc.format.name == "fltp":
                arr = np.ascontiguousarray(stereo.T, dtype=np.float32)
            else:
                arr = np.ascontiguousarray((stereo * 32767.0).astype(np.int16).reshape(1, -1))
            frame = av.AudioFrame.from_ndarray(arr, format=enc.format.name, layout="stereo")
            frame.sample_rate = sr
            frame.pts = idx * n
            all_pkts.extend(enc.encode(frame))
        all_pkts.extend(enc.encode(None))
        assert all_pkts

        cfg = AudioStreamConfig(
            codec=codec_enum,
            sample_rate=sr,
            channels=2,
            asc=bytes(enc.extradata or b""),
        )
        dec = AudioDecoder(cfg, target_sample_rate=48000)
        parts = [dec.decode(bytes(p)) for p in all_pkts]
        tail = dec.flush()
        if tail.size:
            parts.append(tail)
        total = np.vstack([p for p in parts if p.size > 0])
        assert total.shape[1] == 2
        assert total.shape[0] > n
        assert np.max(np.abs(total)) > 0.25
