"""Synthetic signal checks through the real decoder, playback queue and callback."""

from unittest.mock import Mock, patch

import av
import numpy as np
import pytest

from airdows.app import AirdowsEngine
from airdows.audio.decoder import AudioDecoder
from airdows.audio.native import IntegerOutput
from airdows.audio.player import AudioPlayer
from airdows.audio.quality import PayloadMeter
from airdows.config import AirdowsConfig
from airdows.protocol.rtp import AudioPacket
from airdows.protocol.session import (
    STREAM_TYPE_BUFFERED,
    AudioCodec,
    AudioStreamConfig,
    buffered_format,
)
from airdows.windows.panel import quality_lines
from airdows.windows.volume import VolumeLink


def _player(rate):
    player = AudioPlayer(buffer_ms=40)
    player._sample_rate = rate
    player._reset_output()
    return player


def _render(player, count=512):
    data = np.empty((count, 2), np.float32)
    player._audio_callback(data, count, None, None)
    return data


def _encode(name, rate, fmt, data):
    encoder = av.CodecContext.create(name, "w")
    encoder.sample_rate = rate
    encoder.layout = "stereo"
    encoder.format = fmt
    if name == "aac":
        encoder.bit_rate = 256000
    encoder.open()
    frame = av.AudioFrame.from_ndarray(data, format=fmt, layout="stereo")
    frame.sample_rate = rate
    return [bytes(p) for p in encoder.encode(frame) + encoder.encode(None)]


@pytest.mark.parametrize(
    "bit,rate,depth", [(18, 44100, 16), (19, 44100, 24), (20, 48000, 16), (21, 48000, 24)]
)
def test_all_buffered_alac_formats_preserve_each_sample(bit, rate, depth):
    initial = AudioStreamConfig(AudioCodec.AAC_LC, sample_rate=48000, stream_type=STREAM_TYPE_BUFFERED)
    cfg = buffered_format(initial, bit << 24)
    assert (cfg.codec, cfg.sample_rate, cfg.bit_depth) == (AudioCodec.ALAC, rate, depth)
    assert buffered_format(cfg, bit << 24) is cfg
    assert buffered_format(cfg, (bit << 24) | 3) is cfg
    decoder = AudioDecoder(cfg, rate)
    player = _player(rate)
    rng = np.random.default_rng(bit)
    scale = 1 << (depth - 1)
    reference = []
    for length in (352, 1024, 2048, 4096, 4096, 352):
        pcm = rng.integers(-scale, scale, (2, length), dtype=np.int32)
        pcm[:, :4] = [-scale, -1, 1, scale - 1]
        words = pcm.astype(np.int16) if depth == 16 else pcm << 8
        (packet,) = _encode("alac", rate, "s16p" if depth == 16 else "s32p", words)
        audio = decoder.decode(packet)
        assert len(audio) == length
        player.enqueue(audio, quality=decoder.meter.quality)
        reference.append(pcm.T)
    expected = np.concatenate(reference)
    result = np.concatenate(
        [_render(player, min(512, len(expected) - i)) for i in range(0, len(expected), 512)]
    )
    np.testing.assert_array_equal(result * scale, expected)
    assert player._queued_frames == 0 and player.underruns == 0


def test_native_aac_preserves_decoder_output_and_channel_separation():
    # Two unrelated test signals. Compare to the AAC decoder's planar output,
    # not to the original samples, since AAC encoding has already lost data.
    rate = 48000
    t = np.arange(32 * 1024) / rate
    samples = np.array([0.25 * np.sin(2 * np.pi * f * t) for f in (97, 12457)], np.float32)
    packets = _encode("aac", rate, "fltp", samples)
    cfg = AudioStreamConfig(AudioCodec.AAC_LC, sample_rate=rate, stream_type=STREAM_TYPE_BUFFERED)
    decoder = AudioDecoder(cfg, rate)
    direct = av.CodecContext.create("aac", "r")
    direct.extradata = bytes.fromhex("1190")
    direct.open()
    player = _player(rate)
    raw = []
    for data in packets:
        raw.extend(f.to_ndarray().T for f in direct.decode(av.Packet(data)))
        player.enqueue(decoder.decode(data), quality=decoder.meter.quality)
    expected = np.concatenate(raw)
    output = np.concatenate([_render(player) for _ in range(len(expected) // 512)])
    np.testing.assert_array_equal(output, expected)
    assert player.guard.gain == 1.0
    assert player.playing_quality.input_kbps is not None


def test_quiet_aac_playback_with_linked_phone_does_not_apply_volume_twice():
    # Wired shared output at 44% Windows volume. Its shared mixer applies
    # the attenuation downstream, so Airdows should never apply it again.
    endpoint = Mock()
    endpoint.GetMasterVolumeLevelScalar.return_value = 0.44
    endpoint.GetMute.return_value = False
    config = AirdowsConfig(eq_bypass=True, boost_db=6, link_windows_volume=True)
    engine = AirdowsEngine(config, volume_link=VolumeLink(lambda _: endpoint))
    rate = 48000
    cfg = AudioStreamConfig(AudioCodec.AAC_LC, sample_rate=rate, stream_type=STREAM_TYPE_BUFFERED)
    player = engine.player
    player._sample_rate = rate
    player._reset_output()
    t = np.arange(64 * 1024) / rate
    samples = np.array([0.06 * np.sin(2 * np.pi * f * t) for f in (123, 5417)], np.float32)
    direct = AudioDecoder(cfg, rate)
    expected = []
    with patch.object(player, "start", return_value=rate):
        engine._on_session_start("Local test", cfg)
        for seq, data in enumerate(_encode("aac", rate, "fltp", samples)):
            packet = AudioPacket(96, False, seq, seq * 1024, 0x17000000, data)
            engine._on_audio_packet(packet, cfg)
            expected.append(direct.decode(data))
        engine._on_volume(engine.read_volume())
        result = np.concatenate([_render(player) for _ in range(120)])
        reference = np.concatenate(expected)[: len(result)]
        np.testing.assert_allclose(result[25000:], reference[25000:] * 10**0.3, atol=1e-7)
        assert player.guard.gain == 1.0 and player.underruns == 0
        endpoint.SetMasterVolumeLevelScalar.assert_not_called()
        engine._on_session_end()


def test_loud_decoded_audio_protects_peaks_between_samples_without_changing_stereo():
    player = _player(48000)
    q = PayloadMeter(AudioStreamConfig(AudioCodec.AAC_LC, sample_rate=48000), 48000).quality
    # A quarter-rate sine sampled at 45 degrees. Its sample peak is only
    # 0.9, but the reconstructed waveform reaches 1.273 between samples.
    tone = 0.9 * np.tile([1, 1, -1, -1], 2048)
    source = np.column_stack([tone, -tone / 2]).astype(np.float32)
    for i in range(0, len(source), 352):
        player.enqueue(source[i : i + 352], quality=q)
    out = np.concatenate([_render(player) for _ in range(15)])
    np.testing.assert_array_equal(out[:, 0], -2 * out[:, 1])
    reconstructed = np.max(abs(out[2048:, 0])) * np.sqrt(2)
    assert 0.99 < reconstructed <= 1.00001
    assert player.stats()["peak_reduction_db"] >= 2


def test_continuous_clock_preview_avoids_false_peak_reduction():
    player = _player(48000)
    q = PayloadMeter(AudioStreamConfig(AudioCodec.AAC_LC, sample_rate=48000), 48000).quality
    src = 0.93 * np.sin(2 * np.pi * 19000 * np.arange(96000) / 48000)
    player.enqueue(np.column_stack([src, -src]).astype(np.float32), quality=q)
    player._timing_error = lambda *_: 0
    _render(player)
    player._timing_error = lambda *_: 192
    for _ in range(140):
        _render(player)
        assert player.guard.gain == 1


@pytest.mark.parametrize("error", [-2400, 2400])
def test_driver_timestamp_outliers_do_not_drop_or_repeat_audio(error):
    player = _player(48000)
    samples = np.random.default_rng(4).uniform(-0.5, 0.5, (12288, 2)).astype(np.float32)
    player.enqueue(samples)
    ticks = iter([0, 0, 0, error, 0, 0, error, error, 0, 0, 0, 0])
    player._timing_error = lambda *_: next(ticks)
    out = np.concatenate([_render(player) for _ in range(12)])
    np.testing.assert_array_equal(out, samples[: len(out)])
    assert player.underruns == 0


@pytest.mark.parametrize("dtype", ["int24", "int32"])
def test_exclusive_output_preserves_low_bits_and_reports_native_format(dtype):
    player = AudioPlayer(buffer_ms=40)
    player.exclusive = True
    callbacks = []

    def output(**kwargs):
        if kwargs["dtype"] != dtype:
            raise OSError("Format unavailable")
        callbacks.append(kwargs["callback"])
        return Mock(samplerate=kwargs["samplerate"])

    with (
        patch("airdows.audio.player._output_candidates", return_value=[(5, 48000)]),
        patch("airdows.audio.player.sd") as sound,
    ):
        sound.PortAudioError = OSError
        sound.query_hostapis.return_value = {"name": "Windows WASAPI"}
        sound.OutputStream.side_effect = sound.RawOutputStream.side_effect = output
        assert player.start(44100) == 44100 and player.exclusive_active
        quality = PayloadMeter(AudioStreamConfig(AudioCodec.ALAC, bit_depth=24), 44100).quality
        original = np.random.default_rng(64).integers(-(1 << 23), 1 << 23, (2048, 2), dtype=np.int32)
        original[:4, 0] = [-(1 << 23), -1, 1, (1 << 23) - 1]
        player.enqueue(original.astype(np.float32) / (1 << 23), quality=quality)
        if dtype == "int24":
            buf = bytearray(512 * 6)
            callbacks[0](buf, 512, None, None)
            assert buf == original[:512].astype("<i4").view("u1").reshape(-1, 4)[:, :3].tobytes()
            assert quality_lines(player.playing_quality)[2] == "24-bit PCM · 44.1 kHz · 2,117 kbps"
        else:
            buf = np.empty((512, 2), np.int32)
            callbacks[0](buf, 512, None, None)
            np.testing.assert_array_equal(buf, original[:512] << 8)
            assert quality_lines(player.playing_quality)[2] == "32-bit PCM · 44.1 kHz · 2,822 kbps"
        player.stop()


def test_packed_pcm_rounding_clips_without_wrapping_and_preserves_silence():
    x = np.zeros((512, 2), np.float32)
    x[:3, 0] = [1, -1, 0.3]
    x[3:, 0] = 0.4 / (1 << 23)

    def render(mix, *_):
        mix[:] = x

    write = IntegerOutput(render, 24)
    write._rng = np.random.default_rng(7)
    buf = bytearray(512 * 6)
    write(buf, 512, None, None)
    assert buf[:12] == bytes.fromhex("ffff7f 000000 000080 000000")
    assert not np.frombuffer(buf, np.uint8).reshape(-1, 6)[:, 3:].any()
    x.fill(0)
    write(buf, 512, None, None)
    assert not any(buf)
