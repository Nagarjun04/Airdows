"""Receiver regressions found during the Windows build and interoperability checks."""

import asyncio
import plistlib
import struct
import sys
import threading
from unittest.mock import Mock, patch

import numpy as np
import pytest
import sounddevice as sd

from airdows.audio.player import AudioPlayer, resolve_output_device
from airdows.config import AirdowsConfig, normalize_speaker_name
from airdows.crypto import PairingError, PairSetupServer, Tag, tlv_encode
from airdows.discovery import AirPlayAdvertiser, Feature, detect_local_ipv4_addresses, format_features
from airdows.protocol import AirPlayServer, ReceiverCallbacks, RtspMessageParser
from airdows.protocol.rtp import AudioPacketDecryptor, BufferedAudioTcpServer, RealtimeAudioUdpServer
from airdows.windows.autostart import default_launch_command
from airdows.windows.spatial import spatial_status
from airdows.windows.tray import AirdowsTrayApp


def test_spatial_status_distinguishes_supported_from_active_and_respects_named_output():
    endpoints = """[
        {"name":"Desk","default":true,"active":"Off","dolby":["DolbyAtmosForSpeakers"]},
        {"name":"Headset","default":false,"active":"DolbyAtmosForHeadphones","dolby":["DolbyAtmosForHeadphones"]}
    ]"""
    with (
        patch("airdows.windows.spatial.sys.platform", "win32"),
        patch(
            "airdows.windows.spatial.run_script", return_value=Mock(stdout=endpoints, returncode=0)
        ) as run,
    ):
        status = spatial_status(None)
        assert "Off" in status and "Speakers" in status
        assert "Dolby Atmos for Headphones" in spatial_status("Headset")
        assert "Check spatial sound" in spatial_status("unknown")
        run.return_value.stdout = "No data"
        assert "Check spatial sound" in spatial_status(None)


def test_default_output_uses_wasapi_host_not_mme():
    with patch("airdows.audio.player.sd") as sd:
        sd.default.device = (1, 0)
        sd.query_hostapis.return_value = [
            {"name": "MME", "default_output_device": 0},
            {"name": "Windows WASAPI", "default_output_device": 2},
        ]
        sd.query_devices.return_value = [
            {"name": name, "default_samplerate": 48000, "hostapi": api, "max_output_channels": 2}
            for name, api in [("Mapper", 0), ("Speakers", 1), ("Headphones", 1)]
        ]
        assert resolve_output_device(None) == (2, 48000)
        assert resolve_output_device("speakers") == (1, 48000)


@pytest.mark.hardware
@pytest.mark.skipif(sys.platform != "win32", reason="Requires a Windows audio endpoint")
def test_receiver_thread_starts_and_reopens_silent_wasapi_output():
    """Run the real tray worker, including its per-thread COM initialization."""
    app = AirdowsTrayApp(AirdowsConfig())
    index, _ = resolve_output_device(None)
    if index is None or "WASAPI" not in sd.query_hostapis(sd.query_devices(index)["hostapi"])["name"]:
        app._loop.close()
        pytest.skip("No Windows WASAPI stereo output")

    async def check():
        player = app.engine.player
        for _ in range(2):
            try:
                rate = player.start(44100)
                assert player._stream.device == index
                player.enqueue(np.zeros((rate // 4, 2), np.float32))
                await asyncio.sleep(0.15)
                assert player._stream.active
                assert player._queued_frames < rate // 4
            finally:
                player.stop()

    worker = threading.Thread(target=app._run_receiver, daemon=True)
    worker.start()
    try:
        asyncio.run_coroutine_threadsafe(check(), app._loop).result(timeout=6)
    finally:
        app._loop.call_soon_threadsafe(app._loop.stop)
        worker.join(timeout=3)
        app._loop.close()


def test_audio_retries_matching_output_when_wasapi_fails():
    devices = [
        {"name": "Headphones", "hostapi": 0, "max_output_channels": 2, "default_samplerate": 48000},
        {"name": "Speakers", "hostapi": 1, "max_output_channels": 2, "default_samplerate": 48000},
        {"name": "Headphones", "hostapi": 1, "max_output_channels": 2, "default_samplerate": 48000},
    ]
    with (
        patch("airdows.audio.player.sd.query_devices", return_value=devices),
        patch(
            "airdows.audio.player.sd.query_hostapis",
            return_value=[
                {"name": "Windows WASAPI", "default_output_device": 0},
                {"name": "Windows DirectSound", "default_output_device": 1},
            ],
        ),
        patch("airdows.audio.player.sd.OutputStream") as output,
    ):
        failed = Mock()
        failed.start.side_effect = sd.PortAudioError("Unavailable")
        good = Mock(samplerate=48000)
        output.side_effect = [failed, failed, good]
        player = AudioPlayer("Headphones")
        assert player.start() == 48000
        assert [c.kwargs["device"] for c in output.call_args_list] == [0, 0, 2]
        assert failed.close.call_count == 2
        good.start.assert_called_once()
        player.stop()
        good.close.assert_called_once()


def test_tray_menu_binds_each_item_without_three_arg_actions():
    app = AirdowsTrayApp(AirdowsConfig())
    try:
        with patch(
            "airdows.windows.tray.list_wasapi_output_devices", return_value=[Mock(), Mock()]
        ) as devices:
            devices.return_value[0].name = "Speaker"
            devices.return_value[1].name = "Headphones"
            menu = app._build_menu()
            assert menu.items[0].default
            app._build_device_menu().items[1](None)
            app._build_device_menu().items[2](None)
            app._build_latency_menu().items[2](None)
            assert app._queue.get_nowait() == (app.switch_device, ("Speaker",))
            assert app._queue.get_nowait() == (app.switch_device, ("Headphones",))
            assert app._queue.get_nowait() == (app.engine.set_latency_offset, (10,))
    finally:
        app._loop.close()


def test_frozen_autostart_does_not_pass_python_options(monkeypatch):
    monkeypatch.setattr("sys.frozen", True, raising=False)
    monkeypatch.setattr("sys.executable", r"C:\My Apps\Airdows.exe")
    assert default_launch_command() == r'"C:\My Apps\Airdows.exe" --background'


def test_advertises_only_route_and_keeps_unicode_labels_within_dns_limit():
    with patch("airdows.discovery.socket.socket") as sock:
        sock.return_value.getsockname.return_value = ("192.168.1.2", 44444)
        assert detect_local_ipv4_addresses() == ["192.168.1.2"]
    name = normalize_speaker_name("  Room 🎧 " * 20)
    assert len(name.encode()) <= 50 and "🎧" in name
    cfg = AirdowsConfig(speaker_name=name)
    advertiser = AirPlayAdvertiser(AirPlayServer(cfg).build_descriptor(), ["127.0.0.1"])
    for service in advertiser._build_services():
        assert len(service.name.split(".")[0].encode()) <= 63


@pytest.mark.parametrize("size", [-1, 10000000, "invalid"])
def test_reject_invalid_body_size(size):
    with pytest.raises(ValueError):
        RtspMessageParser().feed(f"POST / RTSP/1.0\r\nContent-Length: {size}\r\n\r\n".encode())


def test_persistent_pairing_requires_prior_setup():
    with pytest.raises(PairingError, match="M5"):
        PairSetupServer().handle(tlv_encode({Tag.STATE: b"\x05"}))


def test_paused_player_preserves_queue_and_limits_buffered_decode():
    player = AudioPlayer()
    player.enqueue(np.ones((44100, 2), np.float32))
    assert player.buffer_full()
    output = np.empty((512, 2), np.float32)
    player.set_paused(True)
    player._audio_callback(output, 512, None, None)
    assert not output.any()
    player.set_paused(False)
    player._audio_callback(output, 512, None, None)
    assert np.all(output == 1)
    player.flush()
    assert not player.buffer_full()


def _frame(sequence):
    packet = struct.pack(">III", sequence, 111, 222) + b"payload"
    return struct.pack(">H", len(packet) + 2) + packet


def test_buffered_24bit_sequence_and_flush_keep_partial_tcp_frames():
    received = []
    stream = BufferedAudioTcpServer(AudioPacketDecryptor(), received.append)
    stream.feed_bytes(_frame(0xFFFFFE)[:5])
    stream.flush(until_seq=1)
    stream.feed_bytes(_frame(0xFFFFFE)[5:] + _frame(0xFFFFFF) + _frame(0) + _frame(1))
    stream.feed_bytes(_frame(0xB11234))
    assert [p.sequence for p in received] == [1, 0xB11234]
    assert received[-1].payload == b"payload"


def test_udp_retransmission_request_and_reordered_delivery():
    received = []
    udp = RealtimeAudioUdpServer(
        AudioPacketDecryptor(), received.append, peer_ip="127.0.0.1", peer_control_port=6001
    )
    udp._ctrl_transport = Mock()
    udp._data_transport = Mock()

    def packet(seq):
        return struct.pack(">BBHII", 128, 96, seq, seq * 352, 1) + b"audio"

    peer = ("127.0.0.1", 6001)
    udp._on_audio_datagram(packet(10), ("127.0.0.2", 6001))
    udp._on_audio_datagram(packet(1), peer)
    udp._on_audio_datagram(packet(3), peer)
    udp._ctrl_transport.sendto.assert_called_once_with(struct.pack(">BBHHH", 128, 0xD5, 1, 2, 1), peer)
    udp._on_control_datagram(b"\x80\xd6\x00\x01" + packet(2), peer)
    assert [p.sequence for p in received] == [1, 2, 3]


async def _send(conn, method, body=None):
    reader, writer = conn
    data = plistlib.dumps(body, fmt=plistlib.FMT_BINARY) if body is not None else b""
    path = "/info" if method == "GET" else "*"
    writer.write(
        f"{method} {path} RTSP/1.0\r\nCSeq: 5\r\nContent-Length: {len(data)}\r\n\r\n".encode() + data
    )
    head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 2)
    size = int(head.split(b"Content-Length: ")[1].split(b"\r\n")[0])
    payload = await reader.readexactly(size)
    return int(head.split()[1]), plistlib.loads(payload) if payload else {}


async def _start_test_ptp(service):
    service.active = True
    return True


async def test_hotspot_round_trip_republishes_timing_and_negotiates_on_existing_control_connection():
    cfg = AirdowsConfig(port=0)
    server = AirPlayServer(cfg)
    home = (["192.168.1.5"], False)
    phone = (["172.20.10.4"], True)

    with (
        patch("airdows.protocol.server._network_snapshot", return_value=phone) as snapshot,
        patch("airdows.protocol.server.PtpClockService.start", _start_test_ptp),
        patch.object(AirPlayAdvertiser, "start") as advertise,
    ):
        port = await server.start()
        conn = await asyncio.open_connection("127.0.0.1", port)
        try:
            await server._refresh_network()
            assert advertise.await_count == 1
            for network in (phone, home, phone, home):
                snapshot.return_value = network
                await server._refresh_network()
                hotspot = network[1]
                assert cfg.enable_ptp  # The preference is never overwritten by network changes.
                assert server.on_hotspot == hotspot
                assert server.ptp_available == (not hotspot)
                _, info = await _send(conn, "GET")
                assert bool(info["features"] & Feature.SUPPORTS_PTP) == (not hotspot)
                assert info["supportedFormats"]["bufferStream"] & (1 << 21)
                flags = format_features(info["features"]).encode()
                airplay, raop = server._advertiser._build_services()
                assert airplay.properties[b"features"] == raop.properties[b"ft"] == flags
                assert airplay.parsed_addresses() == network[0]
                _, result = await _send(conn, "SETUP", {"timingProtocol": "PTP"})
                assert (result["timingPort"] > 0) == hotspot
            assert advertise.await_count == 4
        finally:
            conn[1].close()
            await server.stop()
        assert not server.ptp_available


async def test_approved_handoff_keeps_first_sender_until_consent():
    cfg = AirdowsConfig(port=0, bind_address="127.0.0.1", enable_ptp=False, allow_handoff=True)
    server = AirPlayServer(cfg)
    setup = {"streams": [{"type": 103, "audioFormat": 1 << 23}]}
    answers = iter([False, True])
    decisions = []

    async def approve(host, name):
        decisions.append(host)
        assert server.active_session is original and original.has_audio
        return next(answers)

    server.approve_switch = approve
    with patch.object(AirPlayAdvertiser, "start"):
        port = await server.start()
    conns = []
    try:
        for _ in range(3):
            conns.append(await asyncio.open_connection("127.0.0.1", port))
        first, denied, accepted = conns
        assert (await _send(first, "SETUP", setup))[0] == 200
        original = server.active_session
        server.set_timer(15)
        assert (await _send(denied, "SETUP", setup))[0] == 453
        assert server.active_session is original and original.has_audio
        assert (await _send(accepted, "SETUP", {"timingProtocol": "NTP"}))[0] == 200
        assert len(decisions) == 1
        assert (await _send(accepted, "SETUP", setup))[0] == 200
        assert decisions == ["127.0.0.1"] * 2
        assert await asyncio.wait_for(first[0].read(), 2) == b""
        assert not original.has_audio and server.active_session.has_audio
        server.sleep_deadline = 1
        await server.check_timers()
        assert server.active_session and not server.sleep_deadline
        server.set_timer(15)
        server.sleep_deadline = 1
        await server.check_timers()
        assert await asyncio.wait_for(accepted[0].read(), 2) == b""
        assert server.active_session is None
    finally:
        for _, writer in conns:
            writer.close()
        await server.stop()


async def test_repeated_setup_pause_teardown_and_recovery():
    server = AirPlayServer(AirdowsConfig(port=0, bind_address="127.0.0.1", enable_ptp=False))
    with patch.object(AirPlayAdvertiser, "start"):
        port = await server.start()
        try:
            for i in range(12):
                conn = await asyncio.open_connection("127.0.0.1", port)
                try:
                    setup = {"streams": [{"type": 103, "audioFormat": 1 << 23, "streamID": 1}]}
                    assert (await _send(conn, "SETUP", setup))[0] == 200
                    assert server.active_session.has_audio
                    assert (await _send(conn, "PAUSE"))[0] == 200
                    assert (await _send(conn, "TEARDOWN", {"streams": [{"streamID": 1}]}))[0] == 200
                    assert not server.active_session
                finally:
                    conn[1].close()
                    await conn[1].wait_closed()
                if i % 3 == 0:
                    await server.recover()
        finally:
            await asyncio.wait_for(server.stop(), 5)
    assert not server._clients and not server._sessions and server._owner is None


async def test_recovery_and_idle_disconnect_on_same_network():
    server = AirPlayServer(
        AirdowsConfig(port=0, bind_address="127.0.0.1", enable_ptp=False, idle_minutes=5)
    )
    with patch.object(AirPlayAdvertiser, "start") as publish:
        port = await server.start()
        conn = await asyncio.open_connection("127.0.0.1", port)
        try:
            setup = {"streams": [{"type": 103, "audioFormat": 1 << 23}]}
            assert (await _send(conn, "SETUP", setup))[0] == 200
            owner = server.active_session
            server.wake = True
            await server.recover()
            assert not server.wake and publish.call_count >= 2
            assert server.active_session is owner
            owner.last_packet_at -= 301
            await server.check_timers()
            assert await asyncio.wait_for(conn[0].read(), 2) == b""
            assert server.active_session is None
        finally:
            conn[1].close()
            await server.stop()


async def test_changing_network_releases_previous_audio_owner():
    server = AirPlayServer(AirdowsConfig(port=0, enable_ptp=False))
    setup = {"streams": [{"type": 103, "audioFormat": 1 << 23}]}
    with (
        patch(
            "airdows.protocol.server._network_snapshot", return_value=(["127.0.0.1"], False)
        ) as snapshot,
        patch.object(AirPlayAdvertiser, "start"),
    ):
        port = await server.start()
        sender = await asyncio.open_connection("127.0.0.1", port)
        try:
            assert (await _send(sender, "SETUP", setup))[0] == 200
            assert server._owner is not None
            snapshot.return_value = (["172.20.10.4"], True)
            await server._refresh_network()
            assert await asyncio.wait_for(sender[0].read(), 2) == b""
            replacement = await asyncio.open_connection("127.0.0.1", port)
            try:
                assert (await _send(replacement, "SETUP", setup))[0] == 200
            finally:
                replacement[1].close()
        finally:
            sender[1].close()
            await server.stop()


@pytest.mark.parametrize("enabled", [True, False])
async def test_same_address_mode_change_and_manual_ptp_disable(enabled):
    cfg = AirdowsConfig(port=0, enable_ptp=enabled)
    server = AirPlayServer(cfg)
    addresses = ["172.20.10.4"]
    with (
        patch("airdows.protocol.server._network_snapshot", return_value=(addresses, True)) as snapshot,
        patch("airdows.protocol.server.PtpClockService.start", _start_test_ptp),
        patch.object(AirPlayAdvertiser, "start"),
    ):
        await server.start()
        try:
            assert server.on_hotspot
            assert not server.ptp_available
            snapshot.return_value = (addresses, False)
            await server._refresh_network()
            assert not server.on_hotspot
            assert server.ptp_available == enabled
        finally:
            await server.stop()


async def test_ptp_port_conflict_retries_and_republishes_only_after_success():
    server = AirPlayServer(AirdowsConfig(port=0))
    with (
        patch("airdows.protocol.server._network_snapshot", return_value=(["192.168.1.2"], False)),
        patch("airdows.protocol.server.PtpClockService.start", return_value=False) as start,
        patch.object(AirPlayAdvertiser, "start") as advertise,
    ):
        await server.start()
        try:
            assert not server.build_descriptor().enable_ptp
            await server._refresh_network()
            start.assert_awaited_once()
            server._retry_ptp_at = 0

            with patch("airdows.protocol.server.PtpClockService.start", _start_test_ptp):
                await server._refresh_network()
            assert server.build_descriptor().enable_ptp
            assert advertise.await_count == 2
        finally:
            await server.stop()


async def test_idle_probe_and_second_client_do_not_interrupt_music():
    ended = Mock()
    volume = Mock()
    on_rate = Mock()
    on_flush = Mock()
    opened = Mock()
    callbacks = ReceiverCallbacks(
        on_session_start=opened,
        on_session_end=ended,
        on_volume=volume,
        on_rate=on_rate,
        on_flush=on_flush,
    )
    config = AirdowsConfig(bind_address="127.0.0.1", port=0, enable_ptp=False)
    server = AirPlayServer(config, callbacks)
    with patch("airdows.discovery.AirPlayAdvertiser.start"):
        port = await server.start()
    connections = []
    try:

        async def connect(port):
            conn = await asyncio.open_connection("127.0.0.1", port)
            connections.append(conn)
            return conn

        sender = await connect(port)
        _, ports = await _send(sender, "SETUP", {"timingProtocol": "NTP"})
        event = await connect(ports["eventPort"])
        setup = {"streams": [{"type": 103, "audioFormat": 1 << 23, "streamID": 5}]}
        _, result = await _send(sender, "SETUP", setup)
        assert opened.call_args.args[1].sample_rate == 48000
        audio = await connect(result["streams"][0]["dataPort"])
        probe = await connect(port)
        assert (await _send(probe, "GET"))[0] == 200
        assert (await _send(probe, "SETUP", setup))[0] == 453
        assert (await _send(probe, "PAUSE"))[0] == 455
        await _send(probe, "TEARDOWN")
        ended.assert_not_called()
        await _send(sender, "SETRATEANCHORTIME", {"rate": 0})
        on_rate.assert_called_once_with(False)
        await _send(sender, "FLUSHBUFFERED", {"flushUntilSeq": 80000})
        on_flush.assert_called_once_with(80000)
        await _send(sender, "SETRATEANCHORTIME", {"rate": 1})
        on_rate.assert_called_with(True)
        await _send(sender, "TEARDOWN", {"streams": [{"streamID": 5}]})
        assert await asyncio.wait_for(audio[0].read(1), 2) == b""
        ended.assert_called_once()
        assert (await _send(sender, "GET"))[0] == 200
        assert (await _send(sender, "SETUP", setup))[0] == 200
        await asyncio.wait_for(server.stop(), 2)
        assert ended.call_count == 2
        assert await asyncio.wait_for(event[0].read(1), 2) == b""
    finally:
        for reader, writer in connections:
            writer.close()
        await server.stop()


async def test_setup_requires_authentication_when_pin_enabled():
    server = AirPlayServer(
        AirdowsConfig(require_pin=True, bind_address="127.0.0.1", port=0, enable_ptp=False)
    )
    with patch("airdows.discovery.AirPlayAdvertiser.start"):
        port = await server.start()
    conn = await asyncio.open_connection("127.0.0.1", port)
    try:
        assert (await _send(conn, "GET"))[0] == 200
        assert (await _send(conn, "SETUP", {"name": "phone"}))[0] == 403
    finally:
        conn[1].close()
        await server.stop()


async def test_browser_check_does_not_open_audio_or_expose_identity():
    on_start = Mock()
    server = AirPlayServer(
        AirdowsConfig(bind_address="127.0.0.1", port=0, enable_ptp=False),
        ReceiverCallbacks(on_session_start=on_start),
    )
    with patch("airdows.discovery.AirPlayAdvertiser.start"):
        port = await server.start()
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    try:
        writer.write(b"GET / HTTP/1.1\r\nHost: localhost\r\n\r\n")
        response = await asyncio.wait_for(reader.read(), 2)
        assert response.startswith(b"HTTP/1.1 200 OK")
        assert b"Airdows is reachable." in response
        assert server.config.device_id.encode() not in response
        on_start.assert_not_called()
    finally:
        writer.close()
        await server.stop()


async def test_discovery_failure_releases_port():
    server = AirPlayServer(AirdowsConfig(bind_address="127.0.0.1", port=0, enable_ptp=False))
    with (
        patch("airdows.discovery.AirPlayAdvertiser.start", side_effect=OSError("offline")),
        pytest.raises(OSError, match="offline"),
    ):
        await server.start()
    async with await asyncio.start_server(lambda r, w: w.close(), "127.0.0.1", server.config.port):
        pass
