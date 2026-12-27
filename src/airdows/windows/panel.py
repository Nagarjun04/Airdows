"""Compact receiver status and connection help. All Tk work stays on the UI thread."""

from __future__ import annotations

import os
import threading
import tkinter as tk
from tkinter import messagebox, simpledialog

from PIL import ImageTk

from ..app import PlaybackState
from ..audio import list_wasapi_output_devices
from ..audio.quality import AudioQuality
from ..config import QualityMode
from ..protocol import AudioCodec
from .autostart import is_autostart_enabled
from .miniplayer import ACCENT, INK, MINT, MUTED, PAPER, MiniPlayer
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
        f"32-bit float PCM · {q.output_rate / 1000:g} kHz · {q.output_kbps:,} kbps",
    )


class ReceiverPanel:
    def __init__(self, app, image) -> None:
        self.app = app
        root = self.root = tk.Tk()
        root.withdraw()
        root.title("Airdows")
        root.configure(bg=PAPER)
        root.resizable(False, False)
        root.protocol("WM_DELETE_WINDOW", root.withdraw)
        root.bind("<Escape>", lambda _: root.withdraw())
        root.bind("<FocusIn>", lambda event: self.app.check_network() if event.widget == root else None)
        self.icon = ImageTk.PhotoImage(image)
        root.iconphoto(True, self.icon)
        self.scale = root.winfo_fpixels("1i") / 96
        self.width = int(360 * self.scale)
        header = self.row(16)
        self.logo = ImageTk.PhotoImage(image.resize((int(32 * self.scale),) * 2))
        tk.Label(header, image=self.logo, bg=PAPER).pack(side="left", padx=(0, 9))
        self.text(header, "Airdows", 14, True).pack(side="left")
        self.badge = self.text(header, "Starting…", 10, True, ACCENT)
        self.badge.pack(side="right")

        self.hero = self.row(14)
        self.identity = tk.Frame(self.hero, bg=PAPER)
        title = tk.Frame(self.identity, bg=PAPER)
        title.pack(fill="x")
        self.text(title, "AirPlay speaker", 10, color=MUTED).pack(side="left")
        self.button(title, "Rename", self.rename, link=True).pack(side="right")
        self.speaker = self.text(self.identity, "", 19, True)
        self.speaker.pack(anchor="w")
        self.track = self.text(self.identity, "", 10, color=MUTED)
        self.track.pack(anchor="w", pady=(3, 0))
        self.playing = tk.Frame(self.hero, bg=PAPER)
        self.mini = MiniPlayer(self, self.playing)

        self.output = self.button(self.row(10), "", self.select_output)
        self.output.configure(anchor="w", wraplength=self.width - 32)
        self.output.pack(fill="x")
        mode_row = self.row(5)
        self.text(mode_row, "Audio mode", 10, color=MUTED).pack(side="left")
        self.mode = self.button(mode_row, "", self.select_mode, link=True)
        self.mode.pack(side="right")
        sync_row = self.row(6)
        self.timing = self.text(sync_row, "", 10, color=MUTED)
        self.timing.pack(side="left")
        self.delay = self.button(sync_row, "", self.adjust_delay, link=True)
        self.delay.pack(side="right")
        self.autostart = tk.BooleanVar(root)
        self.volume_link = tk.BooleanVar(root, value=self.app.config.link_windows_volume)
        choices = {
            "font": ("Segoe UI", 10),
            "bg": PAPER,
            "fg": INK,
            "selectcolor": PAPER,
            "activebackground": PAPER,
            "activeforeground": ACCENT,
            "cursor": "hand2",
            "padx": 4,
            "highlightthickness": 0,
            "anchor": "w",
        }
        volume_row = self.row(4)
        tk.Checkbutton(
            volume_row,
            **choices,
            text="Sync iPhone with Windows volume",
            variable=self.volume_link,
            command=lambda: self.app.set_volume_link(self.volume_link.get()),
        ).pack(side="left")
        self.volume_text = self.text(volume_row, "", 10, True, ACCENT)
        self.volume_text.pack(side="right")
        tk.Checkbutton(
            self.row(1),
            **choices,
            text="Start with Windows in the tray",
            variable=self.autostart,
            command=lambda: self.app.set_autostart(self.autostart.get()),
        ).pack(anchor="w")
        section = self.row(11)
        self.heading = self.text(section, "", 11, True)
        self.heading.pack(side="left")
        self.details = None
        self.button(section, "Audio details", self.audio_details, link=True).pack(side="right")
        self.help_lines = []
        for n, step in enumerate(
            (
                "Join the same Wi-Fi network as this PC.",
                "Play audio, then open Control Center.",
                "Tap AirPlay in Now Playing and pick this speaker.",
            ),
            1,
        ):
            line = self.row(5)
            number = self.text(line, str(n), 10, True, ACCENT)
            number.pack(side="left", anchor="n", padx=(0, 10))
            value = self.text(line, step, 10, color=MUTED, width=self.width - 24)
            value.pack(side="left")
            self.help_lines.append((number, value, step))
        self.quality_state = None

        self.test_address = self.text(self.row(16), "", 10, color=ACCENT)
        self.test_address.pack(anchor="w")
        self.note = self.text(self.row(6), "", 10, color=MUTED)
        self.note.configure(text="Checking network settings…", height=2)
        self.note.pack(anchor="w")
        actions = self.row(12)
        self.action = self.button(actions, "Network settings", self.network_action)
        self.action.configure(state="disabled")
        self.action.pack(side="left")
        self.button(actions, "Hide to tray", root.withdraw, primary=True).pack(side="right")
        foot = self.row(9)
        self.button(foot, "Quit", app.quit, link=True).pack(side="right")
        self.text(foot, "Right-click the tray icon for settings.", 9, color=MUTED).pack(side="left")
        tk.Frame(root, height=14, width=self.width + int(48 * self.scale), bg=PAPER).pack()
        self.public = None
        self.refresh()
        root.update_idletasks()
        x = (root.winfo_screenwidth() - root.winfo_reqwidth()) // 2
        y = (root.winfo_screenheight() - root.winfo_reqheight()) // 2
        root.geometry(f"+{max(0, x)}+{max(0, y - 36)}")

    def row(self, top):
        row = tk.Frame(self.root, bg=PAPER, width=self.width)
        row.pack(fill="x", padx=int(24 * self.scale), pady=(int(top * self.scale), 0))
        return row

    def text(self, parent, value, size, bold=False, color=INK, width=None):
        return tk.Label(
            parent,
            text=value,
            font=("Segoe UI", size, "bold" if bold else "normal"),
            fg=color,
            bg=PAPER,
            padx=0,
            pady=0,
            wraplength=width or self.width,
            justify="left",
            anchor="w",
        )

    def button(self, parent, text, command, *, primary=False, link=False):
        return tk.Button(
            parent,
            text=text,
            command=command,
            relief="flat",
            borderwidth=0,
            cursor="hand2",
            padx=0 if link else int(12 * self.scale),
            pady=1 if link else int(8 * self.scale),
            font=("Segoe UI", 10, "bold" if not link else "normal"),
            bg=ACCENT if primary else PAPER if link else MINT,
            fg="white" if primary else ACCENT,
            activebackground="#c2e6d8",
            activeforeground=INK,
        )

    def show(self):
        self.root.deiconify()
        window = self.root.grab_current() or self.root
        window.lift()
        window.focus_force()
        self.autostart.set(is_autostart_enabled())
        self.app.check_network()

    def refresh(self):
        self.autostart.set(is_autostart_enabled())
        self.volume_link.set(self.app.config.link_windows_volume)
        st = self.app.engine.status
        self.speaker.configure(text=self.app.config.speaker_name)
        self.badge.configure(text=self.app.status_text())
        ip = self.app.engine.server.address
        self.test_address.configure(
            text=f"Test in iPhone Safari    http://{ip}:{self.app.config.port}/"
            if ip != "127.0.0.1"
            else ""
        )
        if st.state != PlaybackState.IDLE:
            self.identity.pack_forget()
            self.playing.pack(fill="x")
        else:
            self.playing.pack_forget()
            self.identity.pack(fill="x")
            text = (
                "Audio only  ·  No PIN required"
                if not self.app.config.require_pin
                else "Audio only  ·  PIN required"
            )
            self.track.configure(text=text)
        self.mini.refresh(st)
        self.mode.configure(text=f"{self.app.config.quality_mode}   ▾")
        device = self.app.config.output_device or "Windows default"
        self.output.configure(text=f"Output   ·   {device}   ▾")
        self.refresh_sync()
        self.refresh_quality()

    def refresh_quality(self):
        state = self.app.engine.status.state
        quality = self.app.engine.player.playing_quality
        if self.quality_state == (state, quality):
            return
        self.quality_state = (state, quality)
        if state == PlaybackState.IDLE:
            self.volume_text.configure(text="")
            self.heading.configure(text="Connect your iPhone", fg=INK)
            for n, (label, value, step) in enumerate(self.help_lines, 1):
                label.configure(text=str(n), width=0)
                value.configure(text=step, wraplength=self.width - 24)
            return
        title, source, output = quality_lines(quality, state == PlaybackState.PAUSED)
        self.heading.configure(text=title, fg=ACCENT if title.startswith("Lossless") else INK)
        conversion = ""
        if output and quality:
            conversion = (
                "Original sample rate"
                if quality.sample_rate == quality.output_rate
                else "Resampled for Windows"
            )
        for (label, value, _), key, content in zip(
            self.help_lines, ("Input", "Output", "Rate"), (source, output, conversion), strict=True
        ):
            label.configure(text=key if content and output else "", width=7 if output else 0)
            value.configure(
                text=content, wraplength=self.width - int((65 if output else 16) * self.scale)
            )

    def audio_details(self):
        if self.details and self.details.winfo_exists():
            self.details.lift()
            return
        window = self.details = tk.Toplevel(self.root, bg=PAPER)
        window.title("Airdows · Audio details")
        window.iconphoto(False, self.icon)
        window.transient(self.root)
        window.resizable(False, False)
        window.bind("<Escape>", lambda _: window.destroy())
        body = tk.Frame(window, bg=PAPER)
        body.pack(padx=int(22 * self.scale), pady=int(20 * self.scale))
        self.text(body, "AirPlay quality", 12, True).pack(anchor="w")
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
        actions = tk.Frame(body, bg=PAPER)
        actions.pack(fill="x")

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

        refresh = self.button(actions, "Check again", check, link=True)
        refresh.pack(side="left")
        self.button(actions, "Open Sound settings", sound_settings, primary=True).pack(side="right")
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
        menu.tk_popup(self.mode.winfo_rootx(), self.mode.winfo_rooty() + self.mode.winfo_height())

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
            label = f"Speaker timing · {mode}"
        self.timing.configure(text=label)
        self.delay.configure(text=f"Sync offset   ·   {offset} ms")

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
        if self.app.engine.server.address == "127.0.0.1":
            msg = "No network connection yet. Connect to Wi-Fi to make this speaker discoverable."
        elif public:
            msg = "Windows marks this network as Public. Use Airdows only on a network you trust."
        else:
            msg = "If Safari can't connect, check that your firewall allows Airdows on this private network."
        self.note.configure(text=msg, fg="#925004" if public else MUTED)
        settings = public or self.app.engine.server.address == "127.0.0.1"
        self.action.configure(
            text="Network settings" if settings else "Allow on private Wi-Fi", state="normal"
        )

    def network_action(self):
        if self.public or self.app.engine.server.address == "127.0.0.1":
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
        for dev in list_wasapi_output_devices():
            menu.add_command(label=dev.name, command=lambda n=dev.name: self.app.switch_device(n))
        menu.tk_popup(self.output.winfo_rootx(), self.output.winfo_rooty() + self.output.winfo_height())

    def error(self, message):
        messagebox.showerror("Airdows", message, parent=self.root)
