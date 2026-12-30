"""Exercise optional receiver features with synthetic PCM, loopback and Windows fakes."""

import asyncio
import json
import plistlib
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import numpy as np
import pytest

from airdows.app import AirdowsEngine, PlaybackState
from airdows.audio.effects import PRESETS, Equalizer, PeakGuard, spectrum
from airdows.audio.player import AudioPlayer
from airdows.config import AirdowsConfig, QualityMode
from airdows.protocol.rooms import RoomLink, local_peer, timeline_id
from airdows.protocol.rtp import AudioPacket
from airdows.protocol.rtsp import RtspRequest, RtspResponse
from airdows.protocol.server import AirPlayServer
from airdows.protocol.session import AirPlayControlSession, AudioCodec, AudioStreamConfig
from airdows.updates import check_update, parse_release
from airdows.windows.preferences import Preferences
from airdows.windows.tray import AirdowsTrayApp, render_tray_icon


def test_settings_upgrade_and_limits(tmp_path):
    path = tmp_path / "settings.json"
    path.write_text(
        '{"speaker_name":"Desk","quality_mode":"Prefer Lossless","link_windows_volume":false}'
    )
    cfg = AirdowsConfig.load(path)
    assert cfg.speaker_name == "Desk" and not cfg.link_windows_volume
    assert cfg.quality_mode == QualityMode.PREFER and cfg.eq_db == [0] * 10
    assert not any(
        (
            cfg.exclusive,
            cfg.auto_updates,
            cfg.trusted_only,
            cfg.follow_headphones,
            cfg.notifications,
            cfg.ask_before_play,
        )
    )
    cfg.volume_limit = 300
    cfg.eq_db = [80]
    cfg.favourite_outputs = ["USB"]
    cfg.theme = "Dark"
    cfg.save(path)
    loaded = AirdowsConfig.load(path)
    assert loaded.volume_limit == 100 and loaded.eq_db == [0] * 10
    assert loaded.favourite_outputs == ["USB"] and loaded.theme == "Dark"


@pytest.mark.parametrize("name", PRESETS)
def test_stereo_eq_chunk_boundaries_and_spectrum(name):
    frames = np.arange(12000) / 48000
    x = 0.6 * np.column_stack(
        [np.sin(2 * np.pi * 60 * frames), np.sin(2 * np.pi * 4000 * frames)]
    ).astype(np.float32)
    filt = Equalizer(48000, PRESETS[name])
    expected = filt.process(x)
    if name == "Flat":
        assert expected is x
    if name == "Bass Boost":
        assert expected[4096:, 0].std() > 1.5 * expected[4096:, 1].std()
    streaming = Equalizer(48000, PRESETS[name])
    result = np.concatenate([streaming.process(x[i : i + 352]) for i in range(0, len(x), 352)])
    assert np.allclose(result, expected, atol=1e-6)
    # The EQ can exceed full scale before software volume is applied.
    # Test the final peak constraint where it now runs, after gain.
    PeakGuard(48000).apply(result, result[:0])
    assert np.abs(result).max() <= 1
    bins = spectrum(result, 48000)
    assert len(bins) == 24 and 0.7 < max(bins) <= 1 and min(bins) < 0.1


@pytest.mark.parametrize(
    ("channel", "out"), [("Left", [0.3, 0.3]), ("Right", [0.1, 0.1]), ("Stereo", [0.3, 0.1])]
)
def test_channel_mode_buffer_and_levels(channel, out):
    player = AudioPlayer()
    cfg = AirdowsConfig(channel=channel, master_volume=0.5, visualizer=True, buffer_mode="Adaptive")
    player.configure(cfg)
    player.enqueue(np.tile(np.array([0.6, 0.2], dtype=np.float32), (8200, 1)))
    samples = np.zeros((512, 2), np.float32)
    player._audio_callback(samples, 512, None, None)
    assert np.allclose(samples, out)
    assert np.allclose(player.samples, samples)
    for _ in range(17):
        player._audio_callback(samples, 512, None, None)
    assert player.stats()["underruns"] == 1
    assert player.stats()["buffer_ms"] == 220
    cfg.buffer_mode = "Low latency"
    cfg.visualizer = False
    player.configure(cfg)
    assert player.stats()["buffer_ms"] == 55
    assert player.samples is None


@pytest.mark.parametrize("fail", [True, False])
def test_wasapi_exclusive_falls_back_to_shared(fail):
    player = AudioPlayer()
    player.configure(AirdowsConfig(exclusive=True))

    def output(**kwargs):
        if fail and "extra_settings" in kwargs:
            raise RuntimeError("Device busy")
        return Mock(samplerate=kwargs["samplerate"])

    with (
        patch("airdows.audio.player._output_candidates", return_value=[(4, 48000)]),
        patch("airdows.audio.player.sd") as sd,
    ):
        sd.PortAudioError = OSError
        sd.query_hostapis.return_value = {"name": "Windows WASAPI"}
        sd.OutputStream.side_effect = sd.RawOutputStream.side_effect = output
        assert player.start(44100) == (48000 if fail else 44100)
        assert player.exclusive_active is not fail
        assert ("extra_settings" in sd.OutputStream.call_args.kwargs) is not fail
        player.stop()


def test_phone_slider_cap_only_during_active_playback():
    volume = Mock()
    engine = AirdowsEngine(AirdowsConfig(volume_limit=40), volume_link=volume)
    engine._on_volume(0)
    engine._active_cfg = Mock()
    engine._on_volume(0)
    volume.apply.assert_not_called()
    engine._decoded = True
    engine._on_volume(0)
    volume.apply.assert_called_once_with(-18)
    engine._on_volume(-24)
    volume.apply.assert_called_with(-24)


def test_headphone_switch_and_restore_without_persisting():
    engine = AirdowsEngine(AirdowsConfig(follow_headphones=True, output_device="Desk"))
    device = SimpleNamespace(name="Headphones (USB)")
    with (
        patch("pycaw.pycaw.AudioUtilities.GetSpeakers") as speakers,
        patch("airdows.audio.list_wasapi_output_devices", return_value=[device]),
        patch.object(engine, "switch_output_device") as switch,
    ):
        speakers.return_value.FriendlyName = device.name
        engine.check_headphones()
        engine.check_headphones()
        switch.assert_called_once_with(device.name, temporary=True)
        speakers.return_value.FriendlyName = "Speakers"
        engine.check_headphones()
        switch.assert_called_with("Desk", temporary=True)


def test_restrict_peer_to_connected_lan():
    adapter = SimpleNamespace(ips=[SimpleNamespace(ip="192.168.1.3", network_prefix=24)])
    with patch("ifaddr.get_adapters", return_value=[adapter]):
        assert local_peer("192.168.1.4", "192.168.1.3")
        for address in ("localhost", "127.0.0.1", "192.168.1.3", "192.168.1.255", "10.1.1.2", "8.8.8.8"):
            assert not local_peer(address, "192.168.1.3")


async def test_two_receivers_common_clock_loopback():
    ref = AirdowsEngine(AirdowsConfig(sync_role="Reference", latency_offset_ms=12))
    follower = AirdowsEngine(AirdowsConfig(sync_role="Follow", reference_ip="127.0.0.1"))
    for engine in (ref, follower):
        engine.player.sync_active = True
        engine.player.timeline = 123
        engine.player.playing_quality = Mock()
    link = follower.server.rooms
    listener = await asyncio.start_server(ref.server._handle_control_client, "127.0.0.1", 0)
    ref.server._tcp_server = listener
    follower.config.port = listener.sockets[0].getsockname()[1]
    try:
        with patch("airdows.protocol.rooms.local_peer", return_value=True):
            await link.poll("127.0.0.1")
            assert link.rtt is not None and link.matched
            assert follower.player.peer_ms == 12
            ref.player.timeline = 999
            await link.poll("127.0.0.1")
            assert link.rtt is not None and not link.matched
            assert follower.player.peer_ms == 0
            ref.config.sync_role = "Independent"
            await link.poll("127.0.0.1")
            assert link.rtt is None
    finally:
        await ref.stop()


def test_calibration_uses_shared_clock_and_driver_latency():
    player = AudioPlayer()
    player.timeline = 55
    player.playing_quality = Mock()
    player.sync_active = True
    link = RoomLink(AirdowsConfig(sync_role="Follow"), player)
    link.apply({"clock": timeline_id(player), "offset": 10}, 400)
    clock = Mock(anchor=(0, 0, 55))
    clock.deadline_ns.return_value = 1_000_000_000
    player.enqueue(np.ones((512, 2), np.float32), clock=clock)
    when = SimpleNamespace(outputBufferDacTime=0.01, currentTime=0)
    assert player._timing_error(1_000_000_000, when) == 0
    clock.anchor = (0, 0, 66)
    assert player._timing_error(1_000_000_000, when) == -441
    assert player.stats()["dac_ms"] == 10


def request(method="SETUP", body=b"", uri="/"):
    return RtspRequest(method, uri, "RTSP/1.0", {}, body)


def session(server):
    return AirPlayControlSession(
        server.identity, server.config.device_id, dict, require_pin=server.config.require_pin
    )


async def test_allow_deny_remember_only_verified_pairings():
    cfg = AirdowsConfig(ask_before_play=True)
    cfg.save = Mock()
    server = AirPlayServer(cfg)
    owner = session(server)
    owner.handle = AsyncMock(return_value=RtspResponse())
    assert (await server._dispatch(owner, request())).status == 403
    server.approve = AsyncMock(return_value="trust")
    assert (await server._dispatch(owner, request())).status == 200
    assert not cfg.trusted_controllers
    await server._dispatch(owner, request("TEARDOWN"))
    assert not owner.approved
    cfg.require_pin = True
    owner.require_pin = True
    assert (await server._dispatch(owner, request())).status == 403
    owner.secure = Mock()
    owner._pair_verify = SimpleNamespace(completed=True, verified_key=b"k" * 32)
    await server._dispatch(owner, request())
    assert cfg.trusted_controllers == [owner.fingerprint()]
    owner.approved = False
    server.approve.reset_mock()
    await server._dispatch(owner, request())
    server.approve.assert_not_awaited()
    owner.approved = False
    owner._pair_verify.verified_key = b"x" * 32
    server.approve.return_value = "deny"
    assert (await server._dispatch(owner, request())).status == 403


async def test_pin_change_clears_trust_and_cannot_use_classic():
    cfg = AirdowsConfig(trusted_controllers=["old"], credentials={"01": "ac"})
    cfg.save = Mock()
    server = AirPlayServer(cfg)
    server._refresh_network = AsyncMock()
    for pin in ("3939", "abcd", "12", "12345"):
        with pytest.raises(ValueError):
            await server.change_access(require_pin=True, pin_code=pin)
    await server.change_access(require_pin=True, pin_code="6432")
    assert not cfg.trusted_controllers and not cfg.credentials and not server.credentials
    with pytest.raises(ValueError):
        await server.change_quality_mode(QualityMode.CLASSIC)


async def test_lock_and_untrusted_network_hide_and_close():
    cfg = AirdowsConfig(
        lock_receiver=True, trusted_only=True, trusted_networks=["home"], enable_ptp=False
    )
    server = AirPlayServer(cfg)
    server._advertiser = AsyncMock()
    writer = Mock()
    writer.get_extra_info.return_value = ("192.168.1.2", 7000)
    server._clients[writer] = Mock()
    with (
        patch("airdows.protocol.server._network_snapshot", return_value=(["192.168.1.2"], False)),
        patch("airdows.protocol.server.unlocked", return_value=False) as unlocked,
        patch("airdows.protocol.server.network_id", return_value="home") as network,
        patch("airdows.protocol.server.AirPlayAdvertiser", return_value=AsyncMock()),
    ):
        await server._refresh_network()
        assert server.blocked == "Locked" and not server._advertiser
        writer.close.assert_called_once()
        unlocked.return_value = True
        network.return_value = None
        await server._refresh_network()
        assert server.blocked == "Untrusted network"
        assert (await server._dispatch(session(server), request("OPTIONS"))).status == 403
        network.return_value = "home"
        await server._refresh_network()
        assert not server.blocked and server._advertiser
        assert (await server._dispatch(session(server), request("OPTIONS"))).status == 403


async def test_disconnect_closes_owner_only():
    server = AirPlayServer(AirdowsConfig())
    tasks = []
    for i in range(2):
        writer = Mock()
        client = session(server)
        server._sessions[client] = writer
        task = asyncio.create_task(asyncio.sleep(60))
        tasks.append(task)
        server._clients[writer] = task
        if not i:
            server._owner = client
    await server.disconnect()
    assert tasks[0].cancelled() and not tasks[1].done()
    await server.disconnect(True)
    assert tasks[1].cancelled()


async def test_progress_pause_explicit_seek_and_udp_counters():
    client = session(AirPlayServer(AirdowsConfig()))
    cfg = AudioStreamConfig(AudioCodec.ALAC, sample_rate=48000)
    await client._begin_audio(AsyncMock(), cfg, 1)
    client._remote = AsyncMock()
    client._remote.send.return_value = True
    for seq in (65535, 0, 2):
        client._deliver(AudioPacket(96, False, seq, 0, 0, b""), cfg)
    assert client.udp_gaps == 1
    await client.handle(request("SET_PARAMETER", b"progress: 0/48000/480000\r\n"))
    await client.handle(request("PAUSE"))
    assert client.progress()[0] == pytest.approx(1, abs=0.1) and client.progress()[1] == 10
    assert not await client.seek(5)
    client._enabled = frozenset({45})
    assert not await client.seek(11)
    assert await client.seek(4)
    client._remote.send.assert_awaited_once_with(45, 4.0)
    assert client.progress() == (4, 10)
    params = {
        "kMRMediaRemoteNowPlayingInfoDuration": 120.0,
        "kMRMediaRemoteNowPlayingInfoElapsedTime": 60,
    }
    client._handle_misc_post(
        "/command", request("POST", plistlib.dumps({"type": "updateMRState", "params": params}))
    )
    assert client.progress() == (60.0, 120.0)
    await client._stop_audio()
    assert client.progress() == (0.0, 0.0)


def test_approved_diagnostic_fields_and_private_mode():
    cfg = AirdowsConfig(
        speaker_name="DO_NOT_SHARE", pin_code="5271", private_listening=True, notifications=True
    )
    app = AirdowsTrayApp(cfg)
    try:
        app._panel = Mock()
        app._icon = Mock()
        app.engine.status.track_title = "PRIVATE SONG"
        app.engine.status.state = PlaybackState.STREAMING
        app.engine.server._owner = Mock(udp_gaps=3)
        app.media.owner = app.engine.server._owner
        app.media._clear = Mock()
        app._refresh()
        app.media.refresh()
        app.media._clear.assert_called_once()
        app._icon.notify.assert_not_called()
        assert "PRIVATE SONG" not in app._icon.title
        report = json.dumps(app.engine.diagnostics())
        for item in (cfg.pin_code, cfg.speaker_name, cfg.identity_seed_hex, "PRIVATE SONG"):
            assert item not in report
        cfg.private_listening = False
        app.engine.status.track_title = "NEW"
        app._refresh()
        app._refresh()
        app._icon.notify.assert_called_once()
    finally:
        app._loop.close()


def test_room_profiles_do_not_restore_access_settings():
    cfg = AirdowsConfig(channel="Left", require_pin=True, latency_offset_ms=45)
    cfg.save = Mock()
    prefs = Preferences.__new__(Preferences)
    prefs.cfg = cfg
    prefs.win = Mock()
    prefs.page = Mock()
    prefs.apply_audio = Mock()
    with patch("tkinter.simpledialog.askstring", return_value="Kitchen"):
        prefs.save_room()
    cfg.rooms["Kitchen"]["require_pin"] = False
    cfg.channel = "Right"
    prefs.load_room("Kitchen")
    assert cfg.channel == "Left" and cfg.require_pin
    assert render_tray_icon(style="Violet").tobytes() != render_tray_icon().tobytes()


def test_update_only_newer_stable_tags():
    data = {"tag_name": "v0.10.0", "draft": False, "prerelease": False}
    assert parse_release(data, "0.8.0") == "0.10.0"
    assert parse_release(data, "0.10.0") is None
    assert parse_release(data, "1.0.0") is None
    for override in (
        {"prerelease": True},
        {"draft": True},
        {"tag_name": "v2.0.0/other"},
        {"tag_name": "v1.0.0-beta"},
    ):
        with pytest.raises(ValueError):
            parse_release({**data, **override})
    with patch("airdows.updates.run_script") as run:
        run.return_value = SimpleNamespace(returncode=1)
        with pytest.raises(OSError):
            check_update()
        run.return_value = SimpleNamespace(
            returncode=0,
            stdout=json.dumps(
                {
                    **data,
                    "tag_name": "v99.0.0",
                    "installers": ["AirdowsSetup.exe", "AirdowsSetup-arm64.exe"],
                }
            ),
        )
        assert check_update() == "99.0.0"


def test_settings_actions_and_compact_player(tmp_path):
    # Each installed app runs one Tk interpreter. Start a fresh process so
    # earlier desktop tests and their Tcl shutdown cannot affect this test.
    import os
    import subprocess
    import sys
    from pathlib import Path

    env = dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[1] / "src"))
    subprocess.run([sys.executable, __file__, str(tmp_path)], env=env, timeout=45, check=True)


def _assert_clickable_center(widget):
    # The hosted Windows desktop can be covered by another process. Check
    # clipping and stacking inside the settings window, in Tk coordinates.
    assert widget.winfo_viewable()
    assert widget.winfo_width() > 1 and widget.winfo_height() > 1
    x, y = widget.winfo_width() // 2, widget.winfo_height() // 2
    while widget is not widget.winfo_toplevel():
        x += widget.winfo_x()
        y += widget.winfo_y()
        parent = widget.master
        assert 0 <= x < parent.winfo_width() and 0 <= y < parent.winfo_height()
        # winfo_children lists siblings from lowest to highest in the stack.
        top = next(
            child
            for child in reversed(parent.winfo_children())
            if child.winfo_viewable()
            and child.winfo_x() <= x < child.winfo_x() + child.winfo_width()
            and child.winfo_y() <= y < child.winfo_y() + child.winfo_height()
        )
        assert top is widget, f"{top} obscures {widget} at {(x, y)}"
        widget = parent


def _exercise_player(tmp_path):
    import tkinter as tk

    from airdows.windows.panel import ReceiverPanel

    cfg = AirdowsConfig()
    cfg.save = Mock()
    app = AirdowsTrayApp(cfg)
    app.check_network = Mock()

    def submit(coro, done):
        pending = app._loop.create_task(coro)
        app._loop.run_until_complete(pending)
        done(pending)

    app._submit = submit
    with (
        patch("airdows.windows.panel.is_autostart_enabled", return_value=False),
        patch("airdows.windows.preferences.list_wasapi_output_devices", return_value=[]),
    ):
        panel = app._panel = ReceiverPanel(app, render_tray_icon())
        try:
            panel.eq_button.invoke()
            tools = panel.tools
            assert tools.tab == "Sound" and "EQ" in panel.eq_button["text"]
            tools.select_preset("Laptop")
            assert "Laptop" in panel.eq_value["text"]
            tools.compare.invoke()
            assert cfg.eq_bypass and not any(app.engine.player.levels)
            assert cfg.eq_db == PRESETS["Laptop"]
            tools.set("boost_db", 6)
            assert cfg.eq_bypass and app.engine.player.boost_db == 6
            assert "+6 dB" in tools.boost["text"] and "Boost" in panel.eq_value["text"]
            with patch("os.startfile", create=True) as open_mixer:
                tools.mixer.invoke()
                open_mixer.assert_called_once_with("ms-settings:apps-volume")
            tools.set("boost_db", 0)
            tools.compare.invoke()
            assert not cfg.eq_bypass and app.engine.player.levels == tuple(PRESETS["Laptop"])
            tools.set_preamp("-3 dB")
            assert app.engine.player.levels[2] == 1
            tools.set_preamp("0 dB")
            tools.select_preset("Flat")
            for tab in tools.tabs:
                tools.links[tab].invoke()
                assert tools.tab == tab
            with (
                patch("webbrowser.open") as browser,
                patch("airdows.windows.tray.check_update", return_value="1.2.3"),
            ):
                for child in tools.body.winfo_children():
                    if isinstance(child, tk.Button):
                        child.invoke()
                assert app.latest == "1.2.3" and not app._update_pending
                assert {call.args[0] for call in browser.call_args_list} == {
                    "https://github.com/Nagarjun04/Airdows",
                    "https://github.com/Nagarjun04/Airdows/releases/latest",
                    "https://buymeacoffee.com/nagarjun4",
                }
            tools.page("Studio")
            tools.set("normalize", True)
            assert app.engine.player.enhancements[0]
            tools.set_comparison("Processed")
            assert app.engine.player.compare == "Processed"
            tools.set("original", True)
            assert not app.engine.player.compare and not any(app.engine.player.enhancements)
            tools.set("original", False)
            tools.set("normalize", False)
            tools.page("Windows")
            tools.material("Solid")
            assert cfg.backdrop == "Solid"
            tools.page("Access")
            tools.win.update_idletasks()
            handoff = next(
                b
                for b in tools.body.winfo_children()
                if isinstance(b, tk.Checkbutton) and b["text"] == "Allow requests to switch senders"
            )
            _assert_clickable_center(handoff)
            handoff.invoke()
            assert cfg.allow_handoff
            tools.page("Updates")
            with (
                patch.object(cfg, "save", side_effect=OSError),
                patch("tkinter.messagebox.showerror") as error,
            ):
                cfg.auto_updates = False
                tools.set("auto_download", True)
                assert not cfg.auto_updates and not cfg.auto_download
                error.assert_called_once()
            tools.set("auto_download", True)
            assert cfg.auto_download and cfg.auto_updates
            tools.set("auto_updates", False)
            assert not cfg.auto_download
            tools.page("Player")
            tools.widget("desktop_widget", True)
            app.engine.status.track_title = "Example"
            cfg.private_listening = True
            panel.widget.refresh()
            assert "Example" not in panel.widget.title["text"]
            panel.widget.close()
            assert not cfg.desktop_widget and panel.widget is None
            cfg.private_listening = False
            panel.level.step(-15)
            assert cfg.master_volume == 0.85
            app.desktop_action("mute")
            assert app.engine.player.muted
            panel.level.toggle()
            panel.level.step(15)
            assert cfg.master_volume == 1
            tools.page("Sound")
            tools.gains[0].set(5)
            tools.adjust(None)
            assert app.engine.player.levels[0] == 5
            tools.set("buffer_mode", "Adaptive")
            assert app.engine.player.mode == "Adaptive"
            tools.page("Live")
            tools.set("visualizer", True)
            app.engine.player.samples = np.ones((512, 2), np.float32)
            tools.live()
            assert len(tools.canvas.find_all()) == 24
            path = tmp_path / "out.json"
            with patch("tkinter.filedialog.asksaveasfilename", return_value=str(path)):
                tools.export()
            assert json.loads(path.read_text())["buffer_mode"] == "Adaptive"
            tools.page("Player")
            tools.set("theme", "Dark")
            assert panel.dark and panel.tools.tab == "Player"
            panel.compact()
            assert panel.root.state() == "withdrawn"
            panel.floating.pin.invoke()
            assert cfg.always_on_top
            app.engine.server._owner = SimpleNamespace(controls=lambda _: {"toggle": 2})
            app.engine.status.state = PlaybackState.STREAMING
            panel.floating.refresh()
            with patch.object(panel.mini, "press") as press:
                panel.floating.buttons["toggle"].invoke()
                press.assert_called_once_with("toggle")
            panel.show()
            assert panel.floating is None
        finally:
            panel.root.destroy()
            app._loop.close()


if __name__ == "__main__":
    import sys
    from pathlib import Path

    _exercise_player(Path(sys.argv[1]))
