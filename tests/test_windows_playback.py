"""Desktop integration tests. Neither the real Windows volume nor another player is touched."""

import plistlib
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from airdows.app import AirdowsEngine, PlaybackState, ReceiverStatus
from airdows.config import AirdowsConfig
from airdows.protocol import AirPlayControlSession, AudioCodec, AudioStreamConfig, RtspRequest
from airdows.windows.media import WindowsMedia
from airdows.windows.miniplayer import prepare_cover, record_icon
from airdows.windows.volume import VolumeLink, airplay_to_scalar, scalar_to_airplay


@pytest.mark.parametrize(
    "db, level", [(-144, 0), (-30, 0), (-22.5, 0.25), (-15, 0.5), (-7.5, 0.75), (0, 1)]
)
def test_slider_positions(db, level):
    assert airplay_to_scalar(db) == level
    assert scalar_to_airplay(level) == (-144 if level == 0 else db)


class Endpoint:
    def __init__(self, level):
        self.level = level
        self.muted = False
        self.writes = []

    def GetMasterVolumeLevelScalar(self):
        return self.level

    def GetMute(self):
        return self.muted

    def SetMasterVolumeLevelScalar(self, level, context):
        self.writes.append(level)
        self.level = level


def receiver(endpoint):
    link = VolumeLink(lambda _name: endpoint)
    engine = AirdowsEngine(AirdowsConfig(), volume_link=link)
    engine.player = Mock()
    engine.player.active_output_name.return_value = "Headphones"
    engine.player.start.return_value = 48000

    def new_session():
        return AirPlayControlSession(
            engine.server.identity,
            engine.config.device_id,
            lambda: {},
            callbacks=engine.server.callbacks,
        )

    return engine, new_session


def request(method, body=b""):
    return RtspRequest(
        method,
        "/info" if method == "GET" else "/",
        "RTSP/1.0",
        {"content-type": "text/parameters"},
        body,
    )


async def test_windows_volume_follows_only_an_active_sender_without_double_attenuation():
    endpoint = Endpoint(0.5)
    engine, new_session = receiver(endpoint)
    owner = new_session()
    info = await owner.handle(request("GET"))
    assert plistlib.loads(info.body)["initialVolume"] == -15
    await owner.handle(request("SET_PARAMETER", b"volume: 0.0\r\n"))
    await owner._begin_audio(Mock(), AudioStreamConfig(AudioCodec.ALAC), 1)
    engine.server._owner = owner
    await owner.handle(request("SET_PARAMETER", b"volume: 0.0\r\n"))
    assert not endpoint.writes
    engine._decoded = True
    other = new_session()
    assert (
        await engine.server._dispatch(other, request("SET_PARAMETER", b"volume: 0.0\r\n"))
    ).status == 455
    assert not endpoint.writes
    for db in (-7.5, 0, -15, -144):
        await owner.handle(request("SET_PARAMETER", f"volume: {db}\r\n".encode()))
    assert endpoint.writes == [0.75, 1.0, 0.5, 0.0]
    # A linked slider applies all attenuation exactly once at the endpoint.
    assert all(call.args == (0.0,) for call in engine.player.set_volume_db.call_args_list)
    endpoint.level = 0.25
    reply = await owner.handle(request("GET_PARAMETER", b"volume\r\n"))
    assert b"-22.500000" in reply.body
    endpoint.muted = True
    assert engine.read_volume() == -144.0
    await owner.handle(request("SET_PARAMETER", b"volume: nan\r\n"))
    assert len(endpoint.writes) == 4
    engine._on_session_end()
    engine._on_volume(0)
    assert len(endpoint.writes) == 4 and engine.volume_link.endpoint is None
    engine._on_session_start("New", AudioStreamConfig(AudioCodec.PCM))
    engine._on_volume(0)
    assert len(endpoint.writes) == 4


def test_endpoint_switch_and_software_fallback():
    first, second = Endpoint(0.2), Endpoint(0.3)
    engine, _ = receiver(first)
    engine.volume_link.resolve = {"Headphones": first, "Speakers": second}.get
    engine._on_session_start("Phone", AudioStreamConfig(AudioCodec.PCM))
    engine._decoded = True
    engine.player.active_output_name.return_value = "Speakers"
    engine.player.switch_device.return_value = 48000
    with patch.object(engine.config, "save"):
        engine.switch_output_device("Speakers")
        engine._on_volume(-15)
        assert not first.writes and second.writes == [0.5]
        engine.set_volume_link(False)
        engine._on_volume(-7.5)
        assert second.writes == [0.5]
        engine.player.set_volume_db.assert_called_with(-7.5)
        engine.player.active_output_name.return_value = "Unavailable"
        engine.set_volume_link(True)
        engine._on_volume(-18)
        engine.player.set_volume_db.assert_called_with(-18)
        assert not first.writes and second.writes == [0.5]


def test_output_disappears_and_does_not_change_windows_mute():
    endpoint = Endpoint(0.3)
    endpoint.muted = True
    engine, _ = receiver(endpoint)
    engine._on_session_start("Phone", AudioStreamConfig(AudioCodec.PCM))
    engine._decoded = True
    engine._on_volume(-144)
    assert endpoint.level == 0 and endpoint.muted
    with patch.object(endpoint, "SetMasterVolumeLevelScalar", side_effect=OSError):
        engine._on_volume(-12)
    engine.player.set_volume_db.assert_called_with(-12)
    assert engine.volume_link.endpoint is None


def test_media_controls_follow_owner_without_showing_the_window():
    app = Mock()
    app._panel.mini.png = None
    owner = app.engine.server.active_session
    owner.controls.return_value = {"toggle": 2, "next": 4, "previous": 5}
    state = app.engine.status = ReceiverStatus(
        PlaybackState.STREAMING, track_title="Title", track_artist="Artist", track_album="Album"
    )
    media = WindowsMedia(app)
    media.status = SimpleNamespace(CLOSED=0, PLAYING=3, PAUSED=4)
    media.music = 1
    ctl = media.controls = Mock()
    media.refresh()
    assert ctl.is_enabled and ctl.playback_status == 3
    assert ctl.display_updater.music_properties.title == "Title"
    assert ctl.display_updater.music_properties.artist == "Artist"
    assert ctl.display_updater.music_properties.album_title == "Album"
    media._dispatch(owner, "pause")
    app._panel.mini.press.assert_called_once_with("toggle")
    state.state = PlaybackState.PAUSED
    owner.controls.return_value = {"toggle": 2, "previous": 5}
    media.refresh()
    assert not ctl.is_next_enabled and ctl.playback_status == 4
    media._dispatch(owner, "pause")
    media._dispatch(owner, "play")
    assert app._panel.mini.press.call_count == 2
    app.engine.server.active_session = None
    media.refresh()
    media._dispatch(owner, "previous")
    assert not ctl.is_enabled and ctl.playback_status == 0
    assert app._panel.mini.press.call_count == 2
    app._panel.show.assert_not_called()
    app._panel.root.deiconify.assert_not_called()


def test_native_media_failure_does_not_break_tray():
    app = Mock()
    app.engine.status = ReceiverStatus(PlaybackState.STREAMING)
    media = WindowsMedia(app)
    with patch.object(media, "_open", side_effect=OSError) as open_smtc:
        media.refresh()
        media.refresh()
        open_smtc.assert_called_once()
    app._panel.error.assert_not_called()
    app._panel.show.assert_not_called()


def test_thumbnail_is_a_small_png_and_ignores_late_completions():
    import io

    buf = io.BytesIO()
    record_icon(300).save(buf, format="JPEG")
    cover, png = prepare_cover(buf.getvalue(), 110)
    assert cover.size == (110, 110) and png.startswith(b"\x89PNG")
    media = WindowsMedia(Mock())
    media.owner = object()
    media.art = png
    media._art_ready(object(), png, Mock())
    assert media.thumbnail is None
    media._art_ready(media.owner, b"stale", Mock())
    assert media.thumbnail is None
