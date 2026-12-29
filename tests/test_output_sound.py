"""Rendered signal checks. No speakers, system volume changes or media files."""

import numpy as np
import pytest

from airdows.audio.decoder import AudioDecoder
from airdows.audio.effects import BANDS, PRESETS, Equalizer, PeakGuard
from airdows.audio.player import AudioPlayer
from airdows.config import AirdowsConfig
from airdows.protocol.session import AudioCodec, AudioStreamConfig


def device(rate=48000, **values):
    player = AudioPlayer(buffer_ms=40)
    player._sample_rate = rate
    player._reset_output()
    player.configure(AirdowsConfig(**values))
    player._started = True
    return player


def render(player, n=512):
    block = np.empty((n, 2), np.float32)
    player._audio_callback(block, n, None, None)
    return block


@pytest.mark.parametrize("rate", [44100, 48000])
@pytest.mark.parametrize("name", [*PRESETS, "one band"])
def test_playback_delivers_requested_gain_at_each_band(rate, name):
    levels = PRESETS.get(name, [0] * 5 + [9] + [0] * 4)
    player = device(rate, eq_db=levels)
    # A one-second measurement window has an integer number of cycles at all
    # ten centers. Leave space for the FIR warm-up and the limiter preview.
    t = np.arange(rate + 8192) / rate
    tone = sum(0.009 * np.sin(2 * np.pi * f * t) for f in BANDS).astype(np.float32)
    src = np.column_stack((tone, -tone))
    for i in range(0, len(src), 352):
        player.enqueue(src[i : i + 352])
    out = np.vstack([render(player) for _ in range((rate + 4096 + 511) // 512)])
    measured = out[4096 : 4096 + rate]
    amplitude = abs(np.fft.rfft(measured[:, 0]))[list(BANDS)] * 2 / rate
    np.testing.assert_allclose(20 * np.log10(amplitude / 0.009), levels, atol=0.08)
    assert np.array_equal(out[:, 0], -out[:, 1])
    assert player.guard.gain == 1
    if name == "Flat":
        np.testing.assert_array_equal(out, src[: len(out)])


def test_live_eq_affects_already_queued_samples_and_crossfades():
    player = device()
    source = np.full((48000, 2), 0.1, np.float32)
    player.enqueue(source)
    before = render(player)
    cfg = AirdowsConfig(eq_db=[6] * 10)
    player.configure(cfg)
    change = np.vstack([render(player) for _ in range(3)])
    assert change[0, 0] == pytest.approx(before[-1, 0])
    assert change[480, 0] > 0.13
    assert change[1200, 0] == pytest.approx(0.1 * 10**0.3, abs=1e-5)
    assert np.abs(np.diff(change[:, 0])).max() < 0.0001
    assert player._queued_frames == 48000 - 4 * 512
    assert (source == 0.1).all()
    cfg.eq_bypass = True
    player.configure(cfg)
    bypass = np.vstack([render(player) for _ in range(3)])
    np.testing.assert_array_equal(bypass[1200:], source[:336])
    assert cfg.eq_db == [6] * 10


def test_fast_slider_updates_and_flush():
    player = device()
    player.enqueue(np.full((12000, 2), 0.1, np.float32))
    data = [render(player)]
    for db in [8, -9, 6, 12, -12, 2, 7, 0]:
        player.configure(AirdowsConfig(eq_db=[db] * 10))
        data.append(render(player, 128))
    assert np.max(np.abs(np.diff(np.vstack(data)[:, 0]))) < 0.001
    player.configure(AirdowsConfig(eq_db=PRESETS["Bass Boost"]))
    render(player)
    player.flush()
    player.enqueue(np.zeros((4096, 2), np.float32))
    assert not render(player).any()


def test_boost_before_volume_keeps_dynamic_range():
    player = device(eq_db=[12] * 10, master_volume=0.2)
    src = np.full((4800, 2), 0.8, np.float32)
    player.enqueue(src)
    # The intermediate EQ signal is > 3.0. Clipping it before the output
    # gain would leave the output at 0.2 and discard the original shape.
    np.testing.assert_allclose(render(player), 0.8 * 0.2 * 10**0.6, atol=1e-6)
    assert player.guard.gain == 1


@pytest.mark.parametrize("rate", [44100, 48000, 96000])
def test_transient_across_packet_boundary_with_stereo_link_and_release(rate):
    player = device(rate)
    x = np.full((rate, 2), 0.1, np.float32)
    x[4608, 0] = 2.0
    x[:, 1] = x[:, 0] * 0.25
    for i in range(0, len(x), 352):
        player.enqueue(x[i : i + 352])
    out = np.vstack([render(player) for _ in range(rate // 512)])
    assert np.argmax(out[:, 0]) == 4608
    assert 0.99 <= out.max() <= 1
    assert out[4607, 0] < 0.052
    assert out[4609, 0] == pytest.approx(0.05)
    assert np.array_equal(out[:, 1], out[:, 0] * 0.25)
    assert player.guard.gain == 1
    assert np.array_equal(out[-1000:], x[-1000:])


def test_recovery_after_short_output_gap():
    player = device()
    player.enqueue(np.full((2304, 2), 0.5, np.float32))
    for _ in range(4):
        render(player)
    last = render(player)
    assert last[0, 0] == 0.5 and not last[255:].any()
    assert np.max(np.abs(np.diff(last[:, 0]))) < 0.004
    player.enqueue(np.full((2304, 2), -0.5, np.float32))
    new = render(player)
    assert new[0, 0] == 0 and new[-1, 0] == -0.5
    assert np.max(np.abs(np.diff(new[:, 0]))) < 0.004
    assert player.underruns == 1


def test_loud_bass_is_limited_without_flattening_the_waveform():
    player = device(eq_db=PRESETS["Bass Boost"])
    t = np.arange(48000) / 48000
    src = 0.85 * np.sin(2 * np.pi * 63 * t)
    player.enqueue(np.column_stack([src, src]).astype(np.float32))
    output = np.vstack([render(player) for _ in range(90)])
    assert np.abs(output).max() <= 1
    assert player.stats()["peak_reduction_db"] > 6
    # Measure harmonic distortion after gain settles, without assuming phase.
    sample = output[-32000:, 0]
    transform = np.abs(np.fft.rfft(sample))
    assert np.max(transform[84::42]) / transform[42] < 0.0002


def test_short_last_block_is_protected_without_preview():
    guard = PeakGuard(48000)
    output = np.array([[2.0, -1.0]], np.float32)
    guard.apply(output, output[:0])
    assert np.array_equal(output, [[1, -0.5]])


def test_eq_packet_preview_does_not_change_filter_state():
    rng = np.random.default_rng(192)
    x = rng.normal(0, 0.05, (16384, 2)).astype(np.float32)
    player = device(eq_db=PRESETS["Acoustic"])
    player.enqueue(x)
    y = np.vstack([render(player) for _ in range(32)])
    direct = Equalizer(48000, PRESETS["Acoustic"]).process(x)
    np.testing.assert_allclose(y, direct, atol=2e-7)


@pytest.mark.parametrize("hz", [20000, 22100])
def test_high_precision_rate_conversion_with_current_pyav(hz):
    import av

    if int(av.__version__.split(".")[0]) < 19:
        pytest.skip("Legacy PyAV uses its built-in resampling defaults")
    src = 48000
    dst = 44100
    decoder = AudioDecoder(AudioStreamConfig(AudioCodec.PCM, sample_rate=src, bit_depth=24), dst)
    values = 0.6 * np.sin(2 * np.pi * hz * np.arange(src // 4) / src)
    words = np.repeat(np.round(values * (1 << 23)).astype(">i4"), 2)
    data = words.view("u1").reshape(-1, 4)[:, 1:].tobytes()
    blocks = [decoder.decode(data[i : i + 352 * 6]) for i in range(0, len(data), 352 * 6)]
    out = np.vstack([*blocks, decoder.flush()])
    assert len(out) == dst // 4
    ref = 0.6 * np.sin(2 * np.pi * hz * np.arange(len(out)) / dst) if hz < dst / 2 else 0
    error = (out[:, 0] - ref)[400:-400]
    assert np.sqrt(np.mean(error**2)) < 1e-5
