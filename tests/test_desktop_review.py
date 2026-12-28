"""Offline regression checks for the receiver's data boundaries and window transitions."""

import io
import logging
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest
from PIL import Image

from airdows.app import AirdowsEngine, PlaybackState
from airdows.audio.quality import AudioQuality
from airdows.config import AirdowsConfig
from airdows.protocol import AudioCodec, AudioStreamConfig, RtspMessageParser, TrackMetadata
from airdows.protocol.rtsp import MAX_COVER_BYTES
from airdows.protocol.session import AirPlayControlSession
from airdows.windows.artwork import album_scene, speaker_scene
from airdows.windows.miniplayer import decode_cover, prepare_cover
from airdows.windows.panel import ReceiverPanel
from airdows.windows.tray import AirdowsTrayApp, render_tray_icon


def test_settings_privacy_and_atomic_cleanup(tmp_path):
    cfg = AirdowsConfig(pin_code="8642")
    cfg.ensure_identity()
    cfg.add_credential(b"controller", b"private-test-value")
    assert cfg.identity_seed_hex not in repr(cfg)
    assert "pin_code=" not in repr(cfg)
    assert "credentials=" not in repr(cfg)
    path = cfg.save(tmp_path / "config.json")
    previous = path.read_bytes()
    cfg.speaker_name = "Changed"
    with patch.object(Path, "replace", side_effect=OSError), pytest.raises(OSError):
        cfg.save(path)
    assert list(tmp_path.iterdir()) == [path]
    assert path.read_bytes() == previous
    assert AirdowsConfig.load(path).identity_seed_hex == cfg.identity_seed_hex


@pytest.mark.parametrize(
    "line",
    [
        b"Content-Length: 0\r\nContent-Length: 0",
        b"Transfer-Encoding: chunked",
        b"CSeq: 1\r\ncseq: 1",
        b"Content-Length: +0",
        b"Invalid Field: value",
        b"Name: a\0b",
    ],
)
def test_invalid_framing_is_rejected(line):
    with pytest.raises(ValueError):
        RtspMessageParser().feed(b"OPTIONS * RTSP/1.0\r\n" + line + b"\r\n\r\n")


def test_incremental_messages_preserve_body_boundaries():
    parser = RtspMessageParser()
    assert not parser.feed(b"POST /command RTSP/1.0\r\nCSeq: 1\r\ncontent-length: 4\r\n\r\n12")
    first, second = parser.feed(b"34GET /health HTTP/1.1\r\nHost: localhost\r\n\r\n")
    assert first.cseq == "1" and first.body == b"1234"
    assert second.uri == "/health" and not second.body


def test_metadata_limits_apply_before_retaining_artwork():
    cfg = AirdowsConfig()
    session = AirPlayControlSession(cfg.ensure_identity(), cfg.device_id, lambda: {})
    session._merge_metadata(TrackMetadata(title="  Star\n光 \0🎧", artist="A" * 2000, artwork=b"old"))
    session._merge_metadata(TrackMetadata(artwork=bytes(MAX_COVER_BYTES + 1)))
    assert session._metadata.title == "Star 光 🎧"
    assert len(session._metadata.artist) == 512
    assert session._metadata.artwork is None


def test_only_expected_cover_formats_and_no_embedded_profile_in_windows_thumbnail():
    source = Image.new("RGB", (90, 120), "teal")
    buf = io.BytesIO()
    source.save(buf, format="TIFF")
    assert decode_cover(buf.getvalue(), 100) is None
    png = io.BytesIO()
    source.save(png, format="PNG", icc_profile=b"fixture")
    image, thumb = prepare_cover(png.getvalue(), 152)
    with Image.open(io.BytesIO(thumb)) as opened:
        assert "icc_profile" not in opened.info
        assert opened.size == (256, 256)
    backdrop = album_scene(image, 380, 184)
    assert backdrop.getpixel((0, 0))[3] == 0 and backdrop.getpixel((190, 90))[3] == 255
    assert speaker_scene(380, 192).size == (380, 192)


def test_connection_log_omits_sender_name(caplog):
    engine = AirdowsEngine(AirdowsConfig())
    engine.player = Mock()
    engine.player.start.return_value = 48000
    with caplog.at_level(logging.INFO):
        engine._on_session_start("Private sender", AudioStreamConfig(AudioCodec.PCM))
    assert "Streaming started" in caplog.text
    assert "Private sender" not in caplog.text


def test_status_updates_are_coalesced_without_showing_a_window():
    app = AirdowsTrayApp(AirdowsConfig())
    app._panel = Mock()
    try:
        for _ in range(50):
            app._on_status_change(app.engine.status)
        assert app._queue.empty()
        app._tick()
        app._tick()
        app._panel.refresh.assert_called_once()
        app._panel.show.assert_not_called()
        with patch.object(app, "check_network") as recheck:
            app._network_checked("192.0.2.1", False)
            recheck.assert_called_once()
            app._panel.network_status.assert_not_called()
    finally:
        app._loop.close()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows Tk panel")
def test_hidden_panel_changes_view_and_preserves_settings_actions():
    app = AirdowsTrayApp(AirdowsConfig(speaker_name="Desk PC"))
    app.check_network = Mock()
    app.set_autostart = Mock()
    app.set_volume_link = Mock()
    with (
        patch("airdows.windows.panel.is_autostart_enabled", return_value=False),
        patch("airdows.protocol.server.AirPlayServer.address", "192.0.2.1"),
    ):
        panel = app._panel = ReceiverPanel(app, render_tray_icon())
        try:
            assert panel.root.state() == "withdrawn" and panel.identity.place_info()
            assert not panel.playing.place_info()
            panel.settings_button.invoke()
            assert panel.in_settings
            panel.start_switch.invoke()
            app.set_autostart.assert_called_once_with(True)
            panel.volume_switch.invoke()
            app.set_volume_link.assert_called_once_with(False)
            panel.network_status(None)
            assert panel.action["text"] == "Network settings"
            panel.network_status(True)
            assert "Public" in panel.network["text"] and "No PIN" in panel.network["text"]
            panel.network_status(False)
            assert panel.action["text"] == "Allow on private Wi-Fi"
            panel.back.invoke()
            assert not panel.in_settings
            app.engine.server._owner = SimpleNamespace(controls=lambda _: {"toggle": 2})
            st = app.engine.status
            st.state = PlaybackState.STREAMING
            st.track_title = "Long track name 🎵 " * 40
            app.engine.player.playing_quality = AudioQuality(
                AudioCodec.AAC_LC, 44100, 2, None, 258, 48000
            )
            panel.refresh()
            assert panel.playing.place_info() and not panel.options.place_info()
            assert panel.mini.title["text"].endswith("…")
            assert panel.heading["text"].startswith("Lossy")
            assert "258 kbps" in panel.metrics[0][1]["text"]
            assert panel.mini.buttons["toggle"]["text"] == "Pause"
            st.state = PlaybackState.PAUSED
            panel.refresh()
            assert panel.mini.buttons["toggle"]["text"] == "Play"
            app.engine.server._owner = None
            panel.mini.refresh_controls()
            assert panel.mini.note.place_info()
            assert all(not button.place_info() for button in panel.mini.buttons.values())
            app.engine._on_session_end()
            panel.refresh()
            assert panel.identity.place_info() and not panel.playing.place_info()
            assert panel.root.state() == "withdrawn"
        finally:
            panel.root.destroy()
            app._loop.close()
