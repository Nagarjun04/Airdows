"""Local admission policy. Treat unavailable Windows state as unknown."""

import ctypes
import hashlib
import ipaddress
import subprocess
import sys
import uuid

from .powershell import run_script


def network_id(address):
    try:
        ip = ipaddress.IPv4Address(address)
        if ip.is_loopback or sys.platform != "win32":
            return None
        result = run_script(
            f"$i=(Get-NetIPAddress -IPAddress '{ip}' -ErrorAction Stop).InterfaceIndex;"
            "(Get-NetConnectionProfile -InterfaceIndex $i -ErrorAction Stop).InstanceID",
            6,
        )
        if result.returncode == 0:
            profile = uuid.UUID(result.stdout.strip())
            if profile.int:
                return hashlib.sha256(profile.bytes).hexdigest()
    except (ValueError, OSError, subprocess.SubprocessError):
        pass
    return None


def unlocked():
    """Read WTSSessionInfoEx for the current desktop session on Windows 10+."""
    if sys.platform != "win32":
        return False
    api = ctypes.WinDLL("wtsapi32")
    data = ctypes.c_void_p()
    length = ctypes.c_ulong()
    if not api.WTSQuerySessionInformationW(None, -1, 25, ctypes.byref(data), ctypes.byref(length)):
        return False
    try:
        if length.value < 20 or not data.value:
            return False
        fields = ctypes.cast(data, ctypes.POINTER(ctypes.c_uint32))
        return fields[0] == 1 and fields[3] == 0 and fields[4] == 1
    finally:
        api.WTSFreeMemory(data)
