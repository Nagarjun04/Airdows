"""Windows tray controls with a small, optional setup window."""

from __future__ import annotations

import asyncio
import ctypes
import logging
import threading
from queue import Empty, SimpleQueue

import pystray
from PIL import Image, ImageDraw
from pystray import Menu, MenuItem

from ..app import AirdowsEngine, PlaybackState, ReceiverStatus
from ..audio import list_wasapi_output_devices
from ..config import AirdowsConfig, normalize_speaker_name
from ..updates import check_update
from .autostart import is_autostart_enabled, set_autostart_enabled
from .firewall import is_public_network, request_firewall_setup
from .instance import TrayInstance
from .media import WindowsMedia, set_app_id
from .panel import ReceiverPanel
from .volume import windows_volume

log = logging.getLogger("airdows.windows.tray")


def render_tray_icon(
    state: PlaybackState = PlaybackState.IDLE, size: int = 64, style="Green"
) -> Image.Image:
    """Draw a scalable audio broadcast glyph for both light and dark taskbars."""
    color = {
        PlaybackState.IDLE: "#006b51",
        PlaybackState.STREAMING: "#009862",
        PlaybackState.PAUSED: "#b46612",
    }[state]
    if state != PlaybackState.PAUSED and style != "Green":
        color = {"Ocean": "#206bc7", "Violet": "#7952bd", "Graphite": "#353841"}.get(style, color)
    image = Image.new("RGBA", (256, 256))
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle((4, 4, 252, 252), radius=62, fill=color)
    for radius in (86, 50):
        draw.arc(
            (128 - radius, 128 - radius, 128 + radius, 128 + radius), 133, 407, fill="white", width=17
        )
    draw.polygon([(128, 123), (81, 206), (175, 206)], fill="white")
    return image.resize((size, size), Image.Resampling.LANCZOS)


class AirdowsTrayApp:
    """Run all UI changes on the Tk thread, keeping audio and discovery independent."""

    def __init__(self, config: AirdowsConfig, *, instance: TrayInstance | None = None) -> None:
        self.config = config
        self._instance = instance
        self._loop = asyncio.new_event_loop()
        self.engine = AirdowsEngine(
            config, on_status_change=self._on_status_change, volume_link=windows_volume()
        )
        self._icon: pystray.Icon | None = None
        self._last_state = PlaybackState.IDLE
        self._queue = SimpleQueue()
        self._status_changed = threading.Event()
        self._ready = False
        self._checking = False
        self._address = ""
        self._blocked = ""
        self._panel: ReceiverPanel
        self.media = WindowsMedia(self)
        self._updating = False
        self._pending = set()
        self._volume_check = 0
        self.engine.server.approve = self.approve
        self._track = None
        self.update_status = ""
        self.latest = None
        self._update_pending = False

    def check_updates(self, auto=False):
        if self._update_pending:
            return
        self._update_pending = True
        self.update_status = "Checking GitHub…"

        def ready(result):
            self._update_pending = False
            if result.cancelled() or result.exception():
                self.update_status = "Couldn’t reach GitHub. Try again later."
                return
            self.latest = result.result()
            self.update_status = (
                f"Version {self.latest} is available" if self.latest else "You’re up to date"
            )
            if auto and self.latest and self._icon and self.config.auto_updates:
                self._icon.notify(
                    "See EQ & more settings › About for release notes.", self.update_status
                )

        self._submit(asyncio.to_thread(check_update), ready)

    async def approve(self, host, verified):
        from .preferences import request_playback

        loop = asyncio.get_running_loop()
        result = loop.create_future()

        def answer(choice):
            if not result.done():
                result.set_result(choice)

        self._post(
            request_playback,
            self._panel,
            host,
            verified,
            result,
            lambda choice: loop.call_soon_threadsafe(answer, choice),
        )
        return await result

    def disconnect(self):
        self._submit(self.engine.server.disconnect(), self._switched)

    def status_text(self):
        if not self._ready:
            return "Starting…"
        if self.engine.server.blocked:
            return self.engine.server.blocked
        if self.engine.status.state == PlaybackState.IDLE and self.engine.server.address == "127.0.0.1":
            return "Waiting for Wi-Fi"
        return {
            PlaybackState.IDLE: "Ready",
            PlaybackState.PAUSED: "Paused",
            PlaybackState.STREAMING: "Playing",
        }[self.engine.status.state]

    def _post(self, fn, *args):
        self._queue.put((fn, args))

    def _submit(self, coro, callback):
        future = asyncio.run_coroutine_threadsafe(coro, self._loop)
        self._pending.add(future)
        future.add_done_callback(lambda done: self._post(self._finish, done, callback))

    def _finish(self, future, callback):
        self._pending.discard(future)
        callback(future)

    def _tick(self):
        try:
            if self._instance and self._instance.take_show_request():
                self._panel.show()
            if self._status_changed.is_set():
                self._status_changed.clear()
                self._refresh()
            while True:
                fn, args = self._queue.get_nowait()
                fn(*args)
        except Empty:
            pass
        except Exception:
            log.exception("Tray action failed")
            if self._panel.root.winfo_viewable():
                self._panel.error("Could not complete this action. See the Airdows log for details.")
        if self._ready and (
            self._address != self.engine.server.address or self._blocked != self.engine.server.blocked
        ):
            self._blocked = self.engine.server.blocked
            self._address = self.engine.server.address
            self._refresh()
            self.check_network()
        self._panel.root.after(100, self._tick)
        self._panel.refresh_sync()
        self._panel.refresh_quality()
        self._panel.mini.refresh_controls()
        if self._panel.floating:
            self._panel.floating.refresh()
        self.media.refresh()
        if self._volume_check == 0 and self._panel.root.winfo_viewable():
            if self.config.link_windows_volume and self.engine.status.state != PlaybackState.IDLE:
                self._submit(self._volume_level(), self._volume_read)
            else:
                self._panel.volume_text.configure(text="")
        self._volume_check = (self._volume_check + 1) % 5

    async def _volume_level(self):
        return self.engine.read_volume()

    def _volume_read(self, future):
        from .volume import airplay_to_scalar

        if self.engine.status.state == PlaybackState.IDLE or not self.config.link_windows_volume:
            return
        db = future.result()
        label = f"Volume  {airplay_to_scalar(db):.0%}" if db is not None else "App only"
        self._panel.volume_text.configure(text=label)

    def set_volume_link(self, enabled):
        async def apply():
            self.engine.set_volume_link(enabled)

        def finished(future):
            self._refresh()
            future.result()

        self._submit(apply(), finished)

    def _on_status_change(self, _status: ReceiverStatus):
        # Only the latest state matters, even during a burst of cover or title updates.
        self._status_changed.set()

    def _refresh(self):
        self._panel.refresh()
        if self._icon is not None:
            st = self.engine.status
            track = (st.track_title, st.track_artist)
            if track != self._track:
                self._track = track
                if st.track_title and self.config.notifications and not self.config.private_listening:
                    self._icon.notify(
                        st.track_artist[:120] or self.config.speaker_name, st.track_title[:60]
                    )
            if st.state != self._last_state:
                self._last_state = st.state
                self._icon.icon = render_tray_icon(st.state, style=self.config.icon_style)
            label = self._now_playing_label(None) if st.track_title else self.status_text()
            title = f"{self.config.speaker_name}\n{label}"
            self._icon.title = title.encode("utf-16-le")[:248].decode("utf-16-le", "ignore")
            self._icon.update_menu()

    def _status_label(self, _item) -> str:
        return f"{self.status_text()}  ·  {self.config.speaker_name}"

    def _now_playing_label(self, _item) -> str:
        st = self.engine.status
        if self.config.private_listening:
            return self.status_text()
        track = " — ".join(s for s in (st.track_title, st.track_artist) if s)
        return f"♪ {track[:90]}"

    def _build_device_menu(self) -> Menu:
        items = [
            MenuItem(
                "Windows default",
                lambda: self._post(self.switch_device, None),
                checked=lambda _: self.config.output_device is None,
                radio=True,
            )
        ]
        fav = self.config.favourite_outputs
        for dev in sorted(list_wasapi_output_devices(), key=lambda item: item.name not in fav):
            items.append(
                MenuItem(
                    ("★  " if dev.name in fav else "") + dev.name,
                    lambda *, name=dev.name: self._post(self.switch_device, name),
                    checked=lambda _, n=dev.name: self.config.output_device == n,
                    radio=True,
                )
            )
        return Menu(*items)

    def _build_latency_menu(self) -> Menu:
        return Menu(
            *[
                MenuItem(
                    f"+{ms} ms" if ms else "0 ms (default)",
                    lambda *, v=ms: self._post(self.engine.set_latency_offset, v),
                    checked=lambda _, v=ms: self.config.latency_offset_ms == v,
                    radio=True,
                )
                for ms in (0, 5, 10, 15, 20, 30, 50, 100, 150, 250)
            ],
            Menu.SEPARATOR,
            MenuItem("Custom delay…", lambda: self._post(self._panel.adjust_delay)),
        )

    def switch_device(self, name):
        # All PortAudio lifecycle calls must run on the same initialized thread.
        self._submit(self._switch_device(name), self._switched)

    async def _switch_device(self, name):
        self.engine.switch_output_device(name)

    def _switched(self, future):
        try:
            future.result()
        except RuntimeError:
            self._panel.error("Windows could not open this output. Check that it is connected.")
        self._refresh()

    def rename(self, name):
        name = normalize_speaker_name(name)
        if name == self.config.speaker_name or self._updating:
            return
        self._updating = True
        self.config.speaker_name = name
        self.config.save()
        self._refresh()
        self._submit(self.engine.server.update_advertisement(), self._renamed)

    def refresh_discovery(self):
        if not self._updating and self._ready:
            self._updating = True
            self._submit(self.engine.server.update_advertisement(), self._renamed)

    def select_mode(self, mode):
        if self._updating or not self._ready or self.config.quality_mode == mode:
            return
        self._updating = True
        self._panel.mode.configure(state="disabled")

        def done(future):
            self._updating = False
            self._panel.mode.configure(state="normal")
            self._refresh()
            if future.exception():
                self._panel.error(str(future.exception()))

        self._panel.mode.configure(text="Updating…")
        self._submit(self.engine.server.change_quality_mode(mode), done)

    def _renamed(self, future):
        self._updating = False
        future.result()
        self._refresh()

    def _toggle_autostart(self):
        self.set_autostart(not is_autostart_enabled())

    def set_autostart(self, enabled):
        if not set_autostart_enabled(enabled):
            self._panel.error("Windows could not update the sign-in setting.")
        self._refresh()

    def check_network(self):
        if self._checking or not self._ready:
            return
        self._checking = True

        address = self.engine.server.address

        def check():
            self._post(self._network_checked, address, is_public_network(address))

        threading.Thread(target=check, daemon=True).start()

    def _network_checked(self, address, public):
        self._checking = False
        if self.engine.server.address != address:
            self.check_network()
            return
        self._panel.network_status(public)

    def allow_firewall(self):
        self._panel.action.configure(state="disabled")
        self._panel.note.configure(text="Waiting for Windows approval…")

        def configure():
            ok = request_firewall_setup(port=self.config.port)
            self._post(self._firewall_result, ok)

        threading.Thread(target=configure, daemon=True).start()

    def _firewall_result(self, ok):
        self._panel.action.configure(state="normal")
        self._panel.note.configure(
            text=(
                "Airdows is allowed on private local networks."
                if ok
                else "Setup was canceled or failed. You can try again from the tray."
            )
        )

    def quit(self):
        self._panel.root.quit()

    def _build_menu(self) -> Menu:
        return Menu(
            MenuItem(self._status_label, lambda: self._post(self._panel.show), default=True),
            MenuItem(
                self._now_playing_label,
                None,
                enabled=False,
                visible=lambda _: (
                    bool(self.engine.status.track_title) and not self.config.private_listening
                ),
            ),
            Menu.SEPARATOR,
            MenuItem("Compact player", lambda: self._post(self._panel.compact)),
            MenuItem("EQ & more settings…", lambda: self._post(self._panel.advanced)),
            MenuItem(
                "Disconnect",
                lambda: self._post(self.disconnect),
                enabled=lambda _: bool(self.engine.server.active_session),
            ),
            MenuItem("Output device", self._build_device_menu()),
            MenuItem("Sync offset", self._build_latency_menu()),
            MenuItem("Rename speaker…", lambda: self._post(self._panel.rename)),
            MenuItem("Refresh discovery", lambda: self._post(self.refresh_discovery)),
            Menu.SEPARATOR,
            MenuItem(
                "Start with Windows",
                lambda: self._post(self._toggle_autostart),
                checked=lambda _: is_autostart_enabled(),
            ),
            MenuItem("Allow on private networks…", lambda: self._post(self.allow_firewall)),
            Menu.SEPARATOR,
            MenuItem("Quit", lambda: self._post(self.quit)),
        )

    def _started(self, future):
        try:
            future.result()
        except Exception as exc:
            log.exception("Receiver startup failed")
            msg = f"Could not start Airdows on port {self.config.port}.\n\n{exc}"
            if 10048 in (getattr(exc, "winerror", None), getattr(exc, "errno", None)):
                msg = "Port is in use. If Airdows is already running, click its icon in the system tray."
            self._panel.error(msg)
            self.quit()
            return
        self._ready = True
        if self.config.auto_updates:
            self.check_updates(auto=True)
        self._refresh()
        self.check_network()

    def _run_receiver(self):
        """Initialize COM on the worker that opens and closes WASAPI streams."""
        ole = ctypes.WinDLL("ole32")
        # COINIT_MULTITHREADED. Both S_OK and S_FALSE need CoUninitialize.
        result = ole.CoInitializeEx(None, 0)
        if result < 0:
            log.warning("Audio thread COM initialization returned %#x", result & 0xFFFFFFFF)
        try:
            self._loop.run_forever()
        finally:
            if result >= 0:
                ole.CoUninitialize()

    def run(self, background=False):
        from ctypes import windll

        windll.user32.SetProcessDPIAware()
        set_app_id()
        self._panel = ReceiverPanel(self, render_tray_icon(size=128, style=self.config.icon_style))
        self._icon = pystray.Icon(
            "Airdows",
            icon=render_tray_icon(style=self.config.icon_style),
            title="Starting Airdows…",
            menu=self._build_menu(),
        )
        thread = threading.Thread(target=self._run_receiver, name="Receiver", daemon=True)
        thread.start()
        try:
            self._icon.run_detached()
            self._submit(self.engine.start(), self._started)
            if not background:
                self._panel.show()
            self._tick()
            self._panel.root.mainloop()
        finally:
            self._icon.stop()
            self.media.close()
            self._panel.root.destroy()
            try:
                asyncio.run_coroutine_threadsafe(self._shutdown(), self._loop).result(timeout=10)
            finally:
                self._loop.call_soon_threadsafe(self._loop.stop)
                thread.join(3)
                self._loop.close()

    async def _shutdown(self):
        if self._pending:
            await asyncio.gather(
                *(asyncio.wrap_future(f) for f in self._pending), return_exceptions=True
            )
        await self.engine.stop()
        tasks = [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await self._loop.shutdown_asyncgens()
        await self._loop.shutdown_default_executor()
