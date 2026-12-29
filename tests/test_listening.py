"""Exercise the live output chain with generated test signals and no devices."""

import numpy as np
import pytest

from airdows.audio.player import AudioPlayer
from airdows.config import AirdowsConfig


def make_player(**settings):
    p = AudioPlayer(buffer_ms=40)
    p._sample_rate = 48000
    p._reset_output()
    p.configure(AirdowsConfig(**settings))
    p._started = True
    return p


def signal(hz=750, peak=0.02):
    x = (peak * np.sin(2 * np.pi * hz * np.arange(512) / 48000)).astype(np.float32)
    return np.column_stack([x, np.zeros_like(x)])


def measure(p, src, blocks=80):
    out = np.empty_like(src)
    for _ in range(blocks):
        out[:] = src
        p._render(out)
    return out.copy()


def db(out, src):
    return 10 * np.log10((out[:, 0] ** 2).sum() / (src[:, 0] ** 2).sum())


def test_original_bypasses_processing_but_keeps_mute_and_volume():
    p = make_player(
        original=True,
        eq_db=[6] * 10,
        parametric=[[750, 8, 1]],
        boost_db=6,
        dynamic_bass=True,
        normalize=True,
        crossfeed=True,
    )
    src = signal()
    np.testing.assert_array_equal(measure(p, src), src)
    p.muted = True
    assert not measure(p, src, 5).any()
    p.muted = False
    p.set_master_volume(0.5)
    np.testing.assert_array_equal(measure(p, src, 5), src / 2)


@pytest.mark.parametrize("gain", [-9, 8])
def test_parametric_peak_and_matched_switch(gain):
    p = make_player(parametric=[[750, gain, 3]])
    src = signal()
    assert db(measure(p, src), src) == pytest.approx(gain, abs=0.05)
    p.compare = "Processed"
    a = measure(p, src)
    p.compare = "Original"
    b = measure(p, src)
    assert db(a, b) == pytest.approx(0, abs=0.05)
    assert db(b, src) == pytest.approx(min(gain, 0), abs=0.05)
    p.compare = ""
    assert db(measure(p, src), src) == pytest.approx(gain, abs=0.05)


def test_automatic_level_gate_bounds_and_protection():
    p = make_player(normalize=True)
    assert not measure(p, signal(peak=0)).any()
    assert p.listening.level_db == 0
    quiet = signal(peak=0.012)
    assert 4 < db(measure(p, quiet, 225), quiet) <= 6.01
    loud = signal(peak=0.99)
    assert np.max(abs(measure(p, loud, 1))) <= 1
    assert -9.01 <= db(measure(p, loud, 220), loud) < -6
    p.flush()
    assert p.listening.level_db == 0


def test_bass_and_crossfeed_are_selective():
    low, high = signal(93.75), signal(6000)
    p = make_player(dynamic_bass=True)
    assert db(measure(p, low), low) > 1
    assert abs(db(measure(p, high), high)) < 0.2
    q = make_player(crossfeed=True)
    left, right = measure(q, low).T
    assert 0.05 < np.linalg.norm(right) / np.linalg.norm(left) < 0.25
    assert np.linalg.norm(measure(q, high)[:, 1]) < np.linalg.norm(right) / 3


def test_output_profile_restores_other_devices_and_reloads(tmp_path):
    cfg = AirdowsConfig(
        sound_profiles={
            "USB": {
                "normalize": True,
                "eq_db": [3] * 10,
                "parametric": [[250, 5, 1], [-1, 7, 0]],
                "master_volume": 0.1,
            }
        }
    )
    assert cfg.activate_profile("USB") and cfg.eq_db == [3] * 10
    assert cfg.normalize and cfg.master_volume == 1 and cfg.parametric == [[250, 5, 1]]
    assert not cfg.activate_profile("USB")
    path = tmp_path / "settings.json"
    cfg.save(path)
    again = AirdowsConfig.load(path)
    for state in (cfg, again):
        state.activate_profile("Other")
        assert state.eq_db == [0] * 10 and not state.normalize and state.parametric == []
        state.activate_profile("USB")
        assert state.normalize and state.eq_db == [3] * 10


def test_output_switch_keeps_matching_frames_only(monkeypatch):
    p = make_player()
    p.enqueue(signal())
    p.set_paused(True)

    def start(rate):
        p.stop()
        p._started = True
        p._sample_rate = 48000 if p.device_name == "USB" else 44100
        return p._sample_rate

    monkeypatch.setattr(p, "start", start)
    assert p.switch_device("USB") == 48000
    assert p._queued_frames == 512 and p._paused
    assert p.switch_device("Speakers") == 44100
    assert not p._queued_frames and not p._queue
