"""Listening and Windows panels for the single settings window."""

import time
import tkinter as tk
from tkinter import messagebox

from .artwork import ACCENT, INK, MUTED, PAPER, WHITE
from .desktop import ACTIONS, backdrop, parse_shortcut


class Options:
    def build_studio(self):
        self.toggle("Original · bypass EQ, boost and effects", "original", 60)
        self.toggle("Automatic level matching", "normalize", 101)
        self.toggle("Dynamic bass for quiet passages", "dynamic_bass", 142)
        self.toggle("Headphone crossfeed", "crossfeed", 183)
        self.separator(228)
        self.label("Parametric EQ", 240, 14, True, INK, w=215)
        self.action(f"Edit {len(self.cfg.parametric)} bands…", self.bands, 253, 238, 224)
        self.label("Level-matched comparison", 284, 14, True, INK, w=237)
        self.menu(
            self.engine.player.compare or "Off",
            ["Off", "Original", "Processed"],
            self.set_comparison,
            265,
            281,
            212,
        )
        self.label("Compare at a similar level. The louder side is reduced.", 316, 12)
        self.separator(357)
        self.label("Output profile", 365, 14, True, INK, w=188)
        name = self.profile_name()
        from .miniplayer import _fit

        label = self.label("", 365, 13, False, ACCENT, x=166, w=310)
        label.configure(text=_fit(label, name or "Select an output first", self.p.px(302)))
        self.action("Save tuning", lambda: self.profile(True), 22, 408, 216, True)
        self.action("Remove profile", lambda: self.profile(False), 249, 408, 226)
        self.label("Saved EQ and effects load when this output is selected.", 451, 12)

    def set_comparison(self, mode):
        if self.cfg.original and mode != "Off":
            messagebox.showinfo(
                "Comparison", "Switch off Original to compare your settings.", parent=self.win
            )
            return
        self.engine.player.compare = "" if mode == "Off" else mode
        self.page("Studio")

    def profile_name(self):
        return self.engine.player.endpoint_name or self.engine.player.device_name

    def profile(self, save):
        name = self.profile_name()
        if not name:
            messagebox.showinfo(
                "Output profile", "Play audio or select a specific output first.", parent=self.win
            )
            return
        if save:
            if name in self.cfg.sound_profiles and not messagebox.askyesno(
                "Output profile", "Replace the saved tuning for this output?", parent=self.win
            ):
                return
            self.cfg.sound_profiles[name] = self.cfg.tuning()
            self.cfg.activate_profile(name)
        else:
            self.cfg.sound_profiles.pop(name, None)
            self.cfg.activate_profile(None)
        self.apply_audio()
        self.cfg.save()

    def bands(self):
        from .preferences import window

        win = window(self.p, "Parametric EQ", 460, 436)
        win.transient(self.win)
        win.grab_set()
        p = self.p
        p.label(win, "Parametric EQ", 20, 13, 420, 32, 21, bold=True)
        p.label(
            win,
            "Leave a row blank to remove it. Q sets the bandwidth.",
            20,
            46,
            420,
            24,
            13,
            color=MUTED,
        )
        for j, text in enumerate(("Frequency · Hz", "Gain · dB", "Q")):
            p.label(win, text, 22 + j * 142, 76, 124, 24, 13, bold=True)
        fields = []
        for i in range(6):
            row = []
            for j in range(3):
                e = tk.Entry(
                    win,
                    font=p.font(14),
                    fg=p.color(INK),
                    insertbackground=p.color(INK),
                    bg=p.color(WHITE),
                    bd=1,
                    relief="solid",
                    justify="center",
                )
                p.place(e, 22 + j * 142, 105 + 40 * i, 124, 32)
                if i < len(self.cfg.parametric):
                    e.insert(0, str(self.cfg.parametric[i][j]))
                row.append(e)
            fields.append(row)
        p.label(
            win, "20–20,000 Hz    ·    −12 to +12 dB    ·    Q 0.2–10", 22, 346, 420, 24, 13, color=MUTED
        )

        def save():
            bands = []
            for row in fields:
                if not any(e.get().strip() for e in row):
                    continue
                try:
                    f, g, q = [float(e.get()) for e in row]
                    if not (20 <= f <= 20000 and -12 <= g <= 12 and 0.2 <= q <= 10):
                        raise ValueError
                except ValueError:
                    messagebox.showerror(
                        "Parametric EQ", "Fill all three values within the ranges shown.", parent=win
                    )
                    return
                bands.append([f, g, q])
            win.destroy()
            self.cfg.eq_bypass = False
            self.cfg.original = False
            self.set("parametric", bands)

        p.button(win, "Cancel", win.destroy, 156, 381, 106, 40)
        p.button(win, "Apply", save, 277, 381, 156, 40, pill=ACCENT, color=WHITE, bold=True)
        win.bind("<Escape>", lambda e: win.destroy())
        win.bind("<Return>", lambda e: save())

    def signal(self):
        d = self.engine.diagnostics()
        cfg = self.cfg
        stages = []
        if cfg.original:
            stages.append("Original")
        elif self.engine.player.compare == "Original":
            stages.append("Original · level matched")
        else:
            if d["eq_active"]:
                stages.append("EQ")
            if cfg.normalize:
                stages.append(f"Level {d['normalization_db']:+.1f} dB")
            if cfg.dynamic_bass:
                stages.append("Dynamic bass")
            if cfg.crossfeed:
                stages.append("Crossfeed")
            if cfg.boost_db:
                stages.append(f"+{cfg.boost_db} dB boost")
            if self.engine.player.compare:
                stages.append("Level matched")
        source = "Rate conversion" if d["resampling"] else "Native rate"
        mode = "Exclusive" if d["exclusive"] else "Shared"
        route = self.engine.player.endpoint_name or "Waiting for playback"
        self.p.processing.configure(
            text="  →  ".join(stages or ["Flat"])
            + (
                f"\n{source}  ·  {mode}  ·  {d['speaker_level']}% speaker level"
                if d["output_hz"]
                else ""
            )
            + f"\n{route}"
        )
        if d["output_hz"] is None:
            for _, value in self.p.metrics:
                value.configure(text="Waiting for audio")

    def calibrate(self):
        from .preferences import window

        p = self.p
        win = window(p, "Sync two speakers", 456, 386)
        win.transient(self.win)
        p.label(win, "Sync two speakers", 22, 14, 410, 38, 21, bold=True)
        p.label(win, "1   Select both PCs in the same AirPlay session.", 22, 60, 415, 30, 14, bold=True)
        p.label(
            win,
            f"2   Set one PC as Reference. This PC is {self.engine.server.address}.",
            22,
            96,
            420,
            32,
            13,
        )
        p.label(win, "3   On the other PC choose Follow and enter that address.", 22, 127, 420, 32, 13)
        p.label(win, "4   If you hear an echo, delay the earlier speaker.", 22, 160, 420, 30, 13)
        status = p.label(win, "", 22, 201, 415, 34, 14, bold=True, color=ACCENT)
        start = self.cfg.latency_offset_ms

        def change(n):
            value = max(0, min(1500, self.cfg.latency_offset_ms + n))
            self.engine.set_latency_offset(value)
            self.page("Rooms")

        def tick():
            if win.winfo_exists():
                linked = self.engine.server.rooms.matched
                clock = (
                    "Same clock"
                    if linked
                    else "Sender clock"
                    if self.engine.player.sync_active
                    else "No clock lock"
                )
                status.configure(
                    text=f"{clock}   ·   {self.cfg.sync_role}   ·   Delay {self.cfg.latency_offset_ms} ms"
                )
                win.after(450, tick)

        tick()
        for i, n in enumerate((-5, -1, 1, 5)):
            p.button(
                win, f"{n:+d} ms", lambda delta=n: change(delta), 20 + 105 * i, 247, 98, 38, pill=PAPER
            )
        p.button(
            win, "Undo changes", lambda: change(start - self.cfg.latency_offset_ms), 20, 315, 177, 42
        )
        p.button(win, "Done", win.destroy, 252, 315, 181, 42, pill=ACCENT, color=WHITE)
        win.bind("<Escape>", lambda e: win.destroy())

    def widget(self, key, value):
        self.set(key, value)
        self.p.show_widget()

    def timer_text(self):
        left = self.engine.server.sleep_deadline - time.monotonic()
        return f"Disconnect in {int(left // 60) + 1} min" if left > 0 else "Sleep timer off"

    def timer(self, minutes):
        if minutes and not self.engine.server.active_session:
            messagebox.showinfo("Sleep timer", "Connect a sender first.", parent=self.win)
            return
        self.engine.server.set_timer(minutes)
        self.timer_label.configure(text=self.timer_text())

    def connection_check(self):
        from .preferences import window

        win = window(self.p, "Connection check", 458, 387)
        self.app.check_network()
        self.p.label(win, "Connection check", 22, 14, 410, 38, 21, bold=True)
        rows = [self.p.label(win, "", 22, 66 + i * 40, 414, 33, 13, color=INK) for i in range(6)]

        def tick():
            if not win.winfo_exists():
                return
            server = self.engine.server
            d = self.engine.diagnostics()
            rules = (
                "Both app rules enabled"
                if self.app.rules
                else "Review app rules"
                if self.app.rules is False
                else "Checking…"
            )
            values = (
                f"Receiver   ·   {server.address}   ·   {self.app.status_text()}",
                "Discovery   ·   " + ("Advertised" if server._published else "Waiting for network"),
                "Private firewall   ·   " + rules,
                "Timing   ·   " + d["timing"] + ("   ·   Personal Hotspot" if server.on_hotspot else ""),
                "Playback   ·   " + (self.p.health() if server.active_session else "No sender"),
                f"Test on iPhone   ·   http://{server.address}:{server.config.port}/",
            )
            for label, value in zip(rows, values, strict=True):
                label.configure(text=value)
            win.after(750, tick)

        tick()
        self.p.button(win, "Refresh", self.p.refresh_network, 21, 321, 199, 40, pill=PAPER)
        self.p.button(
            win,
            "General settings",
            lambda: (win.destroy(), self.p.page(True)),
            230,
            321,
            205,
            40,
            pill=ACCENT,
            color=WHITE,
        )
        win.bind("<Escape>", lambda e: win.destroy())

    def build_windows(self):
        self.timer_label = self.label(self.timer_text(), 65, 14, True, INK, w=229)
        self.menu(
            "Set sleep timer",
            ["Off", "15 min", "30 min", "45 min", "60 min", "90 min"],
            lambda s: self.timer(0 if s == "Off" else int(s.split()[0])),
            263,
            62,
            214,
        )
        self.label("Disconnect inactive sender", 109, 14, True, INK, w=244)
        self.menu(
            f"{self.cfg.idle_minutes} min" if self.cfg.idle_minutes else "Off",
            ["Off", "5 min", "15 min", "30 min", "60 min"],
            lambda s: self.set("idle_minutes", 0 if s == "Off" else int(s.split()[0])),
            263,
            107,
            214,
        )
        self.toggle("Follow any Windows default output", "follow_default", 151)
        self.choice("Window material", "backdrop", ["Mica", "Acrylic", "Solid"], 196, self.material)
        self.separator(247)
        self.label("Global shortcuts", 258, 15, True, INK, w=240)
        self.action("Customize…", self.hotkeys, 264, 254, 212)
        problems = self.app.shell.failed if self.app.shell else []
        self.label(
            ("Unavailable · " + ", ".join(problems))
            if problems
            else "Shortcuts work even when Airdows is in the tray.",
            295,
            12,
        )
        self.separator(337)
        self.label("When you click the tray icon", 353, 14, True, INK)
        self.label("Open playback controls during a stream, or the main window when idle.", 387, 12)
        self.action("Show tray player", lambda: self.p.compact(flyout=True), 22, 438, 454)

    def material(self, style):
        self.cfg.backdrop = style
        for win in (self.win, self.p.root):
            backdrop(win, self.p.dark, style)
        self.set("backdrop", style)

    def hotkeys(self):
        from .preferences import window

        win = window(self.p, "Global shortcuts", 425, 394)
        win.transient(self.win)
        win.grab_set()
        p = self.p
        p.label(win, "Global shortcuts", 22, 18, 385, 32, 20, bold=True)
        p.label(
            win, "Example: Ctrl+Alt+P. Clear a field to turn it off.", 22, 53, 385, 27, 13, color=MUTED
        )
        entries = {}
        for i, (key, name) in enumerate(ACTIONS.items()):
            y = 88 + i * 44
            p.label(win, name, 22, y, 162, 33, 14, bold=True)
            e = tk.Entry(
                win, font=p.font(14), bg=p.color(WHITE), fg=p.color(INK), insertbackground=p.color(INK)
            )
            p.place(e, 191, y, 211, 35)
            e.insert(0, self.cfg.shortcuts.get(key, ""))
            entries[key] = e

        def save():
            keys = {}
            seen = set()
            try:
                for key, e in entries.items():
                    if not e.get().strip():
                        continue
                    binding = "+".join(x.strip().title() for x in e.get().split("+"))
                    parsed = parse_shortcut(binding)
                    if parsed in seen:
                        raise ValueError("Each shortcut must be unique")
                    seen.add(parsed)
                    keys[key] = binding
            except ValueError as exc:
                messagebox.showerror("Shortcut", str(exc), parent=win)
                return
            self.cfg.shortcuts = keys
            self.cfg.save()
            if self.app.shell:
                self.app.shell.register()
            self.page("Windows")
            win.destroy()

        p.button(win, "Cancel", win.destroy, 133, 331, 103, 39)
        p.button(win, "Save", save, 245, 331, 156, 39, pill=ACCENT, color=WHITE)
        win.bind("<Escape>", lambda e: win.destroy())

    def build_updates(self):
        self.toggle("Check GitHub automatically", "auto_updates", 65)
        self.toggle("Download verified updates automatically", "auto_download", 110, self.set_download)
        self.label("Checks at startup and daily while Airdows runs.", 151, 13)
        self.label("Windows Setup opens only when you choose Install.", 178, 13)
        self.update_text = self.label(
            self.app.update_status or "Updates are optional.", 219, 14, True, ACCENT
        )
        self.action("Check now", self.app.check_updates, 20, 263, 212)
        self.download_button = self.action("Download latest", self.app.stage, 247, 263, 229)
        self.install_button = self.action(
            "Install verified Setup…", self.app.install, 20, 314, 456, True
        )
        self.show_downloads()
        self.separator(376)
        self.label("Rollback", 385, 14, True, INK)
        self.label("Download the previous stable version, then choose Install.", 411, 12)
        self.action("Download previous version", lambda: self.app.stage(rollback=True), 20, 447, 456)

    def show_downloads(self):
        if self.app.latest and not self.app.downloading:
            self.p.place(self.download_button, 247, 263, 229, 37)
        else:
            self.download_button.place_forget()
        if self.app.package:
            self.install_button.configure(text=f"Install verified Setup {self.app.package[0]}…")
            self.p.place(self.install_button, 20, 314, 456, 37)
        else:
            self.install_button.place_forget()

    def set_download(self, key, value):
        if value:
            self.cfg.auto_updates = True
        self.set(key, value)
