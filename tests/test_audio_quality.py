"""Audio quality checks with local test signals and simulated network jitter."""

import numpy as np
import pytest

from airdows.audio.decoder import AudioDecoder
from airdows.audio.player import AudioPlayer
from airdows.protocol.rtp import AudioJitterBuffer, AudioPacket
from airdows.protocol.session import AudioCodec, AudioStreamConfig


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
