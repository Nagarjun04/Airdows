"""Digital level checks without changing Windows volume or playing any sound."""

from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
import pytest

from airdows.audio.player import AudioPlayer
from airdows.config import AirdowsConfig
from airdows.windows.volume import _session_level


def output(config):
    p = AudioPlayer(buffer_ms=40)
    p._sample_rate = 48000
    p._reset_output()
    p.configure(config)
    return p


def render(p, blocks):
    samples = np.empty((blocks, 512, 2), np.float32)
    for block in samples:
        p._audio_callback(block, len(block), None, None)
    return samples.reshape(-1, 2)


@pytest.mark.parametrize("db", [0, 3, 6, 9, 12])
def test_quiet_playback_gain_is_flat_and_independent_of_bypassed_eq(db):
    cfg = AirdowsConfig(eq_db=[-7] * 10, eq_preamp_db=-6, eq_bypass=True, boost_db=db)
    p = output(cfg)
    t = np.arange(96000) / 48000
    signal = np.column_stack([0.09 * np.sin(2 * np.pi * f * t) for f in (60, 14900)]).astype(np.float32)
    p.enqueue(signal)
    result = render(p, 160)
    assert p.guard.gain == 1
    reference = signal[50000 : len(result)]
    ratio = np.sum(result[50000:] ** 2, axis=0, dtype=float) / np.sum(reference**2, axis=0, dtype=float)
    np.testing.assert_allclose(10 * np.log10(ratio), db, atol=1e-5)
    if not db:
        np.testing.assert_array_equal(result, signal[: len(result)])


def test_boost_does_not_overrule_phone_or_speaker_volume_and_preserves_stereo():
    p = output(AirdowsConfig(boost_db=12, master_volume=0.5))
    p.set_volume_db(-20.0)
    # A large transient on the left should lower both channels equally.
    source = np.full((96000, 2), 0.1, np.float32)
    source[62464, 0] = 0.95
    source[:, 1] = -source[:, 0] / 2
    p.enqueue(source)
    y = render(p, 130)
    assert np.max(np.abs(y)) <= 0.050001
    assert y[62464, 0] > 0.048
    np.testing.assert_array_equal(-y[:, 0] / 2, y[:, 1])
    p.set_volume_db(-144)
    assert not render(p, 3)[300:].any()


def test_boost_ramp_and_return_to_unprocessed_signal():
    cfg = AirdowsConfig()
    p = output(cfg)
    x = np.full((96000, 2), 0.1, np.float32)
    p.enqueue(x)
    blocks = [render(p, 2)]
    for db, count in [(12, 20), (3, 2), (9, 75), (0, 18)]:
        cfg.boost_db = db
        p.configure(cfg)
        blocks.append(render(p, count))
    samples = np.concatenate(blocks)
    assert np.max(abs(np.diff(samples[:, 0]))) < 0.00015
    np.testing.assert_array_equal(samples[-512:], x[:512])
    assert np.max(samples) == pytest.approx(0.1 * 10 ** (9 / 20), abs=1e-6)
    p.flush()
    assert p.boost.position == 0


def test_old_or_invalid_settings_never_enable_amplification(tmp_path):
    path = tmp_path / "config.json"
    path.write_text('{"eq_bypass":true}')
    assert AirdowsConfig.load(path).boost_db == 0
    for value in (99, -1, True, "6", None, 3.5):
        assert AirdowsConfig(boost_db=value).boost_db == 0
    AirdowsConfig(boost_db=6).save(path)
    assert AirdowsConfig.load(path).boost_db == 6


def test_mixer_reading_is_process_specific_and_read_only():
    level = Mock()
    level.GetMute.return_value = False
    level.GetMasterVolume.return_value = 0.32
    sessions = [
        SimpleNamespace(ProcessId=14, State=1),
        SimpleNamespace(ProcessId=42, State=0),
        SimpleNamespace(ProcessId=42, State=1, SimpleAudioVolume=level),
    ]
    assert _session_level(sessions, 22) is None
    assert _session_level(sessions, 42) == "32%"
    level.GetMute.return_value = True
    assert _session_level(sessions, 42) == "Muted"
    level.SetMasterVolume.assert_not_called()
    level.SetMute.assert_not_called()
