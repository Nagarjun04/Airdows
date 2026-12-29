"""DPI-scaled surfaces and keyboard-accessible Tk controls for the receiver."""

from __future__ import annotations

import tkinter as tk

from PIL import Image, ImageDraw, ImageTk

from .artwork import ACCENT, AMBER, INK, MINT, MUTED, PAPER, RESAMPLE, RULE, WHITE, rounded


def symbol(name, size, color):
    image = Image.new("RGBA", (96, 96))
    draw = ImageDraw.Draw(image)

    def stroke(points):
        draw.line(points, fill=color, width=7, joint="curve")

    if name == "settings":
        for y, x in ((20, 60), (48, 32), (76, 56)):
            stroke(((11, y), (85, y)))
            draw.ellipse((x - 10, y - 10, x + 10, y + 10), fill=WHITE, outline=color, width=6)
    elif name == "compact":
        draw.rounded_rectangle((6, 15, 90, 81), 10, outline=color, width=6)
        draw.rounded_rectangle((44, 43, 80, 70), 5, fill=color)
    elif name == "output":
        draw.rounded_rectangle((24, 6, 72, 90), 10, outline=color, width=6)
        draw.ellipse((41, 18, 55, 32), fill=color)
        draw.ellipse((34, 44, 62, 72), outline=color, width=6)
    elif name == "mode":
        for x, h in zip(range(12, 90, 18), (12, 25, 41, 21, 9), strict=True):
            draw.rounded_rectangle((x - 4, 48 - h, x + 4, 48 + h), 4, fill=color)
    elif name == "timing":
        draw.ellipse((9, 9, 87, 87), outline=color, width=7)
        stroke(((48, 23), (48, 48), (66, 59)))
    elif name == "wifi":
        for r in (23, 45, 67):
            draw.arc((48 - r, 82 - r, 48 + r, 82 + r), 228, 312, fill=color, width=9)
        draw.ellipse((41, 74, 55, 88), fill=color)
    elif name == "back":
        stroke(((60, 14), (26, 48), (60, 82)))
    elif name == "info":
        draw.ellipse((8, 8, 88, 88), outline=color, width=7)
        draw.ellipse((43, 24, 53, 34), fill=color)
        stroke(((48, 42), (48, 70)))
    else:
        raise ValueError(name)
    return image.resize((size, size), RESAMPLE)


def toggle(on: bool, width: int, height: int):
    image = Image.new("RGBA", (168, 100))
    pen = ImageDraw.Draw(image)
    pen.rounded_rectangle((0, 0, 167, 99), 50, fill=ACCENT if on else "#bbbfc9")
    x = 78 if on else 10
    pen.ellipse((x, 10, x + 79, 89), fill=WHITE)
    return image.resize((width, height), RESAMPLE)


DARK = {
    PAPER: "#141519",
    WHITE: "#23252c",
    INK: "#f3f4f8",
    MUTED: "#b4bac7",
    ACCENT: "#56e1b1",
    MINT: "#324540",
    RULE: "#363942",
    AMBER: "#ffbc77",
    "#bc303c": "#ff888c",
}


def dark_mode(theme):
    if theme == "System":
        try:
            import winreg

            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize"
            ) as key:
                return not winreg.QueryValueEx(key, "AppsUseLightTheme")[0]
        except (ImportError, OSError):
            return False
    return theme == "Dark"


PANEL_HEIGHT = 648


class Controls:
    """Place controls in logical pixels so resizing artwork cannot move the window."""

    def __init__(self, root):
        self.scale = min(
            root.winfo_fpixels("1i") / 96,
            (root.winfo_screenheight() - 108) / PANEL_HEIGHT,
            (root.winfo_screenwidth() - 16) / 420,
        )
        self.images = {}

        self.dark = False

    def color(self, key):
        return DARK.get(key, key) if self.dark else key

    def px(self, n):
        return round(n * self.scale)

    def place(self, widget, x, y, width, height):
        widget.place(
            x=self.px(x),
            y=self.px(y),
            width=self.px(x + width) - self.px(x),
            height=self.px(y + height) - self.px(y),
        )
        return widget

    def font(self, size, bold=False):
        return ("Segoe UI Semibold" if bold else "Segoe UI", -self.px(size))

    def photo(self, key, make):
        if key not in self.images:
            self.images[key] = ImageTk.PhotoImage(make())
        return self.images[key]

    def card(self, parent, y, height, *, lines=()):
        frame = self.place(tk.Frame(parent, bg=self.color(PAPER)), 20, y, 380, height)
        photo = self.photo(
            ("card", height),
            lambda: rounded(
                Image.new("RGB", (self.px(380), self.px(height)), self.color(WHITE)), self.px(21)
            ),
        )
        self.place(tk.Label(frame, image=photo, bg=self.color(PAPER), bd=0), 0, 0, 380, height)
        for line in lines:
            self.place(tk.Frame(frame, bg=self.color(RULE)), 16, line, 348, 1)
        return frame

    def label(self, parent, text, x, y, w, h, size=14, *, color=INK, bold=False, bg=WHITE, anchor="w"):
        item = tk.Label(
            parent,
            text=text,
            fg=self.color(color),
            bg=self.color(bg),
            font=self.font(size, bold),
            bd=0,
            anchor=anchor,
            justify="center" if anchor == "center" else "left",
            padx=0,
            pady=0,
        )
        return self.place(item, x, y, w, h)

    def icon(self, parent, name, x, y, size=20, color=MUTED, bg=WHITE):
        bg, color = self.color(bg), self.color(color)
        photo = self.photo((name, size, color), lambda: symbol(name, self.px(size), color))
        self.place(tk.Label(parent, image=photo, bg=bg, bd=0), x, y, size, size)

    def button(
        self,
        parent,
        text,
        command,
        x,
        y,
        w,
        h,
        *,
        color=ACCENT,
        bg=WHITE,
        anchor="center",
        size=14,
        bold=False,
        pill=None,
        glyph=None,
    ):
        bg = self.color(bg)
        if pill != ACCENT:
            color = self.color(color)
            pill = self.color(pill)
        button = tk.Button(
            parent,
            text=text,
            command=command,
            fg=color,
            bg=bg,
            bd=0,
            cursor="hand2",
            anchor=anchor,
            font=self.font(size, bold),
            relief="flat",
            overrelief="flat",
            activeforeground=color,
            activebackground=bg,
            padx=0,
            pady=0,
            highlightthickness=1,
            highlightbackground=bg,
            highlightcolor=ACCENT,
        )
        if pill or glyph:

            def face(fill):
                ww, hh = self.px(w) - 4, self.px(h) - 4
                image = rounded(Image.new("RGB", (ww, hh), fill), hh // 2)
                if glyph:
                    mark = symbol(glyph, self.px(20), color)
                    image.alpha_composite(mark, ((ww - mark.width) // 2, (hh - mark.height) // 2))
                return image

            fill = pill or bg
            hover = "#005e47" if pill == ACCENT else self.color(MINT)
            normal = self.photo((glyph, w, h, fill, color), lambda: face(fill))
            over = self.photo((glyph, w, h, hover, color), lambda: face(hover))
            button.bind("<Enter>", lambda _: button.configure(image=over))
            button.bind("<Leave>", lambda _: button.configure(image=normal))
            button.configure(image=normal, compound="none" if glyph else "center")
        else:
            button.configure(activebackground=self.color(MINT))
            button.bind("<Enter>", lambda _: button.configure(bg=self.color(MINT)))
            button.bind("<Leave>", lambda _: button.configure(bg=bg))
        return self.place(button, x, y, w, h)

    def switch(self, parent, name, variable, callback, y):
        def thumb(on):
            return self.photo(("switch", on), lambda: toggle(on, self.px(42), self.px(25)))

        control = tk.Checkbutton(
            parent,
            text=name,
            variable=variable,
            command=callback,
            image=thumb(False),
            selectimage=thumb(True),
            bg=self.color(WHITE),
            activebackground=self.color(WHITE),
            selectcolor=self.color(WHITE),
            bd=0,
            indicatoron=False,
            relief="flat",
            offrelief="flat",
            overrelief="flat",
            cursor="hand2",
            takefocus=True,
            highlightthickness=1,
            highlightbackground=self.color(WHITE),
            highlightcolor=ACCENT,
            padx=0,
            pady=0,
        )
        return self.place(control, 314, y, 52, 34)
