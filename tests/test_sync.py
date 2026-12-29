"""Sender timing, speaker compensation and independent Windows output clocks."""

import plistlib
import struct
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
import pytest

from airdows.audio.player import AudioPlayer
from airdows.protocol.rtp import AudioPacketDecryptor, RealtimeAudioUdpServer
from airdows.protocol.rtsp import RtspRequest
from airdows.protocol.session import AirPlayControlSession, ReceiverCallbacks
from airdows.protocol.timing import NtpTimingServer, PlaybackClock, PtpClockService

NS = 1_000_000_000
HOST = "127.0.0.1"
ID = (1 << 64) - 7
ANCHOR = {
    "rate": 1,
    "rtpTime": 0xFFFFFF00,
    "networkTimeSecs": 100,
    "networkTimeFrac": -(1 << 63),
    "networkTimeTimelineID": -7,
}


def ptp_message(identity=ID, seconds=100, nanos=0):
    packet = bytearray(44)
    struct.pack_into(">Q", packet, 20, identity)
    struct.pack_into(">HII", packet, 34, 0, seconds, nanos)
    return bytes(packet)


def clock_at(origin, sample_rate=44100):
    ptp = PtpClockService()
    with patch("time.monotonic_ns", return_value=origin):
        ptp.handle_packet(319, 0, 12, ptp_message(), HOST)
    clock = PlaybackClock(sample_rate, HOST, ptp)
    clock.set_rate_anchor(ANCHOR)
    return clock


def render(player, now, latency=0, frames=512):
    out = np.zeros((frames, 2), np.float32)
    info = SimpleNamespace(currentTime=10, outputBufferDacTime=10 + latency)
    with patch("time.monotonic_ns", return_value=now):
        player._audio_callback(out, frames, info, None)
    return out[:, 0]


def test_two_pcs_render_same_sample_at_same_sender_time():
    # These monotonic clocks have unrelated origins and the Windows drivers have
    # different output latencies. The stream is resampled on the second PC.
    audible = []
    for origin, rate, latency, arrival in [(10, 44100, 0.01, 0.026), (9234, 48000, 0.04, 0.228)]:
        clock = clock_at(origin * NS)
        player = AudioPlayer()
        player._sample_rate = rate
        pcm = np.zeros((rate, 2), np.float32)
        pcm[0] = 1.0
        with patch("time.monotonic_ns", return_value=round((origin + arrival) * NS)):
            player.enqueue(pcm, ANCHOR["rtpTime"], clock)
        for block in range(60):
            tick = arrival + block * 512 / rate
            data = render(player, round((origin + tick) * NS), latency)
            assert player.sync_active
            if np.any(data):
                audible.append(tick + latency + data.argmax() / rate)
                break
    assert audible == pytest.approx([0.5, 0.5], abs=1 / 44100)


def test_matched_ptp_follow_up_and_rtp_wrap_with_stale_clock():
    service = PtpClockService()
    clock = PlaybackClock(44100, HOST, service)
    clock.set_rate_anchor(ANCHOR)
    with patch("time.monotonic_ns", return_value=NS):
        service.handle_packet(319, 0, 7, ptp_message(seconds=0), HOST)
        service.handle_packet(320, 8, 7, ptp_message(), "127.0.0.2")
        service.handle_packet(320, 8, 7, ptp_message(identity=2), HOST)
    assert clock.deadline_ns(0, NS) is None
    with patch("time.monotonic_ns", return_value=NS + 8_000_000):
        service.handle_packet(320, 8, 7, ptp_message(), HOST)
    # A later packet took 70 ms in transit. Keep the lower-delay estimate.
    with patch("time.monotonic_ns", return_value=2 * NS + 70_000_000):
        service.handle_packet(319, 0, 8, ptp_message(seconds=101), HOST)
    assert clock.deadline_ns(44100 - 256, 3 * NS) == 2_500_000_000
    assert clock.deadline_ns(0, 15 * NS) is None


def test_udp_timing_uses_only_sender_and_correct_timeline():
    clock = clock_at(NS)
    clock.anchor = None
    udp = RealtimeAudioUdpServer(
        AudioPacketDecryptor(), lambda _: None, peer_ip=HOST, on_sync=clock.receive_sync
    )
    sync = struct.pack(">BBHIQIQ", 128, 0xD7, 6, 123, 101 * NS, 44123, ID)
    udp._on_control_datagram(sync, ("127.0.0.2", 7000))
    assert clock.anchor is None
    udp._on_control_datagram(sync, (HOST, 7000))
    assert clock.deadline_ns(123, NS) == 2 * NS
    clock.set_rate_anchor(dict(ANCHOR, networkTimeTimelineID=42))
    assert clock.deadline_ns(123, NS) is None


def test_ntp_probe_matches_origin_and_compensates_round_trip():
    service = NtpTimingServer()
    clock = PlaybackClock(44100, HOST, service)
    service._pending = ((HOST, 51111), b"12345678", NS)
    reply = struct.pack(">8x8sQQ", b"12345678", 50 << 32, 50 << 32)
    clock.receive_sync(struct.pack(">BBHIQI", 128, 0xD4, 4, 194, 51 << 32, 44294))
    service.receive_reply(reply, (HOST, 60000), NS + 20_000_000)
    assert clock.deadline_ns(194, 2 * NS) is None
    service.receive_reply(reply, (HOST, 51111), NS + 20_000_000)
    assert clock.deadline_ns(194, 2 * NS) == 2_010_000_000


def test_late_frames_and_live_adjustment_on_an_unlocked_output():
    player = AudioPlayer()
    # Encode the sample index as normalized PCM so the output guard stays idle.
    scale = 65536.0
    ramp = np.repeat(np.arange(44100, dtype=np.float32)[:, None], 2, axis=1) / scale
    player.enqueue(ramp, ANCHOR["rtpTime"], clock_at(NS))
    assert render(player, 1_600_000_000)[0] == 4410 / scale
    player.flush()
    assert not player.sync_active
    player.enqueue(ramp)
    assert render(player, 2 * NS)[-1] == 511 / scale
    player.set_latency_offset_ms(10)
    block = render(player, 2 * NS)
    assert np.all(block[:441] == 0)
    assert block[441] == 512 / scale
    player.set_latency_offset_ms(0)
    assert render(player, 2 * NS)[0] == 1024 / scale


def test_no_clock_falls_back_without_hanging_or_discarding_music():
    player = AudioPlayer()
    clock = PlaybackClock(44100, HOST, PtpClockService())
    clock.set_rate_anchor(ANCHOR)
    with patch("time.monotonic_ns", return_value=NS):
        player.enqueue(np.ones((44100, 2), np.float32), 0, clock)
    assert not render(player, NS).any()
    assert render(player, 2 * NS).all()
    assert not player.sync_active


def test_live_offset_holds_until_exact_deadline_over_multiple_callbacks():
    player = AudioPlayer()
    player._sample_rate = 48000
    player.enqueue(np.ones((48000, 2), np.float32), ANCHOR["rtpTime"], clock_at(NS, 48000))
    assert render(player, 1_500_000_000, frames=480).all()
    player.set_latency_offset_ms(25)
    for tick in [1_510_000_000, 1_520_000_000]:
        assert not render(player, tick, frames=480).any()
    block = render(player, 1_530_000_000, frames=480)
    assert not block[:240].any()
    assert block[240:].all()


@pytest.mark.parametrize("drift", [-1, 1])
def test_gradual_drift_correction_has_no_silent_gaps(drift):
    clock = clock_at(NS, 48000)
    player = AudioPlayer()
    player._sample_rate = 48000
    player.enqueue(np.ones((48000, 2), np.float32), ANCHOR["rtpTime"], clock)
    for i in range(80):
        tick = 1_500_000_000 + round(i * 512 * NS / 48000) + drift * min(i, 5) * 1_000_000
        assert render(player, tick).all()
    corrected = (48000 - player._queued_frames) - 80 * 512
    assert 0 < corrected * drift < 80


async def test_buffered_setup_routes_anchors_and_pause_to_the_current_stream():
    states = []
    streams = []
    service = PtpClockService()
    session = AirPlayControlSession(
        None,
        "speaker",
        dict,
        bind=HOST,
        peer_ip=HOST,
        ptp=service,
        callbacks=ReceiverCallbacks(
            on_session_start=lambda _, cfg: streams.append(cfg), on_rate=states.append
        ),
    )

    async def send(method, body):
        req = RtspRequest(method, "/", "RTSP/1.0", {}, plistlib.dumps(body, fmt=plistlib.FMT_BINARY))
        assert (await session.handle(req)).status == 200

    try:
        await send("SETUP", {"timingProtocol": "PTP"})
        await send("SETUP", {"streams": [{"type": 103, "ct": 3}]})
        await send("SETRATEANCHORTIME", ANCHOR)
        assert streams[0].clock.anchor == (0xFFFFFF00, 100_500_000_000, ID)
        await send("SETRATEANCHORTIME", {"rate": 0})
        assert streams[0].clock.anchor is None
        assert states[-2:] == [True, False]
    finally:
        await session.close()
