"""Windows startup registry integration (HKCU Run key)."""

from __future__ import annotations

import contextlib
import sys
from pathlib import Path

RUN_KEY_PATH = r"Software\Microsoft\Windows\CurrentVersion\Run"
APP_VALUE_NAME = "Airdows"


def default_launch_command(python_exe: str | None = None) -> str:
    """Build the command string stored in HKCU Run for silent tray startup."""
    exe = Path(python_exe or sys.executable)
    if getattr(sys, "frozen", False) and python_exe is None:
        return f'"{exe}" --background'
    # Prefer pythonw.exe on Windows so startup does not flash a console window.
    if exe.name.lower() == "python.exe":
        pythonw = exe.with_name("pythonw.exe")
        if pythonw.exists():
            exe = pythonw
    return f'"{exe}" -m airdows --background'


def is_autostart_enabled(value_name: str = APP_VALUE_NAME) -> bool:
    """Return True if Airdows is registered to start on Windows login."""
    if sys.platform != "win32":
        return False
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY_PATH, 0, winreg.KEY_READ) as key:
            winreg.QueryValueEx(key, value_name)
            return True
    except FileNotFoundError:
        return False
    except OSError:
        return False


def set_autostart_enabled(
    enabled: bool,
    *,
    command: str | None = None,
    value_name: str = APP_VALUE_NAME,
) -> bool:
    """Enable or disable Windows login auto-start under HKCU Run."""
    if sys.platform != "win32":
        return False
    import winreg

    try:
        with winreg.CreateKeyEx(
            winreg.HKEY_CURRENT_USER,
            RUN_KEY_PATH,
            0,
            winreg.KEY_SET_VALUE,
        ) as key:
            if enabled:
                winreg.SetValueEx(key, value_name, 0, winreg.REG_SZ, command or default_launch_command())
            else:
                with contextlib.suppress(FileNotFoundError):
                    winreg.DeleteValue(key, value_name)
        return True
    except OSError:
        return False
