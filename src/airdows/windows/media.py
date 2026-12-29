"""Expose the current AirPlay session to Windows without showing the receiver window."""

from __future__ import annotations

import contextlib
import ctypes
import logging
from typing import TYPE_CHECKING

from ..app import PlaybackState

if TYPE_CHECKING:
    from .tray import AirdowsTrayApp

log = logging.getLogger("airdows.windows.media")


def set_app_id() -> None:
    # The Start menu shortcut uses the same identity, including for --background.
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("Airdows.Windows")
    except (AttributeError, OSError):
        log.debug("Could not set the Windows application ID", exc_info=True)


async def _thumbnail(png: bytes):
    """Pass only a bounded, re-encoded image to Windows, entirely in memory."""
    from winrt.windows.storage.streams import (
        DataWriter,
        InMemoryRandomAccessStream,
        RandomAccessStreamReference,
    )

    stream = InMemoryRandomAccessStream()
    writer = DataWriter(stream)
    writer.write_bytes(png)
    await writer.store_async()
    writer.detach_stream()
    stream.seek(0)
    return RandomAccessStreamReference.create_from_stream(stream)


class WindowsMedia:
    """Keep SMTC updates on the Tk thread. Native button events arrive on other threads."""

    def __init__(self, app: AirdowsTrayApp):
        self.app = app
        self.controls = None
        self.token = None
        self.initialized = False
        self.failed = False
        self.owner = None
        self.last_state = None
        self.art = None
        self.thumbnail = None

    def _open(self):
        from winrt.runtime import ApartmentType, init_apartment
        from winrt.windows.media import MediaPlaybackStatus, MediaPlaybackType
        from winrt.windows.media.interop import get_for_window

        if not self.initialized:
            init_apartment(ApartmentType.SINGLE_THREADED)
            self.initialized = True
        self.status = MediaPlaybackStatus
        self.music = MediaPlaybackType.MUSIC
        # wm_frame is Tk's real top-level HWND, including for a withdrawn root.
        self.controls = get_for_window(int(self.app._panel.root.wm_frame(), 0))
        self.controls.is_enabled = False
        self.token = self.controls.add_button_pressed(self._pressed)

    def _pressed(self, _sender, args):
        self.app._post(self._dispatch, self.owner, args.button.name.lower())

    def _dispatch(self, owner, action: str):
        engine = self.app.engine
        if owner is None or owner is not engine.server.active_session:
            return
        if action in ("play", "pause"):
            paused = engine.status.state == PlaybackState.PAUSED
            if (action == "play") != paused:
                return
            action = "toggle"
        if action in ("toggle", "previous", "next"):
            self.app._panel.mini.press(action)

    def refresh(self):
        engine = self.app.engine
        state = engine.status
        owner = engine.server.active_session
        if (
            not owner
            or state.state == PlaybackState.IDLE
            or getattr(getattr(self.app, "config", None), "private_listening", False) is True
        ):
            if self.owner is not None:
                self._clear()
            self.failed = False
            return
        if self.failed:
            return
        try:
            if self.controls is None:
                self._open()
            if self.owner is not owner:
                self._clear()
                self.owner = owner
            mini = self.app._panel.mini
            png = mini.png if mini.art is state.artwork else None
            if self.art is not png:
                self.art = png
                self.thumbnail = None
                self.last_state = None
                if png:
                    self.app._submit(_thumbnail(png), lambda f: self._art_ready(owner, png, f))

            paused = state.state == PlaybackState.PAUSED
            buttons = owner.controls(paused)
            title = state.track_title or state.client_name or "AirPlay"
            artist = state.track_artist or self.app.config.speaker_name
            album = state.track_album
            snapshot = (title, artist, album, paused, buttons)
            if self.last_state == snapshot:
                return
            ctl = self.controls
            if not self.last_state or self.last_state[:3] != snapshot[:3]:
                display = ctl.display_updater
                display.clear_all()
                display.type = self.music
                props = display.music_properties
                props.title = title[:512].replace("\0", "")
                props.artist = artist[:512].replace("\0", "")
                props.album_title = album[:512].replace("\0", "")
                if self.thumbnail is not None:
                    display.thumbnail = self.thumbnail
                display.update()
            ctl.is_play_enabled = "play" in buttons or "toggle" in buttons
            ctl.is_pause_enabled = "pause" in buttons or "toggle" in buttons
            ctl.is_previous_enabled = "previous" in buttons
            ctl.is_next_enabled = "next" in buttons
            ctl.is_enabled = True
            ctl.playback_status = self.status.PAUSED if paused else self.status.PLAYING
            self.last_state = snapshot
        except Exception:
            # Optional desktop integration must never stop the tray or steal focus.
            self.failed = True
            log.warning("Windows media controls unavailable for this stream", exc_info=True)
            self._clear()

    def _art_ready(self, owner, png, future):
        if self.owner is not owner or self.art is not png or future.cancelled():
            return
        if future.exception():
            log.warning("Windows could not load this cover: %s", future.exception())
            return
        self.thumbnail = future.result()
        self.last_state = None

    def _clear(self):
        self.owner = self.art = self.thumbnail = self.last_state = None
        if self.controls is not None:
            with contextlib.suppress(OSError, RuntimeError):
                self.controls.playback_status = self.status.CLOSED
                self.controls.is_enabled = False
                self.controls.display_updater.clear_all()
                self.controls.display_updater.update()

    def close(self):
        self._clear()
        if self.controls is not None and self.token is not None:
            with contextlib.suppress(OSError, RuntimeError):
                self.controls.remove_button_pressed(self.token)
        self.token = self.controls = None
        if self.initialized:
            from winrt.runtime import uninit_apartment

            uninit_apartment()
            self.initialized = False
