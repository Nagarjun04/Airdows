"""Keyboard and pointer control for Airdows only. Never writes the Windows endpoint."""

import tkinter as tk

from .artwork import ACCENT, MUTED, RULE, WHITE


class Level:
    def __init__(self, p, parent, x, y, width):
        self.p = p
        self.player = p.app.engine.player
        self.last = None
        self.mute = p.button(parent, "Mute", self.toggle, x, y, 63, 30, size=12, bold=True)
        self.canvas = p.place(
            tk.Canvas(
                parent,
                bg=p.color(WHITE),
                bd=0,
                highlightthickness=1,
                highlightbackground=p.color(WHITE),
                highlightcolor=p.color(ACCENT),
                cursor="hand2",
                takefocus=True,
            ),
            x + 66,
            y,
            width - 123,
            30,
        )
        self.value = p.label(parent, "", x + width - 55, y, 55, 30, 12, color=MUTED, anchor="e")
        self.width = p.px(width - 123) - 2
        for event in ("<Button-1>", "<B1-Motion>"):
            self.canvas.bind(event, self.drag)
        self.canvas.bind("<ButtonRelease-1>", lambda e: self.save())
        for key, step in (("Left", -2), ("Right", 2), ("Down", -2), ("Up", 2)):
            self.canvas.bind("<" + key + ">", lambda e, s=step: self.step(s))
        self.canvas.bind("<space>", lambda e: self.toggle())
        self.refresh()

    def drag(self, event):
        self.canvas.focus_set()
        self.set((event.x - self.p.px(7)) / (self.width - self.p.px(14)))

    def step(self, delta):
        self.set(self.player.master_volume + delta / 100)
        self.save()

    def set(self, value):
        value = round(max(0, min(1, value)), 2)
        self.player.muted = False
        self.player.set_master_volume(value)
        self.p.app.config.master_volume = value
        self.refresh()

    def save(self):
        self.p.app.config.save()

    def toggle(self):
        self.player.muted = not self.player.muted
        self.refresh()

    def refresh(self):
        state = (self.player.muted, self.player.master_volume)
        if self.last == state:
            return
        self.last = state
        muted, level = state
        self.mute.configure(text="Unmute" if muted else "Mute")
        self.value.configure(text="Muted" if muted else f"{level:.0%}")
        c = self.canvas
        c.delete("all")
        p = self.p
        x, y = p.px(7), p.px(14)
        end = x + (self.width - 2 * x) * level
        color = p.color(MUTED if muted else ACCENT)
        c.create_line(x, y, self.width - x, y, fill=p.color(RULE), width=p.px(5), capstyle="round")
        c.create_line(x, y, end, y, fill=color, width=p.px(5), capstyle="round")
        r = p.px(6)
        c.create_oval(end - r, y - r, end + r, y + r, fill=color, outline="")
