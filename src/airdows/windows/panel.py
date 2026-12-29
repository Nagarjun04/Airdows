"""Compact receiver status and connection help. All Tk work stays on the UI thread."""

from __future__ import annotations

import os
import threading
import tkinter as tk
from tkinter import messagebox, simpledialog

from PIL import Image, ImageTk

from ..app import PlaybackState
from ..audio import list_wasapi_output_devices
from ..audio.effects import preset_name
from ..audio.quality import AudioQuality
from ..config import QualityMode
from ..protocol import AudioCodec
from .artwork import ACCENT, AMBER, INK, MINT, MUTED, PAPER, RULE, WHITE, speaker_scene
from .autostart import is_autostart_enabled
from .controls import PANEL_HEIGHT, Controls, dark_mode
from .miniplayer import MiniPlayer, _fit
from .spatial import spatial_status


def quality_lines(q: AudioQuality | None, paused: bool = False) -> tuple[str, str, str]:
    if paused:
        return "Paused", "Resume playback to see the audio format.", ""
    if q is None:
        return "Audio quality", "Waiting for audio…", ""
    codec = q.codec.name.replace("_", "-").replace("OPUS", "Opus")
    mode = "Mono" if q.channels == 1 else "Stereo"
    heading = "Lossless" if q.codec in (AudioCodec.PCM, AudioCodec.ALAC) else "Lossy"
    depth = f" · {q.bit_depth}-bit" if q.bit_depth else ""
    kbps = f"{q.input_kbps:,} kbps" if q.input_kbps is not None else "Measuring…"
    return (
        f"{heading}  ·  {mode}",
        f"{codec}{depth} · {q.sample_rate / 1000:g} kHz · {kbps}",
        f"{q.output_label} · {q.output_rate / 1000:g} kHz · {q.output_kbps:,} kbps",
    )


class ReceiverPanel(Controls):
    def __init__(self, app, image) -> None:
        self.app = app
        root = self.root = tk.Tk()
        root.withdraw()
        super().__init__(root)
        self.dark = dark_mode(app.config.theme)
        self.tools = None
        self.floating = None
        root.title("Airdows")
        root.configure(bg=self.color(PAPER))
        self.image = image
        self.widget = None
        self._resize_id = None
        root.minsize(self.px(346), self.px(577))
        root.protocol("WM_DELETE_WINDOW", self.hide)
        root.bind("<Escape>", self.escape)
        root.bind("<Control-e>", lambda _: self.advanced())
        root.bind("<Control-comma>", lambda _: self.page(True))
        root.bind("<FocusIn>", lambda event: self.app.check_network() if event.widget == root else None)
        self.app_icon = ImageTk.PhotoImage(image)
        root.iconphoto(True, self.app_icon)
        self.width = self.px(340)
        self.autostart = tk.BooleanVar(root)
        self.volume_link = tk.BooleanVar(root, value=app.config.link_windows_volume)
        self.details = self.quality_state = self.public = None
        self.home = tk.Frame(root, bg=self.color(PAPER))
        self.build_home(image)
        self.build_settings()
        self.page(False)
        self.refresh()
        w, h = self.px(420), self.px(PANEL_HEIGHT)
        x = max(0, (root.winfo_screenwidth() - w) // 2)
        y = max(0, (root.winfo_screenheight() - h) // 2 - self.px(28))
        root.geometry(f"{w}x{h}+{x}+{y}")
        root.bind("<Configure>", self.resize)
        from .desktop import backdrop, disable_maximize

        backdrop(root, self.dark, self.app.config.backdrop)
        disable_maximize(root)
        root.bind("<Map>", lambda event: disable_maximize(root) if event.widget == root else None)

    def advanced(self, tab="Sound"):
        self.in_settings = True
        self.tools.page(tab)
        self.tools.win.deiconify()
        self.tools.win.lift()
        self.tools.win.focus_set()

    def show_widget(self):
        from .preferences import Floating

        if self.widget:
            self.widget.win.destroy()
            self.widget = None
        if self.app.config.desktop_widget:
            self.widget = Floating(self, widget=True)

    def compact(self, flyout=False):
        from .preferences import Floating

        if not flyout:
            self.hide()
        elif self.floating:
            self.floating.win.destroy()
        self.floating = Floating(self, flyout=flyout)

    def resize(self, event):
        if event.widget is not self.root or not self.root.winfo_viewable():
            return
        if getattr(self, "_resize_id", None):
            self.root.after_cancel(self._resize_id)
        self._resize_id = self.root.after(200, self.redraw)

    def redraw(self):
        self._resize_id = None
        if not self.root.winfo_viewable() or self.in_settings:
            return
        scale = min(
            self.root.winfo_width() / 420,
            self.root.winfo_height() / PANEL_HEIGHT,
            self.root.winfo_screenwidth() / 690,
            (self.root.winfo_screenheight() - 90) / 504,
        )
        if scale > 0.5 and abs(scale - self.scale) > 0.006:
            self.scale = scale
            self.appearance(self.image)

    def appearance(self, image):
        from .desktop import backdrop

        was_settings = self.tools.tab if self.in_settings else ""
        self.dark = dark_mode(self.app.config.theme)
        self.image = image
        self.tools.win.destroy()
        self.home.destroy()
        self.images.clear()
        self.app_icon = ImageTk.PhotoImage(image)
        self.root.iconphoto(True, self.app_icon)
        self.root.configure(bg=self.color(PAPER))
        self.home = tk.Frame(self.root, bg=self.color(PAPER))
        self.width = self.px(340)
        self.idle = self.network_ip = self.quality_state = self.sync_state = None
        self.build_home(image)
        self.build_settings()
        self.page(False)
        self.refresh()
        self.network_status(self.public)
        backdrop(self.root, self.dark, self.app.config.backdrop)
        if was_settings:
            self.advanced(was_settings)
        if self.widget:
            self.show_widget()
        if self.floating:
            from .preferences import Floating

            old = self.floating
            position = old.win.geometry().split("+", 1)
            old.win.destroy()
            self.floating = Floating(self, flyout=old.flyout)
            if len(position) == 2:
                self.floating.win.geometry("+" + position[1])

    def eq_shortcut(self, parent, y):
        card = self.card(parent, y, 46)
        self.icon(card, "mode", 16, 13, color=ACCENT)
        btn = self.button(
            card, "EQ & more settings", self.advanced, 45, 4, 191, 38, bold=True, anchor="w", size=15
        )
        value = self.button(card, "", self.advanced, 236, 4, 129, 38, anchor="e", color=MUTED)
        card.bind("<Button-1>", lambda _: self.advanced())
        for child in card.winfo_children():
            if isinstance(child, tk.Label):
                child.configure(cursor="hand2")
                child.bind("<Button-1>", lambda _: self.advanced())
        return btn, value

    def refresh_eq(self):
        cfg = self.app.config
        name = "Bypassed" if cfg.eq_bypass else preset_name(cfg.eq_db)
        if cfg.original:
            name = "Original"
        elif cfg.boost_db:
            name = f"Boost +{cfg.boost_db} dB"
        elif cfg.parametric and not cfg.eq_bypass:
            name = "Parametric"
        elif cfg.normalize or cfg.crossfeed or cfg.dynamic_bass:
            name = "Studio"
        self.eq_value.configure(text=name + "   ›")

    def build_home(self, image):
        home = self.home
        self.logo = ImageTk.PhotoImage(image.resize((self.px(30),) * 2, Image.Resampling.LANCZOS))
        self.place(tk.Label(home, image=self.logo, bg=self.color(PAPER), bd=0), 24, 17, 30, 30)
        self.label(home, "Airdows", 64, 14, 122, 36, 19, bold=True, bg=PAPER)
        self.badge = self.label(
            home, "", 162, 16, 134, 32, 14, bold=True, color=ACCENT, bg=PAPER, anchor="e"
        )
        self.button(
            home,
            "Compact player",
            self.compact,
            305,
            11,
            42,
            42,
            bg=PAPER,
            pill=WHITE,
            glyph="compact",
            color=INK,
        )
        self.settings_button = self.button(
            home,
            "Settings",
            lambda: self.page(True),
            358,
            11,
            42,
            42,
            bg=PAPER,
            pill=WHITE,
            glyph="settings",
            color=INK,
        )

        self.identity = self.card(home, 64, 358)
        self.scene = ImageTk.PhotoImage(speaker_scene(self.px(380), self.px(192), self.color(WHITE)))
        self.place(tk.Label(self.identity, image=self.scene, bg=self.color(PAPER), bd=0), 0, 0, 380, 192)
        self.speaker = self.label(self.identity, "", 16, 211, 348, 41, 28, bold=True, anchor="center")
        self.instructions = self.label(
            self.identity, "", 16, 268, 348, 57, 15, color=MUTED, anchor="center"
        )
        self.playing = self.card(home, 64, 358)
        self.mini = MiniPlayer(self, self.playing)

        group = self.card(home, 434, 134, lines=(44,))
        self.icon(group, "output", 16, 12, color=ACCENT)
        self.label(group, "Output", 47, 5, 68, 34, 14, bold=True)
        self.output = self.button(
            group, "", self.select_output, 116, 6, 248, 32, anchor="e", color=MUTED
        )
        self.options = self.place(tk.Frame(group, bg=self.color(WHITE)), 12, 45, 356, 84)
        self.icon(self.options, "mode", 4, 12, color=ACCENT)
        self.label(self.options, "Audio mode", 35, 4, 114, 34, 14, bold=True)
        self.mode = self.button(
            self.options, "", self.select_mode, 149, 6, 203, 32, anchor="e", color=MUTED
        )
        self.place(tk.Frame(self.options, bg=self.color(RULE)), 4, 43, 348, 1)
        self.icon(self.options, "timing", 4, 56, color=ACCENT)
        self.timing = self.label(self.options, "", 35, 49, 192, 33, 14, bold=True)
        self.delay = self.button(
            self.options, "", self.adjust_delay, 224, 50, 128, 31, anchor="e", color=MUTED
        )
        self.quality = self.place(tk.Frame(group, bg=self.color(WHITE)), 12, 45, 356, 84)
        from .level import Level

        self.heading = self.button(
            self.quality,
            "Stream details",
            lambda: self.advanced("Signal"),
            3,
            3,
            242,
            32,
            anchor="w",
            size=13,
            bold=True,
            pill=MINT,
        )
        self.volume_text = self.label(
            self.quality, "App only", 246, 6, 104, 26, 12, color=MUTED, anchor="e"
        )
        self.level = Level(self, self.quality, 0, 42, 350)
        self.eq_button, self.eq_value = self.eq_shortcut(home, 578)
        self.network = self.button(
            home, "", lambda: self.page(True), 20, 634, 230, 27, anchor="w", bg=PAPER, bold=True
        )
        self.network_note = self.label(
            home, "Checking connection…", 22, 661, 230, 20, 13, bg=PAPER, color=MUTED
        )
        self.button(
            home,
            "Hide to tray",
            self.hide,
            256,
            634,
            146,
            50,
            pill=ACCENT,
            color=WHITE,
            bold=True,
            bg=PAPER,
            size=15,
        )

    def build_settings(self):
        from .preferences import Preferences

        self.tools = Preferences(self)
        self.settings = page = tk.Frame(self.tools.win, bg=self.color(WHITE))
        self.back = self.button(
            page, "Done", lambda: self.page(False), 373, 18, 101, 36, pill=PAPER, bold=True
        )
        self.label(page, "General", 24, 20, 189, 32, 23, bold=True)
        self.values = {}
        for i, (key, label, command) in enumerate(
            (
                ("name", "Speaker name", self.rename),
                ("output", "Output", self.select_output),
                ("mode", "Audio mode", self.select_mode),
                ("delay", "Sync offset", self.adjust_delay),
            )
        ):
            y = 62 + i * 42
            self.label(page, label, 24, y, 143, 32, 14, bold=True)
            self.values[key] = self.button(page, "", command, 176, y, 296, 32, anchor="e", color=ACCENT)
        self.label(page, "Sync iPhone volume", 24, 233, 330, 25, 14, bold=True)
        self.label(
            page,
            "Changes the Windows level for all apps in shared mode.",
            24,
            255,
            389,
            20,
            12,
            color=MUTED,
        )
        self.volume_switch = self.switch(
            page,
            "Sync iPhone with Windows volume",
            self.volume_link,
            lambda: self.app.set_volume_link(self.volume_link.get()),
            237,
        )
        self.place(self.volume_switch, 421, 236, 52, 34)
        self.label(page, "Start with Windows in the tray", 24, 283, 366, 34, 14, bold=True)
        self.start_switch = self.switch(
            page,
            "Start in tray",
            self.autostart,
            lambda: self.app.set_autostart(self.autostart.get()),
            283,
        )
        self.place(self.start_switch, 421, 283, 52, 34)
        self.network_title = self.label(page, "Network", 24, 329, 340, 28, 15, bold=True)
        self.note = self.label(page, "Checking network settings…", 24, 356, 452, 45, 13, color=MUTED)
        self.note.configure(wraplength=self.px(440))
        self.action = self.button(
            page, "Network settings", self.network_action, 22, 402, 206, 34, anchor="w"
        )
        self.action.configure(state="disabled")
        self.button(page, "Refresh", self.refresh_network, 255, 402, 106, 34)
        self.button(page, "Quit", self.app.quit, 382, 402, 90, 34, color="#bc303c")
        self.test_address = self.label(page, "", 24, 449, 443, 32, 13, color=MUTED)
        self.signal = tk.Frame(self.tools.win, bg=self.color(WHITE))
        self.label(self.signal, "Signal path", 24, 20, 220, 34, 23, bold=True)
        self.metrics = []
        for n, heading in enumerate(("AirPlay input", "Windows output")):
            y = 78 + n * 104
            key = self.label(self.signal, heading, 24, y, 450, 25, 13, color=MUTED)
            value = self.label(self.signal, "", 24, y + 27, 450, 35, 16, bold=True)
            self.metrics.append((key, value))
        self.processing = self.label(self.signal, "", 24, 278, 452, 88, 14, color=INK)
        self.processing.configure(wraplength=self.px(444))
        self.button(
            self.signal, "Sound settings", self.advanced, 21, 401, 211, 40, pill=PAPER, bold=True
        )
        self.button(
            self.signal, "Audio details", self.audio_details, 251, 401, 222, 40, pill=PAPER, bold=True
        )

    def page(self, settings):
        self.in_settings = settings
        if settings:
            self.advanced("General")
            self.app.check_network()
        elif self.tools:
            self.tools.win.withdraw()
        self.center()

    def center(self):
        self.home.place(
            relx=0.5, rely=0.5, anchor="center", width=self.px(420), height=self.px(PANEL_HEIGHT)
        )

    def hide(self):
        if self.floating and self.floating.win.winfo_exists():
            self.floating.win.destroy()
        self.floating = None
        if self.details and self.details.winfo_exists():
            self.details.destroy()
        self.root.withdraw()
        self.page(False)

    def escape(self, _event):
        if self.in_settings:
            self.page(False)
        else:
            self.hide()

    def refresh_network(self):
        self.app.refresh_discovery()
        self.app.check_network()

    def show(self):
        if self.floating and self.floating.win.winfo_exists():
            self.floating.win.destroy()
        self.floating = None
        self.root.deiconify()
        window = self.root.grab_current() or self.root
        window.lift()
        window.focus_force()
        self.autostart.set(is_autostart_enabled())
        self.app.check_network()

    def refresh(self):
        cfg = self.app.config
        self.autostart.set(is_autostart_enabled())
        self.volume_link.set(cfg.link_windows_volume)
        st = self.app.engine.status
        self.speaker.configure(text=_fit(self.speaker, cfg.speaker_name, self.px(343)))
        status = self.app.status_text()
        label = "Access paused" if status == "Untrusted network" else status
        text = f"●  {label}"
        if self.badge["text"] != text:
            badge = self.badge
            badge.configure(text=text)
            target = self.color(ACCENT if status in ("Playing", "Ready") else MUTED)

            def fade(step):
                if not badge.winfo_exists() or badge["text"] != text:
                    return
                start = self.color(PAPER)
                rgb = [
                    round(
                        int(start[i : i + 2], 16) * (1 - step / 6)
                        + int(target[i : i + 2], 16) * step / 6
                    )
                    for i in (1, 3, 5)
                ]
                badge.configure(fg="#" + "".join(f"{value:02x}" for value in rgb))
                if step < 6:
                    badge.after(26, fade, step + 1)

            fade(2 if badge.winfo_viewable() else 6)
        ip = self.app.engine.server.address
        online = ip != "127.0.0.1"
        self.test_address.configure(text=f"Test in Safari   http://{ip}:{cfg.port}/" if online else "")
        if getattr(self, "network_ip", None) != ip:
            self.network_ip = ip
            self.network_status(None)
        blocked = self.app.engine.server.blocked
        self.instructions.configure(
            text=(
                f"{blocked}  ·  Receiving paused\nReview EQ & more settings › Access."
                if blocked
                else "Open Control Center on your iPhone, then\ntap AirPlay and select this speaker."
                if online
                else "Connect this PC and your iPhone\nto the same Wi-Fi network."
            )
        )
        idle = st.state == PlaybackState.IDLE
        if getattr(self, "idle", None) != idle:
            self.idle = idle
            # Unmap inactive controls so Tab only visits visible buttons.
            (self.playing if idle else self.identity).place_forget()
            (self.quality if idle else self.options).place_forget()
            self.place(self.identity if idle else self.playing, 20, 64, 380, 358)
            self.place(self.options if idle else self.quality, 12, 45, 356, 84)
        self.refresh_eq()
        self.mini.refresh(st)
        self.level.refresh()
        self.network_status(self.public)
        self.mode.configure(text=f"{cfg.quality_mode}   ▾")
        device = (
            self.app.engine.player.endpoint_name
            or self.app.engine.player.device_name
            or cfg.output_device
            or "Windows default"
        )
        self.output.configure(text=_fit(self.output, device, self.px(216)) + "   ▾")
        for key, value, mark in (
            ("name", cfg.speaker_name, "›"),
            ("output", device, "▾"),
            ("mode", cfg.quality_mode, "▾"),
        ):
            btn = self.values[key]
            btn.configure(text=_fit(btn, value, self.px(198)) + "   " + mark)
        self.refresh_sync()
        self.refresh_quality()

    def refresh_quality(self):
        state = self.app.engine.status.state
        quality = self.app.engine.player.playing_quality
        if self.quality_state == (state, quality):
            return
        self.quality_state = (state, quality)
        if self.details and self.details.winfo_exists():
            self.refresh_rate()
        if state == PlaybackState.IDLE:
            self.volume_text.configure(text="")
            return
        title, source, output = quality_lines(quality, state == PlaybackState.PAUSED)
        label = title
        if quality:
            label = title.split("  ")[0] + "  ·  " + source.split(" · ")[0]
            if quality.input_kbps:
                label += f"  ·  {quality.input_kbps:,} kbps"
        self.heading.configure(text=_fit(self.heading, label, self.px(207)) + "  ›", anchor="center")
        for (key, value), content in zip(self.metrics, (source, output), strict=True):
            value.configure(text=_fit(value, content or "Waiting for audio", self.px(440)))

    def text(self, parent, value, size, bold=False, color=INK):
        return tk.Label(
            parent,
            text=value,
            fg=self.color(color),
            bg=self.color(PAPER),
            font=self.font(size + 4, bold),
            wraplength=self.width,
            justify="left",
            anchor="w",
            padx=0,
            pady=0,
        )

    def refresh_rate(self):
        quality = self.app.engine.player.playing_quality
        if quality is None or self.app.engine.status.state != PlaybackState.STREAMING:
            description = "Play audio to see the current sample rate."
        elif quality.sample_rate == quality.output_rate:
            description = f"Original sample rate  ·  {quality.sample_rate / 1000:g} kHz"
        else:
            description = (
                f"Resampled for Windows  ·  {quality.sample_rate / 1000:g} → "
                f"{quality.output_rate / 1000:g} kHz"
            )
        self.rate_label.configure(text=description)

    def audio_details(self):
        if self.details and self.details.winfo_exists():
            self.details.lift()
            return
        window = self.details = tk.Toplevel(self.root, bg=self.color(PAPER))
        window.title("Airdows · Audio details")
        window.iconphoto(False, self.app_icon)
        window.transient(self.root)
        window.resizable(False, False)
        window.bind("<Escape>", lambda _: window.destroy())
        body = tk.Frame(window, bg=self.color(PAPER))
        body.pack(padx=int(22 * self.scale), pady=int(20 * self.scale))
        self.text(body, "AirPlay quality", 12, True).pack(anchor="w")
        self.rate_label = self.text(body, "", 10, True, ACCENT)
        self.rate_label.pack(anchor="w", pady=(6, 0))
        self.refresh_rate()
        self.text(
            body,
            "Lossless means the AirPlay stream uses ALAC or PCM. AAC and Opus are lossy. "
            "The original recording may already have been compressed.",
            10,
            color=MUTED,
        ).pack(anchor="w", pady=6)
        self.text(
            body,
            "Input measures audio data per second of music. Output is the stereo PCM rate sent to "
            "Windows. A higher output number adds no detail to the recording.",
            10,
            color=MUTED,
        ).pack(anchor="w")
        self.text(body, "Windows spatial sound", 12, True).pack(anchor="w", pady=(18, 6))
        status = self.text(body, "", 10, True, ACCENT)
        status.pack(anchor="w")
        self.text(
            body,
            "Airdows sends stereo without Dolby Atmos objects. For optional Windows processing, "
            "select your output in Sound settings and look for Spatial sound. "
            "Dolby Atmos may require Dolby Access.",
            10,
            color=MUTED,
        ).pack(anchor="w", pady=10)
        actions = tk.Frame(body, bg=self.color(PAPER))
        actions.pack(fill="x")
        actions.configure(width=self.width, height=self.px(46))

        def update(result):
            if window.winfo_exists():
                status.configure(text=result)
                refresh.configure(state="normal")

        def check():
            status.configure(text="Checking this output…")
            refresh.configure(state="disabled")
            name = self.app.config.output_device
            threading.Thread(
                target=lambda: self.app._post(update, spatial_status(name)), daemon=True
            ).start()

        def sound_settings():
            try:
                os.startfile("ms-settings:sound")
            except OSError:
                self.error("Open Settings → System → Sound to check this output.")

        refresh = self.button(actions, "Check again", check, 0, 0, 112, 46, bg=PAPER)
        self.button(
            actions,
            "Open Sound settings",
            sound_settings,
            141,
            0,
            199,
            46,
            bg=PAPER,
            pill=ACCENT,
            color=WHITE,
            bold=True,
        )
        check()

    def select_mode(self):
        if self.app.engine.status.state != PlaybackState.IDLE:
            messagebox.showinfo(
                "Audio mode",
                "Switch to iPhone Speaker first, then choose a mode and reconnect.",
                parent=self.root,
            )
            return
        cfg = self.app.config
        menu = tk.Menu(self.root, tearoff=0)
        self.mode_choice = tk.StringVar(value=cfg.quality_mode.value)
        for mode, note in (
            (QualityMode.AUTOMATIC, "Best compatibility"),
            (QualityMode.PREFER, "Request ALAC"),
            (QualityMode.CLASSIC, "One speaker · 16-bit / 44.1 kHz"),
        ):
            disabled = mode == QualityMode.CLASSIC and (cfg.require_pin or not cfg.enable_raop)
            menu.add_radiobutton(
                label=f"{mode}   ·   {note}",
                value=mode.value,
                variable=self.mode_choice,
                state="disabled" if disabled else "normal",
                command=lambda m=mode: self.app.select_mode(m),
            )
        self.popup(menu, "mode", self.mode)

    def refresh_sync(self):
        server = self.app.engine.server
        active = self.app.engine.player.sync_active
        offset = self.app.config.latency_offset_ms
        state = (active, offset, server.on_hotspot, server.ptp_available, self.app.config.quality_mode)
        if state == getattr(self, "sync_state", None):
            return
        self.sync_state = state
        mode = "PTP" if server.ptp_available else "NTP"
        if self.app.config.quality_mode == QualityMode.CLASSIC:
            label = "Classic · NTP"
        elif server.on_hotspot:
            label = "Hotspot · NTP"
        elif active:
            label = "Sender clock active"
        else:
            label = f"Timing · {mode}"
        self.timing.configure(text=label)
        self.delay.configure(text=f"Offset  {offset} ms   ›")
        self.values["delay"].configure(text=f"{label}   ·   {offset} ms   ›")

    def adjust_delay(self):
        self.show()
        value = simpledialog.askinteger(
            "Sync offset",
            "Delay this speaker by 0 to 1500 milliseconds.\n"
            "If you hear an echo, add 5 ms at a time on the PC\n"
            "you hear first. Set 0 to reset.",
            parent=self.root,
            initialvalue=self.app.config.latency_offset_ms,
            minvalue=0,
            maxvalue=1500,
        )
        if value is not None:
            self.app.engine.set_latency_offset(value)
            self.app._refresh()

    def network_status(self, public):
        self.public = public
        offline = self.app.engine.server.address == "127.0.0.1"
        if self.app.engine.server.blocked:
            name, msg = (
                self.app.engine.server.blocked,
                "Receiving is off. Review EQ & more settings › Access to resume.",
            )
        elif offline:
            name, msg = (
                "Offline",
                "Connect this PC and your iPhone to the same Wi-Fi network to make this speaker available.",
            )
        elif public:
            name, msg = (
                "Public network",
                "Use Airdows only on Wi-Fi you trust. Hiding the window keeps the receiver running.",
            )
        elif public is False:
            name, msg = (
                "Private network",
                "If your iPhone cannot connect, check Windows Firewall access for this private network.",
            )
        else:
            name, msg = "Network", "Windows network type unknown. Use Airdows only on Wi-Fi you trust."
        pin = "PIN required" if self.app.config.require_pin else "No PIN"
        self.network.configure(text=f"{name}  ·  {pin}   ›", fg=self.color(AMBER if public else INK))
        tip = (
            "Check your connection"
            if offline
            else "Use trusted Wi-Fi only"
            if public is not False
            else "Connection settings"
        )
        self.network_note.configure(text=tip)
        if self.app.engine.status.state != PlaybackState.IDLE:
            sender = self.app.engine.status.client_name or "AirPlay"
            self.network.configure(
                text=_fit(self.network, sender, self.px(193)) + "   ›",
                fg=self.color(INK),
                command=lambda: self.advanced("Live"),
            )
            self.network_note.configure(text=self.health())
        else:
            self.network.configure(command=lambda: self.page(True))
        self.network_title.configure(text=name + "  ·  " + pin)
        self.note.configure(text=msg, fg=self.color(AMBER if public else MUTED))
        self.action.configure(
            text="Allow on private Wi-Fi" if public is False and not offline else "Network settings",
            state="normal",
        )

    def health(self):
        server = self.app.engine.server
        owner = server.active_session
        gaps = getattr(owner, "udp_gaps", None)
        drops = self.app.engine.player.underruns
        name = "Hotspot" if server.on_hotspot else "AirPlay"
        if drops or gaps:
            return f"{drops} underruns  ·  {gaps or 0} gaps"
        return f"{name}  ·  No gaps detected" if gaps is not None else f"{name}  ·  Buffered"

    def network_action(self):
        if self.public is not False or self.app.engine.server.address == "127.0.0.1":
            os.startfile("ms-settings:network-status")
            self.root.after(6000, self.app.check_network)
        else:
            self.app.allow_firewall()

    def rename(self):
        name = simpledialog.askstring(
            "Rename speaker",
            "Name shown on your iPhone",
            initialvalue=self.app.config.speaker_name,
            parent=self.root,
        )
        if name and name.strip():
            self.app.rename(name)

    def select_output(self):
        menu = tk.Menu(self.root, tearoff=0)
        menu.add_command(label="Windows default", command=lambda: self.app.switch_device(None))
        fav = self.app.config.favourite_outputs
        for dev in sorted(list_wasapi_output_devices(), key=lambda d: d.name not in fav):
            menu.add_command(
                label=("★  " if dev.name in fav else "") + dev.name,
                command=lambda n=dev.name: self.app.switch_device(n),
            )
        self.popup(menu, "output", self.output)

    def popup(self, menu, key, default):
        anchor = self.values[key] if self.in_settings and self.tools.tab == "General" else default
        if previous := getattr(self, "menu", None):
            previous.destroy()
        self.menu = menu
        menu.tk_popup(anchor.winfo_rootx(), anchor.winfo_rooty() + anchor.winfo_height())

    def error(self, message):
        messagebox.showerror("Airdows", message, parent=self.root)
