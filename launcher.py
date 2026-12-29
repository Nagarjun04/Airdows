"""Windowed entry point used by PyInstaller."""

import ctypes
import sys

from airdows.__main__ import main

if __name__ == "__main__":
    if sys.platform == "win32":
        # Inno Setup checks this session-local mutex before updating or removing
        # files. Windows releases the handle when the receiver process exits.
        create_mutex = ctypes.windll.kernel32.CreateMutexW
        create_mutex.argtypes = (ctypes.c_void_p, ctypes.c_int, ctypes.c_wchar_p)
        create_mutex.restype = ctypes.c_void_p
        receiver_mutex = create_mutex(None, False, r"Local\Airdows.Windows.Receiver")
    main()
    if sys.platform == "win32":
        from airdows.windows.packages import install_pending

        if receiver_mutex:
            ctypes.windll.kernel32.CloseHandle(ctypes.c_void_p(receiver_mutex))
        try:
            install_pending()
        except (OSError, ValueError):
            ctypes.windll.user32.MessageBoxW(
                None, "Could not start the verified installer. Check for updates again.", "Airdows", 16
            )
