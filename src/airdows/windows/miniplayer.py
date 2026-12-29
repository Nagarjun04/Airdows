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


def transport_icon(action: str, size: int, enabled: bool, foreground=INK) -> Image.Image:
    image = Image.new("RGBA", (120, 120))
    pen = ImageDraw.Draw(image)
    ink = foreground if enabled else "#96aba5"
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
        self.size = panel.px(192)
        self.width = panel.px(334)
        self.dimensions = (panel.px(380), panel.px(232))
        self.surface = panel.color(WHITE)
        self.base = album_scene(record_icon(self.size), *self.dimensions, self.surface)
        self.current = self.base
        self.placeholder = ImageTk.PhotoImage(self.base)
        self.cover = panel.place(
            tk.Label(row, image=self.placeholder, bg=row["bg"], bd=0), 0, 0, 380, 232
        )
        self.title = panel.label(row, "", 20, 229, 340, 29, 21, bold=True, anchor="center")
        self.artist = panel.label(row, "", 20, 258, 340, 22, 15, color=MUTED, anchor="center")
        self.icons = {
            (name, enabled): ImageTk.PhotoImage(
                transport_icon(name, panel.px(44), enabled, panel.color(INK))
            )
            for name in ("play", "pause", "next", "previous")
            for enabled in (False, True)
        }
        self.buttons = {}
        for action in ("previous", "toggle", "next"):
            button = tk.Button(
                row,
                command=lambda a=action: self.press(a),
                bg=self.surface,
                activebackground=panel.color(MINT),
                relief="flat",
                overrelief="flat",
                borderwidth=0,
                highlightthickness=1,
                highlightcolor=ACCENT,
                highlightbackground=self.surface,
                takefocus=True,
                padx=0,
                pady=0,
            )
            self.buttons[action] = button
        self.line = tk.Canvas(row, bg=self.surface, highlightthickness=0, bd=0, takefocus=False)
        self.line.bind("<Button-1>", lambda event: self.seek(event.x / max(1, self.line.winfo_width())))
        for key, delta in (("<Left>", -10), ("<Right>", 10)):
            self.line.bind(key, lambda _, d=delta: self.seek(delta=d))
        self.elapsed = panel.label(row, "", 16, 231, 54, 17, 11, color=MUTED, anchor="center")
        self.end = panel.label(row, "", 310, 231, 54, 17, 11, color=MUTED, anchor="center")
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
            if not self.art:
                self.current = self.base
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
                return album_scene(image, *self.dimensions, self.surface), png
            return None

        def ready(future):
            if not self.cover.winfo_exists():
                return
            self.loading = False
            if self.art is not data:
                self._load_art()
                return
            if not future.cancelled() and not future.exception() and (result := future.result()):
                image, self.png = result
                old = self.current

                def fade(step):
                    if self.art is not data or not self.cover.winfo_exists():
                        return
                    self.current = Image.blend(old, image, step / 8) if step < 8 else image
                    self.photo = ImageTk.PhotoImage(self.current)
                    self.cover.configure(image=self.photo)
                    if step < 8:
                        self.cover.after(22, fade, step + 1)

                fade(1 if self.cover.winfo_viewable() else 8)
            else:
                self.cover.configure(image=self.placeholder)

        self.app._submit(asyncio.to_thread(prepare), ready)

    def progress(self, session, available):
        at, total = session.progress() if session and hasattr(session, "progress") else (0, 0)
        if not total:
            for w in (self.line, self.elapsed, self.end):
                w.place_forget()
            return False

        def stamp(value):
            return f"{int(value) // 60}:{int(value) % 60:02d}"

        p = self.panel
        for widget, x, value in ((self.elapsed, 16, at), (self.end, 310, total)):
            widget.configure(text=stamp(value))
            p.place(widget, x, 281, 54, 17)
        p.place(self.line, 72, 282, 236, 16)
        enabled = "seek" in available
        self.line.configure(takefocus=enabled, cursor="hand2" if enabled else "")
        self.line.delete("all")
        for end, color in ((236, MINT), (236 * at / total, ACCENT)):
            self.line.create_line(0, p.px(8), p.px(end), p.px(8), fill=p.color(color), width=p.px(4))
        x = p.px(236 * at / total)
        if enabled:
            self.line.create_oval(
                x - p.px(5), p.px(3), x + p.px(5), p.px(13), fill=p.color(ACCENT), outline=""
            )
        return True

    def seek(self, fraction=None, delta=0):
        session = self.app.engine.server.active_session
        if not session or self.busy or "seek" not in session.controls(False):
            return
        at, total = session.progress()
        to = at + delta if fraction is None else total * fraction
        self.busy = True

        def done(result):
            self.busy = False
            if session is self.app.engine.server.active_session and (
                result.cancelled() or result.exception() or not result.result()
            ):
                self.message = "Seek on your iPhone"

        self.app._submit(session.seek(max(0, min(total, to))), done)

    def refresh_controls(self):
        engine = self.app.engine
        session = engine.server.active_session
        paused = engine.status.state == PlaybackState.PAUSED
        available = session.controls(paused) if session else {}
        timeline = self.progress(session, available) if self.panel.root.winfo_viewable() else False
        state = (
            session,
            timeline,
            paused,
            available,
            self.busy,
            self.message,
            self.app.config.speaker_name,
        )
        if self.last_controls == state:
            return
        self.last_controls = state
        for i, (key, button) in enumerate(self.buttons.items()):
            if not available:
                button.place_forget()
                continue
            self.panel.place(button, 95 + 68 * i, 300 if timeline else 288, 54, 50)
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
            self.panel.place(self.note, 20, 306 if timeline else 294, 340, 30)
            self.note.lift()
        else:
            self.note.place_forget()
        if self.message:
            self.artist.configure(text=self.message, fg="#925004")
        else:
            self.artist.configure(text=self.artist_text, fg=self.panel.color(MUTED))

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
            if self.cover.winfo_exists():
                self.refresh_controls()

        self.app._submit(session.send_control(action, paused), done)
