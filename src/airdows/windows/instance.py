"""Route launches to one Windows tray receiver per interactive session."""

from __future__ import annotations

import ctypes
from ctypes import wintypes

_EVENT_NAME = r"Local\Airdows.Windows.ShowReceiver"
_ALREADY_EXISTS = 183
_TIMEOUT = 258


class TrayInstance:
    """An auto-reset event elects the first caller and buffers early show requests."""

    def __init__(self, name: str = _EVENT_NAME) -> None:
        self._name = name
        self._api = ctypes.WinDLL("kernel32", use_last_error=True)
        self._api.CreateEventW.argtypes = (
            wintypes.LPVOID,
            wintypes.BOOL,
            wintypes.BOOL,
            wintypes.LPCWSTR,
        )
        self._api.CreateEventW.restype = wintypes.HANDLE
        self._api.SetEvent.argtypes = (wintypes.HANDLE,)
        self._api.SetEvent.restype = wintypes.BOOL
        self._api.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
        self._api.WaitForSingleObject.restype = wintypes.DWORD
        self._api.CloseHandle.argtypes = (wintypes.HANDLE,)
        self._api.CloseHandle.restype = wintypes.BOOL

    def __enter__(self) -> TrayInstance:
        ctypes.set_last_error(0)
        self._handle = self._api.CreateEventW(None, False, False, self._name)
        error = ctypes.get_last_error()
        if not self._handle:
            raise ctypes.WinError(error)
        self.primary = error != _ALREADY_EXISTS
        return self

    def request_show(self) -> None:
        if not self._api.SetEvent(self._handle):
            raise ctypes.WinError(ctypes.get_last_error())

    def take_show_request(self) -> bool:
        # Called on the Tk thread. A zero timeout never stalls the UI or audio.
        result = self._api.WaitForSingleObject(self._handle, 0)
        if result not in (0, _TIMEOUT):
            raise ctypes.WinError(ctypes.get_last_error())
        return result == 0

    def __exit__(self, *_exc) -> None:
        self._api.CloseHandle(self._handle)
