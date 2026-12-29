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
from .artwork import ACCENT, AMBER, INK, MUTED, PAPER, RULE, WHITE, speaker_scene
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
        root.resizable(False, False)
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
        self.settings = tk.Frame(root, bg=self.color(PAPER))
        self.build_home(image)
        self.build_settings()
        self.page(False)
        self.refresh()
        w, h = self.px(420), self.px(PANEL_HEIGHT)
        x = max(0, (root.winfo_screenwidth() - w) // 2)
        y = max(0, (root.winfo_screenheight() - h) // 2 - self.px(28))
        root.geometry(f"{w}x{h}+{x}+{y}")

    def advanced(self, tab="Sound"):
        from .preferences import Preferences

        if not self.tools or not self.tools.win.winfo_exists():
            self.tools = Preferences(self)
        self.tools.page(tab)
        self.tools.win.deiconify()
        self.tools.win.lift()
        self.tools.win.focus_set()

    def compact(self):
        from .preferences import Floating

        self.hide()
        self.floating = Floating(self)

    def appearance(self, image):
        was_settings = self.in_settings
        self.dark = dark_mode(self.app.config.theme)
        self.hide()
        self.home.destroy()
        self.settings.destroy()
        self.images.clear()
        self.app_icon = ImageTk.PhotoImage(image)
        self.root.iconphoto(True, self.app_icon)
        self.root.configure(bg=self.color(PAPER))
        self.home = tk.Frame(self.root, bg=self.color(PAPER))
        self.settings = tk.Frame(self.root, bg=self.color(PAPER))
        self.idle = self.network_ip = self.quality_state = self.sync_state = None
        self.build_home(image)
        self.build_settings()
        self.page(was_settings)
        self.refresh()
        self.show()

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
        if cfg.boost_db:
            name = f"Boost +{cfg.boost_db} dB"
        for value in (self.eq_value, self.settings_eq_value):
            value.configure(text=name + "   ›")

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

        self.identity = self.card(home, 64, 304)
        self.scene = ImageTk.PhotoImage(speaker_scene(self.px(380), self.px(192), self.color(WHITE)))
        self.place(tk.Label(self.identity, image=self.scene, bg=self.color(PAPER), bd=0), 0, 0, 380, 192)
        self.speaker = self.label(self.identity, "", 16, 193, 348, 39, 27, bold=True, anchor="center")
        self.instructions = self.label(
            self.identity, "", 16, 238, 348, 46, 15, color=MUTED, anchor="center"
        )
        self.playing = self.card(home, 64, 304)
        self.mini = MiniPlayer(self, self.playing)

        group = self.card(home, 380, 134, lines=(44,))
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
        self.icon(self.quality, "mode", 4, 10, color=ACCENT)
        self.heading = self.label(self.quality, "", 35, 6, 166, 26, 14, bold=True)
        self.volume_text = self.label(self.quality, "", 201, 6, 115, 26, 13, color=MUTED, anchor="e")
        self.button(self.quality, "Audio details", self.audio_details, 321, 2, 34, 34, glyph="info")
        self.metrics = []
        for n, heading in enumerate(("Input", "Output")):
            y = 34 + n * 21
            key = self.label(self.quality, heading, 6, y, 55, 21, 13, color=MUTED)
            value = self.label(self.quality, "", 64, y, 288, 21, 13)
            self.metrics.append((key, value))
        self.eq_button, self.eq_value = self.eq_shortcut(home, 525)
        self.network = self.button(
            home, "", lambda: self.page(True), 20, 582, 230, 27, anchor="w", bg=PAPER, bold=True
        )
        self.network_note = self.label(
            home, "Checking connection…", 22, 609, 230, 20, 13, bg=PAPER, color=MUTED
        )
        self.button(
            home,
            "Hide to tray",
            self.hide,
            256,
            582,
            146,
            50,
            pill=ACCENT,
            color=WHITE,
            bold=True,
            bg=PAPER,
            size=15,
        )

    def build_settings(self):
        page = self.settings
        self.back = self.button(
            page, "Back", lambda: self.page(False), 18, 11, 42, 42, glyph="back", pill=WHITE, bg=PAPER
        )
        self.label(page, "Settings", 90, 14, 240, 36, 19, bold=True, bg=PAPER, anchor="center")
        self.button(page, "Quit", self.app.quit, 344, 15, 56, 34, color="#bc303c", bg=PAPER, bold=True)
        self.settings_eq_button, self.settings_eq_value = self.eq_shortcut(page, 64)
        audio = self.card(page, 120, 178, lines=(44, 88, 132))
        self.values = {}
        for i, (key, label, command) in enumerate(
            (
                ("name", "Speaker name", self.rename),
                ("output", "Output", self.select_output),
                ("mode", "Audio mode", self.select_mode),
                ("delay", "Sync offset", self.adjust_delay),
            )
        ):
            self.label(audio, label, 16, 6 + i * 44, 116, 32, bold=True)
            self.values[key] = self.button(audio, "", command, 134, 6 + i * 44, 230, 32, anchor="e")
        options = self.card(page, 310, 118, lines=(64,))
        self.label(options, "Sync iPhone volume", 16, 9, 287, 24, 15, bold=True)
        self.label(
            options, "Changes volume for all apps on this output.", 16, 32, 290, 21, 13, color=MUTED
        )
        self.volume_switch = self.switch(
            options,
            "Sync iPhone with Windows volume",
            self.volume_link,
            lambda: self.app.set_volume_link(self.volume_link.get()),
            15,
        )
        self.label(options, "Start with Windows in the tray", 16, 75, 288, 31, 15, bold=True)
        self.start_switch = self.switch(
            options,
            "Start with Windows in the tray",
            self.autostart,
            lambda: self.app.set_autostart(self.autostart.get()),
            74,
        )
        network = self.card(page, 440, 146, lines=(99,))
        self.icon(network, "wifi", 16, 13, color=ACCENT)
        self.network_title = self.label(network, "Network", 46, 7, 316, 30, 15, bold=True)
        self.note = self.label(network, "Checking network settings…", 16, 37, 348, 52, 14, color=MUTED)
        self.note.configure(wraplength=self.px(346))
        self.action = self.button(
            network, "Network settings", self.network_action, 14, 107, 216, 30, anchor="w"
        )
        self.action.configure(state="disabled")
        self.button(network, "Refresh", self.refresh_network, 260, 107, 104, 30, anchor="e")
        self.test_address = self.label(
            page, "", 22, 593, 378, 21, 13, bg=PAPER, color=MUTED, anchor="center"
        )
        self.button(page, "Audio details", self.audio_details, 51, 613, 139, 28, bg=PAPER)
        self.button(page, "About  ›", lambda: self.advanced("About"), 221, 613, 139, 28, bg=PAPER)

    def page(self, settings):
        self.in_settings = settings
        (self.home if settings else self.settings).place_forget()
        self.place(self.settings if settings else self.home, 0, 0, 420, PANEL_HEIGHT)
        if self.root.winfo_viewable():
            (self.back if settings else self.settings_button).focus_set()
        if settings:
            self.app.check_network()

    def hide(self):
        for child in (self.tools, self.floating):
            if child and child.win.winfo_exists():
                child.win.destroy()
        self.tools = self.floating = None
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
            self.place(self.identity if idle else self.playing, 20, 64, 380, 304)
            self.place(self.options if idle else self.quality, 12, 45, 356, 84)
        self.refresh_eq()
        self.mini.refresh(st)
        self.mode.configure(text=f"{cfg.quality_mode}   ▾")
        device = self.app.engine.player.device_name or cfg.output_device or "Windows default"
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
        self.heading.configure(
            text=title, fg=self.color(ACCENT if title.startswith("Lossless") else INK)
        )
        for (key, value), content in zip(self.metrics, (source, output), strict=True):
            key.configure(fg=self.color(MUTED if content else WHITE))
            value.configure(text=_fit(value, content, self.px(285)))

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
        self.network_title.configure(text=name + "  ·  " + pin)
        self.note.configure(text=msg, fg=self.color(AMBER if public else MUTED))
        self.action.configure(
            text="Allow on private Wi-Fi" if public is False and not offline else "Network settings",
            state="normal",
        )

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
        anchor = self.values[key] if self.in_settings else default
        if previous := getattr(self, "menu", None):
            previous.destroy()
        self.menu = menu
        menu.tk_popup(anchor.winfo_rootx(), anchor.winfo_rooty() + anchor.winfo_height())

    def error(self, message):
        messagebox.showerror("Airdows", message, parent=self.root)
