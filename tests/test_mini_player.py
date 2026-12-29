"""Regression tests for mode selection, receiver controls and now-playing data."""

import asyncio
import io
import plistlib
from unittest.mock import AsyncMock, patch

import pytest
from PIL import Image

from airdows.app import AirdowsEngine
from airdows.audio.quality import AudioQuality
from airdows.config import AirdowsConfig, QualityMode
from airdows.discovery import AirPlayAdvertiser, Feature
from airdows.protocol import (
    AirPlayControlSession,
    AirPlayServer,
    AudioCodec,
    AudioStreamConfig,
    RtspRequest,
)
from airdows.protocol.remote import ClassicRemote, EventRemote
from airdows.windows.miniplayer import decode_cover
from airdows.windows.panel import quality_lines


@pytest.mark.parametrize("codec", list(AudioCodec))
def test_quality_is_measured_stream_not_requested_mode(codec):
    heading, source, output = quality_lines(AudioQuality(codec, 48000, 2, None, 266, 48000))
    if codec in (AudioCodec.PCM, AudioCodec.ALAC):
        assert heading.startswith("Lossless")
    else:
        assert heading.startswith("Lossy")
    assert "266 kbps" in source
    assert "3,072 kbps" in output
    assert "Lossless" not in quality_lines(None)[0]


async def test_mode_changes_persist_without_changing_identity_or_hotspot_preference(tmp_path):
    config = AirdowsConfig(port=0, bind_address="127.0.0.1")
    server = AirPlayServer(config)
    saved = tmp_path / "config.json"
    original_save = config.save

    async def start_ptp(clock):
        clock.active = True
        return True

    with (
        patch.object(AirPlayAdvertiser, "start"),
        patch("airdows.protocol.server.PtpClockService.start", start_ptp),
        patch.object(config, "save", side_effect=lambda: original_save(saved)),
    ):
        await server.start()
        try:
            original = server.build_descriptor()
            await server.change_quality_mode(QualityMode.PREFER)
            desc = server.build_descriptor()
            assert desc.features & Feature.SUPPORTS_PTP
            assert desc.features & Feature.SUPPORTS_BUFFERED_AUDIO
            assert desc.features & Feature.AUDIO_FORMAT_2
            assert not desc.features & Feature.AUDIO_FORMAT_3
            assert desc.info_plist()["supportedFormats"]["bufferStream"] == 0x3C0000
            assert desc.raop_txt()[b"cn"] == b"1"
            assert AirdowsConfig.load(saved).quality_mode == QualityMode.PREFER
            await server.change_quality_mode(QualityMode.CLASSIC)
            assert not server.ptp_available
            assert config.enable_ptp
            services = server._advertiser._build_services()
            assert [s.type for s in services] == ["_raop._tcp.local."]
            assert not {b"ft", b"vv"} & services[0].properties.keys()
            assert services[0].properties[b"cn"] == b"1"
            assert server.build_descriptor().info_plist()["supportedFormats"]["bufferStream"] == 0
            await server.change_quality_mode(QualityMode.AUTOMATIC)
            assert server.build_descriptor() == original
            assert AirdowsConfig.load(saved).device_id == original.device_id
        finally:
            await server.stop()


async def test_mode_change_rollback_and_protection():
    config = AirdowsConfig(require_pin=True)
    server = AirPlayServer(config)
    with pytest.raises(ValueError):
        await server.change_quality_mode(QualityMode.CLASSIC)
    with (
        patch.object(config, "save", side_effect=OSError),
        patch.object(server, "update_advertisement") as update,
    ):
        with pytest.raises(OSError):
            await server.change_quality_mode(QualityMode.PREFER)
        assert update.await_count == 2 and config.quality_mode == QualityMode.AUTOMATIC
    server._owner = object()
    with pytest.raises(ValueError, match="iPhone Speaker"):
        await server.change_quality_mode(QualityMode.PREFER)


def _image():
    buf = io.BytesIO()
    Image.new("RGB", (360, 180), "#006b51").save(buf, format="PNG")
    return buf.getvalue()


def test_safe_square_cover_and_bad_data():
    picture = decode_cover(_image(), 110)
    assert picture.size == (110, 110)
    assert picture.getpixel((25, 25)) == (0, 107, 81)
    assert decode_cover(b"not an image", 110) is None
    assert decode_cover(bytes(6 * 1024 * 1024), 110) is None
    with patch("airdows.windows.miniplayer.Image.open") as op:
        op.return_value.__enter__.return_value.width = 4800
        op.return_value.__enter__.return_value.height = 4800
        assert decode_cover(b"oversize", 110) is None
        op.return_value.__enter__.return_value.convert.assert_not_called()


async def test_cover_metadata_session_lifecycle_and_sender_capabilities():
    engine = AirdowsEngine(AirdowsConfig())
    server = engine.server
    session = AirPlayControlSession(
        server.identity, engine.config.device_id, lambda: {}, callbacks=server.callbacks
    )

    def request(command, params):
        body = plistlib.dumps({"type": command, "params": params}, fmt=plistlib.FMT_BINARY)
        return RtspRequest("POST", "/command", "RTSP/1.0", {}, body)

    def now_playing(**kwargs):
        return request(
            "updateMRNowPlayingInfo",
            {"params": {"kMRMediaRemoteNowPlayingInfo" + key: val for key, val in kwargs.items()}},
        )

    picture = _image()
    await session.handle(now_playing(Title="First", Artist="Artist", ArtworkData=picture))
    assert engine.status.artwork is None
    with patch.object(engine.player, "start", return_value=44100), patch.object(engine.player, "stop"):
        await session._begin_audio(AsyncMock(), AudioStreamConfig(AudioCodec.ALAC), 1)
        try:
            assert engine.status.track_title == "First" and engine.status.artwork == picture
            await session.handle(now_playing(Title="Second"))
            assert engine.status.artwork is None and not engine.status.track_artist
            await session.handle(
                RtspRequest("SET_PARAMETER", "/", "RTSP/1.0", {"content-type": "image/png"}, picture)
            )
            assert engine.status.artwork == picture
            await session.handle(
                RtspRequest("SET_PARAMETER", "/", "RTSP/1.0", {"content-type": "image/jpeg"}, b"")
            )
            assert engine.status.artwork is None
            assert not session.controls(False)
            session._remote = AsyncMock()
            commands = [
                plistlib.dumps(
                    {"kCommandInfoCommandKey": n, "kCommandInfoEnabledKey": n != 4},
                    fmt=plistlib.FMT_BINARY,
                )
                for n in (0, 1, 4, 5)
            ]
            await session.handle(
                request("updateMRSupportedCommands", {"mrSupportedCommandsFromSender": commands})
            )
            assert not await session.send_control("next", False)
            await session.send_control("toggle", True)
            session._remote.send.assert_awaited_once_with(0)
            await session.send_control("toggle", False)
            session._remote.send.assert_awaited_with(1)
        finally:
            await session.close()
    assert not session.controls(False)
    assert engine.status.artwork is None and not engine.status.track_title


async def test_classic_peer_and_token_restricted_to_active_sender():
    remote = ClassicRemote("127.0.0.1", "127.0.0.1")
    remote.observe({"dacp-id": "BAD HOST", "active-remote": "765\r\nOther: bad"})
    assert not remote.service and not remote.token
    remote.observe({"dacp-id": "ABC123", "active-remote": "765"})
    with (
        patch("airdows.protocol.remote.AsyncZeroconf") as zc,
        patch("airdows.protocol.remote.AsyncServiceInfo") as info,
    ):
        zc.return_value.async_close = AsyncMock()
        info.return_value.async_request = AsyncMock(return_value=True)
        info.return_value.parsed_addresses.return_value = ["192.0.2.3"]
        assert not await remote.send("next")
    messages = []

    async def sender(reader, writer):
        messages.append(await reader.readuntil(b"\r\n\r\n"))
        writer.write(b"HTTP/1.1 204 No Content\r\n\r\n")
        await writer.drain()
        writer.close()

    async with await asyncio.start_server(sender, "127.0.0.1", 0) as srv:
        remote.port = srv.sockets[0].getsockname()[1]
        for cmd, route in (("next", "nextitem"), ("previous", "previtem"), ("toggle", "playpause")):
            assert await remote.send(cmd)
            assert messages[-1].startswith(f"GET /ctrl-int/1/{route} ".encode())
            assert b"Active-Remote: 765\r\n" in messages[-1]


async def test_sender_error_or_disconnect_is_not_reported_as_success():
    writer = AsyncMock()
    writer.is_closing = lambda: False
    writer.write = lambda data: None
    remote = EventRemote(writer, None)
    reader = asyncio.StreamReader()
    task = asyncio.create_task(remote.read_replies(reader))
    cmd = asyncio.create_task(remote.send(2))
    await asyncio.sleep(0)
    reader.feed_data(b"RTSP/1.0 403 Forbidden\r\nCSeq: 1\r\n\r\n")
    assert not await cmd
    cmd = asyncio.create_task(remote.send(4))
    await asyncio.sleep(0)
    reader.feed_eof()
    assert not await cmd
    await task
