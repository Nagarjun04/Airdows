"""Compact receiver status and connection help. All Tk work stays on the UI thread."""

from __future__ import annotations

import os
import tkinter as tk
from tkinter import messagebox, simpledialog

from PIL import ImageTk

from ..app import PlaybackState
from ..audio import list_wasapi_output_devices
from .autostart import is_autostart_enabled

PAPER = "#f8faf9"
INK = "#152824"
MUTED = "#516962"
ACCENT = "#006b51"
MINT = "#dfefe9"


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
        header = self.row(22)
        self.logo = ImageTk.PhotoImage(image.resize((int(32 * self.scale),) * 2))
        tk.Label(header, image=self.logo, bg=PAPER).pack(side="left", padx=(0, 9))
        self.text(header, "Airdows", 14, True).pack(side="left")
        self.badge = self.text(header, "Starting…", 10, True, ACCENT)
        self.badge.pack(side="right")

        title = self.row(22)
        self.text(title, "AirPlay speaker", 10, color=MUTED).pack(side="left")
        self.button(title, "Rename", self.rename, link=True).pack(side="right")
        self.speaker = self.text(self.row(0), "", 19, True)
        self.speaker.pack(anchor="w")
        self.track = self.text(self.row(4), "", 10, color=MUTED)
        self.track.pack(anchor="w")

        self.output = self.button(self.row(12), "", self.select_output)
        self.output.configure(anchor="w", wraplength=self.width - 32)
        self.output.pack(fill="x")
        sync_row = self.row(6)
        self.timing = self.text(sync_row, "", 10, color=MUTED)
        self.timing.pack(side="left")
        self.delay = self.button(sync_row, "", self.adjust_delay, link=True)
        self.delay.pack(side="right")
        self.autostart = tk.BooleanVar(root)
        tk.Checkbutton(
            self.row(8),
            text="Start with Windows in the tray",
            variable=self.autostart,
            command=lambda: self.app.set_autostart(self.autostart.get()),
            font=("Segoe UI", 10),
            bg=PAPER,
            fg=INK,
            selectcolor=PAPER,
            activebackground=PAPER,
            activeforeground=ACCENT,
            cursor="hand2",
            padx=4,
            highlightthickness=0,
            anchor="w",
        ).pack(anchor="w")
        self.text(self.row(20), "Connect your iPhone", 11, True).pack(anchor="w")
        for n, step in enumerate(
            (
                "Join the same Wi-Fi network as this PC.",
                "Play audio, then open Control Center.",
                "Tap AirPlay in Now Playing and pick this speaker.",
            ),
            1,
        ):
            line = self.row(5)
            self.text(line, str(n), 10, True, ACCENT).pack(side="left", anchor="n", padx=(0, 10))
            self.text(line, step, 10, color=MUTED, width=self.width - 24).pack(side="left")

        self.test_address = self.text(self.row(16), "", 10, color=ACCENT)
        self.test_address.pack(anchor="w")
        self.note = self.text(self.row(6), "", 10, color=MUTED)
        self.note.configure(text="Checking network settings…", height=3)
        self.note.pack(anchor="w")
        actions = self.row(12)
        self.action = self.button(actions, "Network settings", self.network_action)
        self.action.configure(state="disabled")
        self.action.pack(side="left")
        self.button(actions, "Hide to tray", root.withdraw, primary=True).pack(side="right")
        foot = self.row(14)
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
        st = self.app.engine.status
        self.speaker.configure(text=self.app.config.speaker_name)
        self.badge.configure(text=self.app.status_text())
        ip = self.app.engine.server.address
        self.test_address.configure(
            text=f"Test in iPhone Safari    http://{ip}:{self.app.config.port}/"
            if ip != "127.0.0.1"
            else ""
        )
        track = " · ".join(s for s in (st.track_title, st.track_artist) if s)
        if st.state != PlaybackState.IDLE:
            text = track or f"{st.client_name}  ·  {st.codec_name}"
        else:
            text = (
                "Audio only  ·  No PIN required"
                if not self.app.config.require_pin
                else "Audio only  ·  PIN required"
            )
        self.track.configure(text=text[:100])
        device = self.app.config.output_device or "Windows default"
        self.output.configure(text=f"Output   ·   {device}   ▾")
        self.refresh_sync()

    def refresh_sync(self):
        self.sync_state = (self.app.engine.player.sync_active, self.app.config.latency_offset_ms)
        active, offset = self.sync_state
        self.timing.configure(text="Sender clock active" if active else "Speaker timing")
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
