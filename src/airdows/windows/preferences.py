"""Additional receiver settings, live diagnostics and compact playback."""

import asyncio
import json
import os
import tkinter as tk
import webbrowser
from pathlib import Path
from tkinter import filedialog, messagebox, simpledialog

from PIL import ImageTk

from .. import __version__
from ..app import PlaybackState
from ..audio import list_wasapi_output_devices
from ..audio.effects import BANDS, PRESETS, preset_name, spectrum
from ..discovery import detect_local_ipv4_addresses
from ..protocol.rooms import local_peer
from ..updates import RELEASES, REPOSITORY, SUPPORT
from .access import network_id
from .artwork import ACCENT, INK, MUTED, PAPER, RULE, WHITE, rounded
from .miniplayer import _fit, decode_cover, record_icon, transport_icon
from .options import Options
from .volume import app_mixer_level

ROOM_KEYS = (
    "output_device",
    "master_volume",
    "latency_offset_ms",
    "channel",
    "sync_role",
    "reference_ip",
)


def window(panel, title, width, height, *, visible=True):
    win = tk.Toplevel(panel.root, bg=panel.color(WHITE))
    win.withdraw()
    win.title(title)
    win.resizable(False, False)
    w, h = panel.px(width), panel.px(height)
    x = max(0, (win.winfo_screenwidth() - w) // 2)
    y = max(0, (win.winfo_screenheight() - h) // 2 - panel.px(20))
    win.geometry(f"{w}x{h}+{x}+{y}")
    from .desktop import backdrop

    backdrop(win, panel.dark, panel.app.config.backdrop)
    if visible:
        win.deiconify()
    return win


def request_playback(panel, host, verified, result, answer, switch=None):
    if result.done():
        return
    win = window(panel, "Airdows", 404, 174)
    win.attributes("-topmost", True)

    def done(choice=None):
        win.destroy()
        answer(choice)

    panel.label(
        win,
        "Replace current playback?" if switch else "Allow AirPlay playback?",
        20,
        14,
        364,
        32,
        19,
        bold=True,
    )
    panel.label(
        win, (f"{switch[:22]}  ·  {host}" if switch else f"Request from {host}"), 20, 50, 364, 24, 14
    )
    panel.label(
        win,
        "Switching disconnects the current sender."
        if switch
        else "Verified pairing"
        if verified
        else "Unverified device  ·  Allow only if you recognize it.",
        20,
        77,
        364,
        22,
        13,
        color=MUTED,
    )
    panel.button(win, "Deny", done, 18, 115, 82, 40, pill=PAPER)
    if verified:
        panel.button(win, "Trust device", lambda: done("trust"), 107, 115, 133, 40, pill=PAPER)
    panel.button(
        win,
        "Switch" if switch else "Allow once",
        lambda: done("once"),
        246,
        115,
        140,
        40,
        pill=ACCENT,
        color=WHITE,
    )
    win.protocol("WM_DELETE_WINDOW", done)
    win.bind("<Escape>", lambda _: done())

    def expire():
        if result.done():
            win.destroy()
        else:
            win.after(250, expire)

    expire()


class Floating:
    def __init__(self, panel, *, flyout=False, widget=False):
        from .level import Level

        self.panel = panel
        self.widget = widget
        self.flyout = flyout
        self.win = win = window(panel, "Airdows", 372, 164, visible=False)
        if flyout or widget:
            win.overrideredirect(True)
            win.geometry(
                f"+{max(0, win.winfo_screenwidth() - panel.px(394))}+{panel.px(48) if widget else max(0, win.winfo_screenheight() - panel.px(242))}"
            )
        self.level = Level(panel, win, 14, 121, 344)
        win.attributes("-topmost", flyout or (panel.app.config.always_on_top and not widget))
        win.protocol("WM_DELETE_WINDOW", self.close)
        win.bind("<Escape>", lambda _: self.close())
        self.cover = panel.label(win, "", 14, 15, 88, 88)
        self.title = panel.label(win, "", 117, 11, 154, 26, 16, bold=True)
        self.artist = panel.label(win, "", 117, 38, 235, 20, 13, color=MUTED)
        panel.button(win, "Open", panel.show, 320, 10, 48, 27, size=12)
        panel.button(win, "EQ", panel.advanced, 274, 10, 41, 27, size=12, bold=True)
        win.bind("<Control-e>", lambda _: panel.advanced())
        self.buttons = {}
        for i, key in enumerate(("previous", "toggle", "next")):
            self.buttons[key] = panel.button(
                win, key.title(), lambda k=key: panel.mini.press(k), 112 + 59 * i, 61, 46, 44
            )
        self.pin = panel.button(win, "", self.toggle_pin, 293, 67, 69, 30, pill=PAPER, size=12)
        self.last = None
        self.refresh()
        if widget:
            self.pin.configure(text="Close", command=self.close)

            def grab(e):
                self.drag = (e.x_root - win.winfo_x(), e.y_root - win.winfo_y())

            def move(e):
                win.geometry(f"+{max(0, e.x_root - self.drag[0])}+{max(0, e.y_root - self.drag[1])}")

            for handle in (self.title, self.cover, self.artist):
                handle.bind("<Button-1>", grab)
                handle.bind("<B1-Motion>", move)
                handle.configure(cursor="fleur")
        win.deiconify()
        if flyout:
            win.focus_force()
            win.bind("<FocusOut>", lambda e: win.after(100, self.dismiss))

    def dismiss(self):
        if self.win.winfo_exists():
            focus = self.win.focus_displayof()
            if focus and focus.winfo_toplevel() == self.win:
                return
            self.close()

    def close(self):
        if self.widget:
            self.panel.app.config.desktop_widget = False
            self.panel.app.config.save()
            self.panel.widget = None
            if self.panel.tools.tab == "Player":
                self.panel.tools.page("Player")
        elif self.panel.floating is self:
            self.panel.floating = None
        self.win.destroy()

    def toggle_pin(self):
        cfg = self.panel.app.config
        if self.flyout:
            self.panel.compact()
            return
        cfg.always_on_top = not cfg.always_on_top
        cfg.save()
        self.win.attributes("-topmost", cfg.always_on_top)
        self.refresh()

    def refresh(self):
        p = self.panel
        self.level.refresh()
        state = p.app.engine.status
        mini = p.mini
        paused = state.state == PlaybackState.PAUSED
        owner = p.app.engine.server.active_session
        active = owner.controls(paused) if owner else {}
        private = p.app.config.private_listening and (self.flyout or self.widget)
        snapshot = (
            private,
            state.track_title,
            state.track_artist,
            mini.png,
            state.state,
            mini.busy,
            active,
            p.app.config.always_on_top,
            p.app.config.speaker_name,
        )
        if self.last == snapshot:
            return
        self.last = snapshot
        cover = decode_cover(mini.png, p.px(88)) if mini.png and not private else None
        self.photo = ImageTk.PhotoImage(rounded(cover or record_icon(p.px(88)), p.px(12)))
        self.cover.configure(image=self.photo)
        self.title.configure(
            text=_fit(
                self.title,
                p.app.config.speaker_name if private else state.track_title or p.app.config.speaker_name,
                p.px(150),
            )
        )
        self.artist.configure(
            text=_fit(
                self.artist,
                p.app.status_text() if private else state.track_artist or p.app.status_text(),
                p.px(225),
            )
        )
        self.pin.configure(
            text="Close"
            if self.widget
            else "Float"
            if self.flyout
            else "Unpin"
            if p.app.config.always_on_top
            else "Pin"
        )
        for key, button in self.buttons.items():
            action = ("play" if paused else "pause") if key == "toggle" else key
            enabled = key in active and not mini.busy
            button.photo = ImageTk.PhotoImage(transport_icon(action, p.px(38), enabled, p.color(INK)))
            button.configure(image=button.photo, state="normal" if enabled else "disabled")


class Preferences(Options):
    tabs = (
        "General",
        "Sound",
        "Studio",
        "Signal",
        "Rooms",
        "Player",
        "Access",
        "Live",
        "Windows",
        "Updates",
        "About",
    )

    def __init__(self, panel):
        self.p = panel
        self.app = panel.app
        self.cfg = self.app.config
        self.engine = self.app.engine
        self.win = win = window(panel, "Airdows settings", 666, 504, visible=False)
        win.bind("<Escape>", lambda _: panel.page(False))
        win.protocol("WM_DELETE_WINDOW", lambda: panel.page(False))
        bar = panel.place(tk.Frame(win, bg=panel.color(PAPER)), 0, 0, 165, 504)
        panel.place(tk.Label(bar, image=panel.logo, bg=panel.color(PAPER), bd=0), 16, 22, 30, 30)
        panel.label(bar, "Airdows", 54, 22, 105, 30, 18, bold=True, bg=PAPER)
        self.links = {}
        for n, name in enumerate(self.tabs):
            self.links[name] = panel.button(
                bar,
                "    " + name,
                lambda k=name: self.page(k),
                10,
                61 + n * 35,
                145,
                33,
                bg=PAPER,
                color=INK,
                anchor="w",
                bold=True,
            )
        panel.label(
            bar, "VERSION  " + __version__, 24, 452, 130, 26, 11, bold=True, color=MUTED, bg=PAPER
        )
        self.body = None
        self.tab = ""
        self.win.after(100, self.live)

    def page(self, tab):
        self.tab = tab
        if self.body:
            if self.body in (self.p.settings, self.p.signal):
                self.body.place_forget()
            else:
                self.body.destroy()
        for key, button in self.links.items():
            color = self.p.color(ACCENT if tab == key else MUTED)
            button.configure(
                fg=color, activeforeground=color, text=("  ●  " if tab == key else "      ") + key
            )
        if tab in ("General", "Signal"):
            self.body = self.p.place(
                self.p.settings if tab == "General" else self.p.signal, 165, 0, 501, 504
            )
            if tab == "Signal":
                self.signal()
            return
        self.body = self.p.place(tk.Frame(self.win, bg=self.p.color(WHITE)), 165, 0, 501, 504)
        title = {
            "Sound": "Sound",
            "Studio": "Listening studio",
            "Windows": "Windows & shortcuts",
            "Updates": "Updates & rollback",
            "Rooms": "Speakers & rooms",
            "Player": "Player & appearance",
            "Access": "Access & privacy",
            "Live": "Live audio",
            "About": "About Airdows",
        }[tab]
        self.label(title, 20, 23, True, INK)
        getattr(self, "build_" + tab.lower())()

    def label(self, text, y, size=14, bold=False, color=MUTED, x=24, w=452, h=32):
        return self.p.label(self.body, text, x, y, w, h, size, bold=bold, color=color)

    def action(self, text, command, x, y, w, primary=False):
        return self.p.button(
            self.body,
            text,
            command,
            x,
            y,
            w,
            37,
            size=13,
            bold=True,
            pill=ACCENT if primary else PAPER,
            color=WHITE if primary else ACCENT,
        )

    def separator(self, y):
        self.p.place(tk.Frame(self.body, bg=self.p.color(RULE)), 24, y, 452, 1)

    def menu(self, text, items, callback, x, y, w):
        def show():
            popup = tk.Menu(self.body, tearoff=0)
            for name in items:
                popup.add_command(label=name, command=lambda v=name: callback(v))
            popup.tk_popup(btn.winfo_rootx(), btn.winfo_rooty() + btn.winfo_height())

        btn = self.action(text + "   ▾", show, x, y, w)
        if not items:
            btn.configure(state="disabled")
        return btn

    def choice(self, label, key, items, y, callback=None):
        self.label(label, y + 2, 14, True, INK, w=247)
        self.menu(
            str(getattr(self.cfg, key)), items, callback or (lambda v: self.set(key, v)), 279, y, 198
        )

    def toggle(self, label, key, y, callback=None, *, x=24):
        self.label(label, y + 2, 14, True, INK, x=x, w=408 - x)
        value = tk.BooleanVar(self.win, value=getattr(self.cfg, key))
        btn = self.p.switch(self.body, label, value, lambda: (callback or self.set)(key, value.get()), y)
        self.p.place(btn, 422, y, 54, 36)

    def set(self, key, value):
        changes = {key: value}
        if key == "auto_updates" and not value:
            changes["auto_download"] = False
        if key == "auto_download" and value:
            changes["auto_updates"] = True
        if key in ("eq_db", "boost_db", "eq_preamp_db"):
            changes["original"] = False
        try:
            self.cfg.change_and_save(**changes)
        except (OSError, ValueError):
            self.page(self.tab)
            messagebox.showerror(
                "Airdows",
                "Could not save settings. Check your Windows account and file permissions.",
                parent=self.win,
            )
            return
        if key in ("theme", "icon_style"):
            from .tray import render_tray_icon

            self.app._last_state = None
            self.p.appearance(render_tray_icon(size=128, style=self.cfg.icon_style))
            self.p.advanced("Player")
        elif key in (
            "eq_db",
            "parametric",
            "dynamic_bass",
            "normalize",
            "crossfeed",
            "original",
            "eq_preamp_db",
            "eq_bypass",
            "boost_db",
            "master_volume",
            "exclusive",
            "channel",
            "visualizer",
            "buffer_mode",
            "latency_offset_ms",
            "sync_role",
            "reference_ip",
        ):
            self.apply_audio()
        elif self.win.winfo_exists():
            self.page(self.tab)
        self.app._refresh()

    def apply_audio(self, change_device=False):
        async def apply():
            self.engine.player.configure(self.cfg)
            if self.cfg.sync_role != "Follow" or self.engine.server.rooms.peer != self.cfg.reference_ip:
                self.engine.server.rooms.reset()
            if change_device:
                self.engine.switch_output_device(self.cfg.output_device)
            self.cfg.save()

        self.app._submit(apply(), self.finished)

    def finished(self, future):
        if future.exception():
            messagebox.showerror(
                "Airdows",
                str(future.exception()),
                parent=self.win if self.win.winfo_exists() else self.p.root,
            )
        self.app._refresh()
        self.p.network_status(self.p.public)
        if self.win.winfo_exists():
            self.page(self.tab)

    def number(self, label, key, low, high, scale=1):
        v = simpledialog.askinteger(
            "Airdows",
            label,
            parent=self.win,
            initialvalue=round(getattr(self.cfg, key) * scale),
            minvalue=low,
            maxvalue=high,
        )
        if v is not None:
            self.set(key, v / scale if scale != 1 else v)

    def open_mixer(self):
        try:
            os.startfile("ms-settings:apps-volume")
        except OSError:
            messagebox.showinfo(
                "Airdows", "Open Volume mixer in Windows Sound settings.", parent=self.win
            )

    def update_mixer(self):
        if self.engine.status.state == PlaybackState.IDLE or self.engine.player.exclusive_active:
            self.mixer.configure(text="Windows volume mixer  ↗")
            return
        if getattr(self, "_reading", False):
            return

        async def read():
            name = self.engine.player.active_output_name()
            return await asyncio.to_thread(app_mixer_level, name)

        def done(future):
            self._reading = False
            if not self.win.winfo_exists() or self.tab != "Sound":
                return
            level = None if future.cancelled() or future.exception() else future.result()
            text = f"Airdows mixer  {level}  ↗" if level else "Windows volume mixer  ↗"
            self.mixer.configure(text=text)

        self._reading = True
        self.app._submit(read(), done)

    def build_sound(self):
        self.mixer = self.action("Windows volume mixer  ↗", self.open_mixer, 247, 16, 230)
        self._mixer_tick = 0
        self.label("Equalizer", 66, 15, True, INK, w=100)
        self.compare = self.action(
            "Enable EQ" if self.cfg.eq_bypass else "Bypass EQ",
            self.bypass,
            146,
            62,
            121,
            self.cfg.eq_bypass,
        )
        preset = preset_name(self.cfg.eq_db)
        self.preset = self.menu(preset, PRESETS, self.select_preset, 279, 62, 198)
        self.gains = []
        for i, hz in enumerate(BANDS):
            x = 23 + i * 46
            level = tk.IntVar(self.body, value=self.cfg.eq_db[i])
            self.gains.append(level)
            self.band(x, level)
            self.p.label(
                self.body,
                str(hz) if hz < 1000 else f"{hz // 1000}k",
                x,
                225,
                43,
                20,
                11,
                color=MUTED,
                anchor="center",
            )
        self.preamp = self.menu(
            f"Preamp  {self.cfg.eq_preamp_db} dB",
            [f"{i} dB" for i in range(0, -13, -1)],
            self.set_preamp,
            20,
            246,
            167,
        )
        self.reduction = self.p.label(self.body, "", 192, 250, 280, 30, 12, color=MUTED, anchor="e")
        self.meter()
        self.separator(290)
        self.label("Quiet audio boost", 298, 14, True, INK, w=236)
        boosts = {"Off": 0, "+3 dB": 3, "+6 dB": 6, "+9 dB": 9, "+12 dB": 12}
        self.boost = self.menu(
            f"+{self.cfg.boost_db} dB" if self.cfg.boost_db else "Off",
            boosts,
            lambda label: self.set("boost_db", boosts[label]),
            279,
            296,
            198,
        )
        self.label("Start low with headphones. Boost works with EQ bypassed.", 329, 12)
        self.choice("Playback buffer", "buffer_mode", ["Standard", "Adaptive", "Low latency"], 360)
        self.toggle("WASAPI exclusive on reconnect · app volume", "exclusive", 402)
        self.label("Phone volume limit", 447, 14, True, INK, w=225)
        self.action(
            f"{self.cfg.volume_limit}%   ›",
            lambda: self.number("Maximum phone volume command (%)", "volume_limit", 0, 100),
            305,
            444,
            172,
        )

    def band(self, x, level):
        p = self.p
        rail = tk.Canvas(
            self.body,
            bg=p.color(WHITE),
            bd=0,
            highlightthickness=1,
            highlightbackground=p.color(WHITE),
            highlightcolor=p.color(ACCENT),
            takefocus=True,
            cursor="sb_v_double_arrow",
        )
        p.place(rail, x, 105, 43, 116)

        def draw(value):
            value = max(-12, min(12, round(value)))
            level.set(value)
            rail.delete("all")
            y = p.px(54 - value * 3.5)
            middle = p.px(21)
            rail.create_line(
                middle, p.px(12), middle, p.px(96), width=p.px(6), capstyle="round", fill=p.color(RULE)
            )
            rail.create_line(
                middle, p.px(54), middle, y, width=p.px(6), capstyle="round", fill=p.color(ACCENT)
            )
            r = p.px(7)
            rail.create_oval(
                middle - r,
                y - r,
                middle + r,
                y + r,
                outline=p.color(ACCENT),
                fill=p.color(WHITE),
                width=p.px(2),
            )
            rail.create_text(
                middle,
                p.px(108),
                text=f"{value:+d}" if value else "0",
                font=p.font(11, True),
                fill=p.color(ACCENT),
            )

        def change(value):
            draw(value)
            self.adjust(None, save=False)

        def press(event):
            rail.focus_set()
            change((54 - event.y / p.scale) / 3.5)

        draw(level.get())
        rail.bind("<Double-Button-1>", lambda _: change(0))
        for event in ("<Button-1>", "<B1-Motion>"):
            rail.bind(event, press)
        for key, delta in (("<Up>", 1), ("<Down>", -1)):
            rail.bind(key, lambda _, d=delta: change(level.get() + d))
        rail.bind("<ButtonRelease-1>", self.adjust)
        rail.bind("<KeyRelease>", self.adjust)

    def adjust(self, _event, save=True):
        levels = [g.get() for g in self.gains]
        if levels != self.cfg.eq_db:
            self.cfg.eq_db = levels
            self.cfg.original = False
            self.cfg.eq_bypass = False
            self.preset.configure(text=preset_name(levels) + "   ▾")
            self.compare.configure(text="Bypass EQ")
            self.p.refresh_eq()
            self.meter()
            # Coalesce pointer motion without delaying the final setting.
            if getattr(self, "_drag", None) is None:
                self._drag = self.win.after(22, self.preview)
        if save:
            self.preview()
            self.cfg.save()

    def preview(self):
        if getattr(self, "_drag", None) is not None:
            self.win.after_cancel(self._drag)
            self._drag = None

        async def configure():
            self.engine.player.configure(self.cfg)

        self.app._submit(configure(), lambda done: done.result())

    def bypass(self):
        self.set("eq_bypass", not self.cfg.eq_bypass)

    def select_preset(self, name):
        self.cfg.eq_bypass = False
        if name == "Flat":
            self.cfg.parametric = []
            self.cfg.eq_preamp_db = 0
        self.set("eq_db", list(PRESETS[name]))

    def set_preamp(self, label):
        self.cfg.eq_bypass = False
        self.set("eq_preamp_db", int(label.split()[0]))

    def meter(self):
        amount = self.engine.player.stats()["peak_reduction_db"]
        self.reduction.configure(
            text=(
                f"Peak protection   −{amount:.1f} dB"
                if amount > 0
                else "EQ and preamp bypassed"
                if self.cfg.eq_bypass
                else "±12 dB   ·   Double-click a band to reset"
            )
        )

    def build_rooms(self):
        self.label("Select both PCs in AirPlay. Use one Reference and one Follow.", 56, 13)
        self.choice("This speaker", "channel", ["Stereo", "Left", "Right"], 99)
        self.choice("Clock role", "sync_role", ["Independent", "Reference", "Follow"], 147, self.role)
        self.peer = self.label("", 188, 13)
        if self.cfg.sync_role == "Follow":
            self.action("Edit IP", lambda: self.role("Follow"), 377, 186, 98)
        self.label("Speaker level", 233, 14, True, INK, w=230)
        self.action(
            f"{self.cfg.master_volume:.0%}   ›",
            lambda: self.number("Local speaker level (%)", "master_volume", 0, 100, 100),
            279,
            231,
            198,
        )
        self.label("Extra delay", 281, 14, True, INK, w=230)
        self.action(
            f"{self.cfg.latency_offset_ms} ms   ›",
            lambda: self.number("Delay in milliseconds", "latency_offset_ms", 0, 1500),
            279,
            279,
            198,
        )
        self.separator(332)
        self.label("Room profiles", 343, 15, True, INK, w=233)
        self.action("Calibrate sync…", self.calibrate, 278, 337, 201)
        self.label("Recall the output, level, delay, stereo channel and clock role.", 373, 13)
        self.action("Save as…", self.save_room, 20, 420, 135, True)
        self.menu("Load", list(self.cfg.rooms), self.load_room, 171, 420, 144)
        self.menu("Delete", list(self.cfg.rooms), self.delete_room, 331, 420, 146)

    def role(self, role):
        if role == "Follow":
            peer = simpledialog.askstring(
                "Reference speaker",
                "Enter the reference PC’s local IPv4 address.",
                initialvalue=self.cfg.reference_ip,
                parent=self.win,
            )
            if not peer:
                return
            if not local_peer(peer.strip(), self.engine.server.address):
                messagebox.showerror(
                    "Reference speaker", "Use another PC on this private subnet.", parent=self.win
                )
                return
            self.cfg.reference_ip = peer.strip()
        self.set("sync_role", role)

    def save_room(self):
        name = simpledialog.askstring("Save profile", "Room name", parent=self.win)
        if name and name.strip():
            name = name.strip()[:36]
            if name in self.cfg.rooms and not messagebox.askyesno(
                "Room profiles", "Replace this profile?", parent=self.win
            ):
                return
            self.cfg.rooms[name] = {k: getattr(self.cfg, k) for k in ROOM_KEYS}
            self.cfg.save()
            self.page("Rooms")

    def delete_room(self, name):
        if messagebox.askyesno("Room profiles", f"Delete {name}?", parent=self.win):
            del self.cfg.rooms[name]
            self.cfg.save()
            self.page("Rooms")

    def load_room(self, name):
        room = self.cfg.rooms[name]
        if room["output_device"] and not any(
            d.name == room["output_device"] for d in list_wasapi_output_devices()
        ):
            messagebox.showerror(
                "Room profiles", "Connect this room’s output before loading it.", parent=self.win
            )
            return
        changed = room["output_device"] != self.cfg.output_device
        for key in ROOM_KEYS:
            setattr(self.cfg, key, room[key])
        self.apply_audio(changed)

    def build_player(self):
        self.choice("Appearance", "theme", ["System", "Light", "Dark"], 66)
        self.choice("Speaker icon", "icon_style", ["Green", "Ocean", "Violet", "Graphite"], 111)
        self.toggle("Keep compact player on top", "always_on_top", 158)
        self.toggle("Notify when a track starts", "notifications", 202)
        self.toggle("Follow Windows default headphones", "follow_headphones", 246)
        self.label("Switches to recognized headphones and returns on disconnect.", 280, 13)
        self.separator(322)
        self.label("Favourite outputs", 335, 15, True, INK)
        fav = self.cfg.favourite_outputs
        devices = [d.name for d in list_wasapi_output_devices() if d.name not in fav]
        self.menu(
            "Add favourite",
            devices,
            lambda name: self.set("favourite_outputs", [*fav, name]),
            22,
            376,
            217,
        )
        self.menu(
            "Remove",
            fav,
            lambda name: self.set("favourite_outputs", [v for v in fav if v != name]),
            252,
            376,
            224,
        )
        self.action("Compact player", self.p.compact, 22, 443, 217, True)
        self.toggle("Desktop widget", "desktop_widget", 443, self.widget, x=254)

    def access(self, key=None, value=None, **kwargs):
        if key:
            kwargs[key] = value
        if self.engine.server.active_session and not messagebox.askokcancel(
            "Change access", "Changing access disconnects the current stream. Continue?", parent=self.win
        ):
            self.page("Access")
            return
        self.app._submit(self.engine.server.change_access(**kwargs), self.finished)

    def pin(self, key, value):
        code = "3939"
        if value:
            code = simpledialog.askstring(
                "AirPlay PIN",
                "Choose four digits for compatible senders.\nChanging PIN settings forgets all pairings.",
                show="•",
                parent=self.win,
            )
            if not code:
                self.page("Access")
                return
        self.access(require_pin=value, pin_code=code)

    def trust(self):
        ip = self.engine.server.address
        if ip == "127.0.0.1":
            ip = detect_local_ipv4_addresses()[0]

        def done(future):
            if not self.win.winfo_exists():
                return
            result = future.result()
            if not result:
                messagebox.showerror(
                    "Access", "Couldn’t identify the active Windows network.", parent=self.win
                )
            elif result not in self.cfg.trusted_networks:
                self.access(trusted_networks=[*self.cfg.trusted_networks, result])
            else:
                messagebox.showinfo("Access", "This network is already trusted.", parent=self.win)

        self.app._submit(asyncio.to_thread(network_id, ip), done)

    def forget(self, networks):
        what = "trusted networks" if networks else "pairings and trusted devices"
        if messagebox.askyesno("Access", "Forget all " + what + "?", parent=self.win):
            self.access(**({"trusted_networks": []} if networks else {"forget": True}))

    def build_access(self):
        self.toggle("Ask before playback", "ask_before_play", 61, self.access)
        self.toggle("Require a PIN for compatible senders", "require_pin", 101, self.pin)
        self.label("Only verified pairings can be remembered with a PIN.", 133, 13)
        self.action(
            f"Forget pairings  ·  {len(self.cfg.trusted_controllers)} trusted",
            lambda: self.forget(False),
            21,
            169,
            258,
        )
        self.action("Disconnect", self.app.disconnect, 292, 169, 185)
        self.separator(222)
        self.toggle("Receive only on trusted networks", "trusted_only", 235, self.access)
        self.action("Trust current network", self.trust, 21, 276, 230)
        self.action(
            f"Forget networks ({len(self.cfg.trusted_networks)})",
            lambda: self.forget(True),
            263,
            276,
            214,
        )
        self.toggle("Stop receiving when Windows locks", "lock_receiver", 325, self.access)
        self.toggle("Private listening", "private_listening", 370)
        self.label("Hides tracks from Quick Settings, the tray and notifications.", 406, 13)
        self.toggle("Allow requests to switch senders", "allow_handoff", 445)
        if self.engine.server.blocked:
            self.label(self.engine.server.blocked, 20, 12, True, ACCENT, x=295, w=188)

    def build_live(self):
        self.toggle("Show frequency spectrum", "visualizer", 59)
        self.canvas = self.p.place(
            tk.Canvas(self.body, bg=self.p.color(PAPER), bd=0, highlightthickness=0), 24, 105, 452, 114
        )
        self.rows = []
        for i, key in enumerate(
            (
                "Output mode",
                "Sample rate conversion",
                "Queue  /  buffer target",
                "Output latency  /  underruns",
                "Clock error  /  UDP gaps",
                "Reference round trip",
            )
        ):
            self.label(key, 229 + i * 32, 13, False, MUTED, w=225)
            self.rows.append(
                self.p.label(self.body, "", 251, 229 + i * 32, 223, 32, 13, bold=True, anchor="e")
            )
        self.action("Connection check", self.connection_check, 22, 442, 214)
        self.action("Export diagnostics…", self.export, 246, 442, 231)

    def export(self):
        target = filedialog.asksaveasfilename(
            parent=self.win,
            initialfile="airdows-audio.json",
            defaultextension=".json",
            filetypes=[("JSON", "*.json")],
        )
        if target:
            try:
                Path(target).write_text(
                    json.dumps(self.engine.diagnostics(), indent=2), encoding="utf-8"
                )
            except OSError:
                messagebox.showerror("Airdows", "Could not save the report.", parent=self.win)

    def build_about(self):
        self.label(f"Version {__version__}   ·   Free and open source   ·   MIT", 60, 14)
        self.separator(113)
        self.label("Software updates", 126, 16, True, INK)
        self.toggle("Check for updates at startup and daily", "auto_updates", 165)
        self.label("Open Updates for verified downloads and rollback.", 198, 13)
        self.action("Check for updates", self.app.check_updates, 21, 242, 220, True)
        self.action("GitHub Releases  ↗", lambda: webbrowser.open(RELEASES), 251, 242, 225)
        self.version_text = self.label(self.app.update_status, 288, 13, True, ACCENT)
        self.separator(339)
        self.label("Made by Nagarjun", 353, 16, True, INK)
        self.label("Feedback and contributions are welcome.", 383, 13)
        self.action("GitHub repository  ↗", lambda: webbrowser.open(REPOSITORY), 21, 430, 216)
        self.action("Buy Me a Coffee  ↗", lambda: webbrowser.open(SUPPORT), 251, 430, 225)

    def live(self):
        self.win.after(150, self.live)
        if not self.win.winfo_viewable():
            return
        if self.tab == "Signal":
            self.signal()
        elif self.tab == "Updates":
            self.update_text.configure(text=self.app.update_status or "Updates are optional.")
            self.show_downloads()
        elif self.tab == "Windows":
            self.timer_label.configure(text=self.timer_text())
        elif self.tab == "Sound":
            self.meter()
            if not self._mixer_tick:
                self.update_mixer()
            self._mixer_tick = (self._mixer_tick + 1) % 12
        elif self.tab == "About":
            self.version_text.configure(text=self.app.update_status)
        elif self.tab == "Rooms":
            link = self.engine.server.rooms
            role = self.cfg.sync_role
            text = "Each PC follows the sender’s clock independently."
            if role == "Reference":
                text = f"Reference IP   {self.engine.server.address}    ·    Shares timing on the LAN"
            elif role == "Follow":
                status = (
                    "Aligned"
                    if link.matched
                    else "Waiting for shared clock"
                    if link.rtt is not None
                    else "Waiting"
                )
                text = f"{self.cfg.reference_ip}   ·   {status}"
            self.peer.configure(text=text)
        elif self.tab == "Live":
            diag = self.engine.diagnostics()
            dash = "—"
            mode = ("Exclusive" if diag["exclusive"] else "Shared") if diag["output_hz"] else "Idle"
            rate = (
                f"{diag['input_hz']} → {diag['output_hz']} Hz"
                if diag["resampling"] and diag["output_hz"]
                else "Original rate"
                if diag["input_hz"]
                else dash
            )

            def ms(key):
                return f"{diag[key]} ms" if diag[key] is not None else dash

            values = (
                mode,
                rate,
                f"{ms('queued_ms')}  /  {ms('buffer_ms')}",
                f"{ms('dac_ms')}  /  {diag['underruns']}",
                f"{ms('error_ms')}  /  {diag['udp_gaps'] if diag['udp_gaps'] is not None else dash}",
                ms("peer_rtt_ms"),
            )
            for label, value in zip(self.rows, values, strict=True):
                label.configure(text=value)
            canvas = self.canvas
            canvas.delete("all")
            p = self.p
            if self.cfg.visualizer and self.engine.player.samples is not None:
                for i, level in enumerate(
                    spectrum(self.engine.player.samples, self.engine.player.sample_rate)
                ):
                    x = 15 + i * 17.7
                    canvas.create_rectangle(
                        p.px(x),
                        p.px(98 - 84 * level),
                        p.px(x + 12),
                        p.px(100),
                        fill=p.color(ACCENT),
                        outline="",
                    )
            else:
                canvas.create_text(
                    p.px(226),
                    p.px(57),
                    font=p.font(13),
                    fill=p.color(MUTED),
                    text="Waiting for audio" if self.cfg.visualizer else "Spectrum off",
                )
