"""Compact, session-bound playback controls and in-memory sender artwork."""

from __future__ import annotations

import asyncio
import io
import tkinter as tk
import tkinter.font as tkfont

from PIL import Image, ImageDraw, ImageOps, ImageTk

from ..app import PlaybackState
from ..protocol.rtsp import MAX_COVER_BYTES
from .artwork import ACCENT, INK, MINT, MUTED, WHITE, album_scene


def decode_cover(data: bytes, size: int) -> Image.Image | None:
    """Bound work on untrusted cover data. Never load remote URLs or save album art."""
    if not data or len(data) > MAX_COVER_BYTES:
        return None
    try:
        with Image.open(io.BytesIO(data), formats=("JPEG", "PNG", "WEBP")) as source:
            if source.width * source.height > 12_000_000 or max(source.size) > 8192:
                return None
            source.draft("RGB", (size, size))
            return ImageOps.fit(source.convert("RGB"), (size, size), method=Image.Resampling.LANCZOS)
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
        return None


def prepare_cover(data: bytes, size: int) -> tuple[Image.Image, bytes] | None:
    cover = decode_cover(data, max(256, size))
    if cover is None:
        return None
    cover.info.clear()
    buf = io.BytesIO()
    cover.save(buf, format="PNG")
    return cover.resize((size, size), Image.Resampling.LANCZOS), buf.getvalue()


def record_icon(size: int) -> Image.Image:
    image = Image.new("RGB", (256, 256), MINT)
    pen = ImageDraw.Draw(image)
    pen.ellipse((24, 24, 232, 232), fill=INK)
    for r in range(56, 100, 9):
        pen.ellipse((128 - r, 128 - r, 128 + r, 128 + r), outline="#35544c", width=2)
    pen.ellipse((84, 84, 172, 172), fill="#3dc79b")
    pen.ellipse((116, 116, 140, 140), fill=INK)
    return image.resize((size, size), Image.Resampling.LANCZOS)


def transport_icon(action: str, size: int, enabled: bool) -> Image.Image:
    image = Image.new("RGBA", (120, 120))
    pen = ImageDraw.Draw(image)
    ink = INK if enabled else "#96aba5"
    if action in ("play", "pause"):
        pen.ellipse((1, 1, 118, 118), fill=ACCENT if enabled else "#96aba5")
        if action == "play":
            pen.polygon([(47, 32), (47, 88), (87, 60)], fill="white")
        else:
            for x in (39, 67):
                pen.rounded_rectangle((x, 36, x + 13, 84), radius=3, fill="white")
    else:
        pen.polygon([(35, 34), (35, 86), (73, 60)], fill=ink)
        pen.rounded_rectangle((74, 34, 83, 86), radius=2, fill=ink)
        if action == "previous":
            image = ImageOps.mirror(image)
    return image.resize((size, size), Image.Resampling.LANCZOS)


def _fit(label: tk.Label, value: str, width: int) -> str:
    text = " ".join(value.replace("\0", "").split())[:256]
    font = tkfont.Font(font=label.cget("font"))
    if font.measure(text) <= width:
        return text
    low, high = 0, len(text)
    while low < high:
        mid = (low + high + 1) // 2
        if font.measure(text[:mid] + "…") <= width:
            low = mid
        else:
            high = mid - 1
    return text[:low].rstrip() + "…"


class MiniPlayer:
    def __init__(self, panel, row):
        self.app = panel.app
        self.size = panel.px(152)
        self.width = panel.px(334)
        self.dimensions = (panel.px(380), panel.px(184))
        self.placeholder = ImageTk.PhotoImage(album_scene(record_icon(self.size), *self.dimensions))
        self.cover = panel.place(
            tk.Label(row, image=self.placeholder, bg=row["bg"], bd=0), 0, 0, 380, 184
        )
        self.title = panel.label(row, "", 20, 182, 340, 28, 20, bold=True, anchor="center")
        self.artist = panel.label(row, "", 20, 210, 340, 22, 15, color=MUTED, anchor="center")
        self.icons = {
            (name, enabled): ImageTk.PhotoImage(transport_icon(name, panel.px(47), enabled))
            for name in ("play", "pause", "next", "previous")
            for enabled in (False, True)
        }
        self.buttons = {}
        for action in ("previous", "toggle", "next"):
            button = tk.Button(
                row,
                command=lambda a=action: self.press(a),
                bg=WHITE,
                activebackground=MINT,
                relief="flat",
                overrelief="flat",
                borderwidth=0,
                highlightthickness=1,
                highlightcolor=ACCENT,
                highlightbackground=WHITE,
                takefocus=True,
                padx=0,
                pady=0,
            )
            self.buttons[action] = button
        self.note = panel.label(row, "", 20, 245, 340, 30, 14, color=MUTED, anchor="center")
        self.note.place_forget()
        self.panel = panel
        self.art = None
        self.png = None
        self.photo = None
        self.loading = False
        self.busy = False
        self.message = ""
        self.last_controls = None
        self.artist_text = ""

    def refresh(self, status):
        title = status.track_title or status.client_name or "AirPlay"
        artist = status.track_artist or status.track_album or self.app.config.speaker_name
        self.title.configure(text=_fit(self.title, title, self.width))
        self.artist_text = _fit(self.artist, artist, self.width)
        self.artist.configure(text=self.message or self.artist_text)
        if status.artwork is not self.art:
            self.art = status.artwork
            self.png = None
            self.photo = None
            self.cover.configure(image=self.placeholder)
            self._load_art()
        if status.state == PlaybackState.IDLE:
            self.message = ""
        self.refresh_controls()

    def _load_art(self):
        if not self.art or self.loading:
            return
        self.loading = True
        data = self.art

        def prepare():
            if result := prepare_cover(data, self.size):
                image, png = result
                return album_scene(image, *self.dimensions), png
            return None

        def ready(future):
            self.loading = False
            if self.art is not data:
                self._load_art()
                return
            if not future.cancelled() and not future.exception() and (result := future.result()):
                image, self.png = result
                self.photo = ImageTk.PhotoImage(image)
                self.cover.configure(image=self.photo)

        self.app._submit(asyncio.to_thread(prepare), ready)

    def refresh_controls(self):
        engine = self.app.engine
        session = engine.server.active_session
        paused = engine.status.state == PlaybackState.PAUSED
        available = session.controls(paused) if session else {}
        state = (session, paused, available, self.busy, self.message, self.app.config.speaker_name)
        if self.last_controls == state:
            return
        self.last_controls = state
        for i, (key, button) in enumerate(self.buttons.items()):
            if not available:
                button.place_forget()
                continue
            self.panel.place(button, 95 + 68 * i, 235, 54, 54)
            action = ("play" if paused else "pause") if key == "toggle" else key
            enabled = key in available and not self.busy
            button.configure(
                text=action.title(),
                image=self.icons[action, enabled],
                state="normal" if enabled else "disabled",
                cursor="hand2" if enabled else "",
            )
        if not available:
            self.note.configure(text="Use the playback controls on your iPhone")
            self.panel.place(self.note, 20, 245, 340, 30)
            self.note.lift()
        else:
            self.note.place_forget()
        if self.message:
            self.artist.configure(text=self.message, fg="#925004")
        else:
            self.artist.configure(text=self.artist_text, fg=MUTED)

    def press(self, action):
        engine = self.app.engine
        session = engine.server.active_session
        paused = engine.status.state == PlaybackState.PAUSED
        if self.busy or not session or action not in session.controls(paused):
            return
        self.busy = True
        self.message = ""
        self.refresh_controls()

        def done(future):
            self.busy = False
            if session is engine.server.active_session and (
                future.cancelled() or future.exception() or not future.result()
            ):
                self.message = "Use controls on iPhone"
            self.refresh_controls()

        self.app._submit(session.send_control(action, paused), done)
