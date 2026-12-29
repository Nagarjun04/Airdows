"""Windows desktop integration owned by the GUI thread."""

import ctypes as ct
import io
import logging
import sys
from ctypes import wintypes as wt
from uuid import UUID

from .miniplayer import transport_icon

log = logging.getLogger("airdows.desktop")
ACTIONS = {
    "toggle": "Play / pause",
    "previous": "Previous",
    "next": "Next",
    "mute": "Mute Airdows",
    "show": "Show player",
}
MODIFIERS = {"Ctrl": 2, "Alt": 1, "Shift": 4}


def parse_shortcut(value):
    if not isinstance(value, str):
        raise ValueError("Invalid key")
    *mods, key = value.split("+")
    if not mods or any(m not in MODIFIERS for m in mods) or len(set(mods)) != len(mods):
        raise ValueError("Use Ctrl, Alt or Shift with a letter")
    if len(key) != 1 or key not in "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789" or mods == ["Shift"]:
        raise ValueError("Use Ctrl or Alt with a letter or number")
    return sum(MODIFIERS[m] for m in mods) | 0x4000, ord(key)


def backdrop(win, dark, style):
    if sys.platform != "win32":
        return
    try:
        win.update_idletasks()
        hwnd = wt.HWND(int(win.wm_frame(), 0))
        api = ct.windll.dwmapi
        for key, value in ((20, int(dark)), (33, 2), (38, {"Mica": 2, "Acrylic": 3}.get(style, 1))):
            api.DwmSetWindowAttribute(hwnd, key, ct.byref(ct.c_int(value)), 4)
    except (OSError, AttributeError, ValueError):
        log.debug("System backdrop unavailable")


def disable_maximize(root):
    """Keep resizing and minimize, but remove the native maximize action."""
    if sys.platform != "win32":
        root.resizable(False, False)
        return
    root.update_idletasks()
    hwnd = wt.HWND(int(root.wm_frame(), 0))
    api = ct.windll.user32
    style = api.GetWindowLongW(hwnd, -16)  # GWL_STYLE
    if style & 0x10000:  # WS_MAXIMIZEBOX
        api.SetWindowLongW(hwnd, -16, style & ~0x10000)
        api.SetWindowPos(hwnd, None, 0, 0, 0, 0, 0x37)  # SWP_FRAMECHANGED, preserve placement
    if not style or api.GetWindowLongW(hwnd, -16) & 0x10000:
        root.resizable(False, False)


class Button(ct.Structure):
    _fields_ = [
        ("mask", wt.DWORD),
        ("id", wt.UINT),
        ("bitmap", wt.UINT),
        ("icon", wt.HANDLE),
        ("tip", wt.WCHAR * 260),
        ("flags", wt.DWORD),
    ]


class Taskbar:
    """ITaskbarList3 thumbnail toolbar, valid after TaskbarButtonCreated."""

    def __init__(self, hwnd):
        self.hwnd = hwnd
        self.ptr = ct.c_void_p()
        self.icons = {}
        self.last = None
        self.added = False

    def call(self, index, *signature):
        vtable = ct.cast(self.ptr, ct.POINTER(ct.POINTER(ct.c_void_p))).contents
        return ct.WINFUNCTYPE(ct.c_long, ct.c_void_p, *signature)(vtable[index])

    def icon(self, name):
        if name not in self.icons:
            data = io.BytesIO()
            transport_icon(name, 32, True, "#808890").save(data, format="PNG")
            raw = data.getvalue()
            make = ct.windll.user32.CreateIconFromResourceEx
            make.restype = wt.HICON
            self.icons[name] = make(raw, len(raw), True, 0x30000, 32, 32, 0)
        return self.icons[name]

    def update(self, available, paused):
        state = (frozenset(available), paused)
        if self.last == state:
            return
        self.last = state
        if not self.ptr:
            cls = UUID("56FDF344-FD6D-11D0-958A-006097C9A090").bytes_le
            iid = UUID("EA1AFB91-9E28-4B86-90E9-9E9F8A5EEFAF").bytes_le
            if ct.windll.ole32.CoCreateInstance(cls, None, 1, iid, ct.byref(self.ptr)) < 0:
                return
            if self.call(3)(self.ptr) < 0:
                self.close()
                return
        buttons = (Button * 3)()
        for i, key in enumerate(("previous", "toggle", "next")):
            name = ("play" if paused else "pause") if key == "toggle" else key
            buttons[i] = Button(
                14, 410 + i, 0, self.icon(name), name.title(), 0 if key in available else 1
            )
        # Slots 15 and 16 are ThumbBarAddButtons and ThumbBarUpdateButtons.
        action = self.call(16 if self.added else 15, wt.HWND, wt.UINT, ct.POINTER(Button))
        if action(self.ptr, self.hwnd, 3, buttons) >= 0:
            self.added = True

    def close(self):
        if self.ptr:
            self.call(2)(self.ptr)
            self.ptr = ct.c_void_p()
        for hicon in self.icons.values():
            if hicon:
                ct.windll.user32.DestroyIcon(wt.HICON(hicon))
        self.icons.clear()


class Desktop:
    def __init__(self, app):
        self.app = app
        self.keys = {}
        self.failed = []
        self.hwnd = wt.HWND(int(app._panel.root.wm_frame(), 0))
        self.taskbar = Taskbar(self.hwnd)
        self.ready = False
        self.created = ct.windll.user32.RegisterWindowMessageW("TaskbarButtonCreated")
        args = (wt.HWND, wt.UINT, ct.c_size_t, ct.c_ssize_t)
        self.api = ct.windll.comctl32
        self.api.DefSubclassProc.argtypes = args
        self.api.DefSubclassProc.restype = ct.c_ssize_t
        self.proc = ct.WINFUNCTYPE(ct.c_ssize_t, *args, ct.c_size_t, ct.c_size_t)(self.handle)
        if not self.api.SetWindowSubclass(self.hwnd, self.proc, 80, 0):
            raise OSError("Window integration unavailable")
        self.register()

    def register(self):
        for code in self.keys:
            ct.windll.user32.UnregisterHotKey(self.hwnd, code)
        self.keys.clear()
        self.failed.clear()
        for code, key in enumerate(ACTIONS, 600):
            binding = self.app.config.shortcuts.get(key)
            if not binding:
                continue
            try:
                if ct.windll.user32.RegisterHotKey(self.hwnd, code, *parse_shortcut(binding)):
                    self.keys[code] = key
                    continue
            except ValueError:
                pass
            self.failed.append(ACTIONS[key])

    def handle(self, hwnd, msg, w, param, _id, _data):
        if msg == 0x112 and (w & 0xFFF0) == 0xF030:  # WM_SYSCOMMAND / SC_MAXIMIZE
            return 0
        if msg == self.created:
            self.ready = True
            self.taskbar.last = None
            self.taskbar.added = False
        elif msg == 0x218 and w in (7, 18):  # WM_POWERBROADCAST, resume
            self.app.engine.server.wake = True
        elif msg == 0x312 and w in self.keys:
            self.app._post(self.app.desktop_action, self.keys[w])
            return 0
        elif msg == 0x111 and (w >> 16) == 0x1800 and 410 <= (w & 65535) <= 412:
            self.app._post(self.app.desktop_action, ("previous", "toggle", "next")[(w & 65535) - 410])
            return 0
        return self.api.DefSubclassProc(hwnd, msg, w, param)

    def tick(self):
        if not self.ready:
            return
        engine = self.app.engine
        session = engine.server.active_session
        paused = engine.status.state == "paused"
        try:
            self.taskbar.update(session.controls(paused) if session else {}, paused)
        except (OSError, ValueError, AttributeError):
            self.ready = False
            log.debug("Thumbnail toolbar unavailable", exc_info=True)

    def close(self):
        for code in self.keys:
            ct.windll.user32.UnregisterHotKey(self.hwnd, code)
        self.api.RemoveWindowSubclass(self.hwnd, self.proc, 80)
        self.taskbar.close()
