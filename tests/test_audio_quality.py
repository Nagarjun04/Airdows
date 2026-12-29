"""Audio quality checks with local test signals and simulated network jitter."""

import numpy as np
import pytest

from airdows.audio.decoder import AudioDecoder
from airdows.audio.player import AudioPlayer
from airdows.audio.quality import PayloadMeter
from airdows.protocol.rtp import AudioJitterBuffer, AudioPacket
from airdows.protocol.session import AudioCodec, AudioStreamConfig
from airdows.windows.panel import quality_lines


@pytest.mark.parametrize("slew", [-1, 1])
def test_drift_correction_preserves_high_frequencies(slew):
    # Quadrature channels reveal phase-dependent gain loss at every sample.
    player = AudioPlayer()
    frequency = 2 * np.pi * 19000 / 44100
    phase = np.arange(88200) * frequency
    source = np.column_stack([np.sin(phase), np.cos(phase)]).astype(np.float32)
    player.enqueue(source)
    player._timing_error = lambda *_: 0
    first = np.empty((512, 2), np.float32)
    player._audio_callback(first, 512, None, None)
    np.testing.assert_array_equal(first, source[:512])
    player._timing_error = lambda *_: slew * 175
    output = np.empty((120 * 512, 2), dtype=np.float32)
    for block in np.split(output, 120):
        player._audio_callback(block, 512, None, None)
    assert np.max(abs(np.linalg.norm(output, axis=1) - 1)) < 0.0001
    # Verify the actual phase increment across *every* callback boundary.
    angle = np.unwrap(np.arctan2(output[:, 0], output[:, 1]).astype(float))
    rate_error = np.diff(angle) / frequency - 1
    assert np.max(abs(rate_error)) < 0.0011
    assert np.max(abs(np.diff(rate_error))) < 0.000025
    assert slew * rate_error[-1] < -0.0005


def test_payload_meter_uses_media_duration_and_ignores_bad_packets():
    meter = PayloadMeter(AudioStreamConfig(AudioCodec.AAC_LC, sample_rate=48000), 44100)
    meter.record(99999, 0)
    assert meter.quality.input_kbps is None
    for _ in range(6):
        meter.record(600, 1000)
        meter.record(400, 1000)
    first = meter.quality
    assert first.input_kbps == 192
    assert first.output_kbps == 2822
    assert first.bit_depth is None
    for _ in range(48):
        meter.record(250, 1000)
    assert meter.quality.input_kbps == 96
    assert first.input_kbps == 192
    title, source, output = quality_lines(first)
    assert "Lossless" not in title and "AAC-LC" in source and "192 kbps" in source
    assert "2,822 kbps" in output and "44.1 kHz" in output


def test_quality_follows_playback_instead_of_the_newest_queued_track():
    player = AudioPlayer(buffer_ms=40)
    first = PayloadMeter(AudioStreamConfig(AudioCodec.PCM, bit_depth=24), 48000).quality
    second = PayloadMeter(AudioStreamConfig(AudioCodec.AAC_LC), 48000).quality
    assert first.input_kbps == 2117 and first.output_kbps == 3072
    block = np.zeros((2048, 2), np.float32)
    player.enqueue(block, quality=first)
    player.enqueue(block, quality=second)
    assert player.playing_quality is None
    player._audio_callback(block.copy(), len(block), None, None)
    assert player.playing_quality == first
    player.set_paused(True)
    assert player.playing_quality is None
    player.set_paused(False)
    player._audio_callback(block.copy(), len(block), None, None)
    assert player.playing_quality == second
    player.flush()
    assert player.playing_quality is None


def test_resampler_pending_samples_track_output_time():
    decoder = AudioDecoder(AudioStreamConfig(AudioCodec.PCM), 48000)
    out = 0
    for i in range(64):
        timestamp = i * 352 - decoder.pending_samples
        assert abs(timestamp - out * 44100 / 48000) <= 0.5
        out += len(decoder.decode(bytes(352 * 4)))


@pytest.mark.parametrize("source,target,hz", [(44100, 48000, 19000), (48000, 44100, 23000)])
def test_resampling_preserves_highs_and_rejects_aliases(source, target, hz):
    cfg = AudioStreamConfig(codec=AudioCodec.PCM, sample_rate=source)
    decoder = AudioDecoder(cfg, target_sample_rate=target)
    signal = np.sin(2 * np.pi * hz * np.arange(source // 10) / source) * 0.6
    packets = np.column_stack([signal, -signal])
    output = np.vstack(
        [
            *(
                decoder.decode((block * 32768).round().astype(">i2").tobytes())
                for block in np.array_split(packets, 11)
            ),
            decoder.flush(),
        ]
    )
    assert len(output) == target // 10
    assert np.allclose(output[:, 0], -output[:, 1])
    expected = 0 if hz > target / 2 else np.sin(2 * np.pi * hz * np.arange(len(output)) / target) * 0.6
    error = (output[:, 0] - expected)[200:-200]
    assert np.sqrt(np.mean(error**2)) < 0.0001


def test_volume_changes_are_smooth_across_short_callbacks_and_mute_completes():
    player = AudioPlayer()
    player.enqueue(np.ones((10000, 2), np.float32))
    out = np.empty((64, 2), np.float32)
    player._audio_callback(out, 64, None, None)
    assert np.all(out == 1)
    for level, final in ((-144, 0), (0, 1)):
        player.set_volume_db(level)
        blocks = []
        for _ in range(5):
            player._audio_callback(out, 64, None, None)
            blocks.append(out.copy())
        data = np.vstack(blocks)
        assert np.all(data[-1] == final)
        assert np.max(np.abs(np.diff(data, axis=0))) < 0.006
        assert np.array_equal(data[:, 0], data[:, 1])


def test_buffered_headroom_does_not_increase_start_threshold():
    player = AudioPlayer(buffer_ms=180)
    player.enqueue(np.ones((7938, 2), np.float32))
    block = np.empty((512, 2), np.float32)
    player._audio_callback(block, 512, None, None)
    assert block.all()
    player.enqueue(np.ones((22050, 2), np.float32))
    assert not player.buffer_full()
    player.enqueue(np.ones((16000, 2), np.float32))
    assert player.buffer_full()


def test_late_alac_retransmit_recovers_before_skip():
    cfg = AudioStreamConfig(codec=AudioCodec.ALAC)
    queue = AudioJitterBuffer(max_reorder_wait=cfg.reorder_wait)
    delivered = []
    for seq in (0, 2, 3, 4, 5, 6, 7, 8, 9, 1):
        packet = AudioPacket(96, False, seq, seq * 352, 1, b"x")
        delivered.extend(p.sequence for p in queue.push(packet))
    assert delivered == list(range(10))
