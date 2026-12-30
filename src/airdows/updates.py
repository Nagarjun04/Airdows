"""Read-only stable release check. Browser targets never come from the response."""

import contextlib
import ctypes
import json
import re
import sys
import sysconfig
from dataclasses import dataclass

from . import __version__
from .windows.powershell import run_script

REPOSITORY = "https://github.com/Nagarjun04/Airdows"
SUPPORT = "https://buymeacoffee.com/nagarjun4"
RELEASES = REPOSITORY + "/releases/latest"


@dataclass(frozen=True)
class UpdateTarget:
    architecture: str
    switching: bool = False

    @property
    def installer(self) -> str:
        return {"x64": "AirdowsSetup.exe", "ARM64": "AirdowsSetup-arm64.exe"}[self.architecture]


def _native_machine() -> int:
    """Ask Windows about the host, even when the current process is emulated."""
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    current = kernel.GetCurrentProcess
    current.argtypes = []
    current.restype = ctypes.c_void_p
    query = kernel.IsWow64Process2
    machine_ptr = ctypes.POINTER(ctypes.c_ushort)
    query.argtypes = [ctypes.c_void_p, machine_ptr, machine_ptr]
    query.restype = ctypes.c_int
    process, native = ctypes.c_ushort(), ctypes.c_ushort()
    if not query(current(), ctypes.byref(process), ctypes.byref(native)):
        raise ctypes.WinError(ctypes.get_last_error())
    return native.value


def _detect_target() -> UpdateTarget:
    build = sysconfig.get_platform()
    machine = None
    if sys.platform == "win32":
        # Early Windows 10 lacks IsWow64Process2. Keep the known working build.
        with contextlib.suppress(AttributeError, OSError):
            machine = _native_machine()
    if machine == 0xAA64:  # IMAGE_FILE_MACHINE_ARM64
        return UpdateTarget("ARM64", switching=build == "win-amd64")
    if machine == 0x8664:  # IMAGE_FILE_MACHINE_AMD64
        return UpdateTarget("x64")
    return UpdateTarget("ARM64" if build == "win-arm64" else "x64")


TARGET = _detect_target()


def can_upgrade(version: str, installed: str) -> bool:
    # Only the one-way switch from emulated x64 to native ARM64 can use the same release.
    if version == installed:
        return TARGET.switching
    return tuple(map(int, version.split("."))) > tuple(map(int, installed.split(".")))


def parse_release(data, installed=__version__):
    if (
        not isinstance(data, dict)
        or data.get("draft") is not False
        or data.get("prerelease") is not False
    ):
        raise ValueError("Expected a stable release")
    tag = data.get("tag_name")
    if not isinstance(tag, str) or not re.fullmatch(r"v[0-9]{1,6}\.[0-9]{1,6}\.[0-9]{1,6}", tag):
        raise ValueError("Invalid version")
    if can_upgrade(tag[1:], installed):
        return tag[1:]
    return None


# Rely on the same system trust store and TLS policy as other Windows apps.
_CHECK = r"""
$ErrorActionPreference='Stop'
Add-Type -AssemblyName System.Net.Http
$handler=[System.Net.Http.HttpClientHandler]::new()
$handler.AllowAutoRedirect=$false
$client=[System.Net.Http.HttpClient]::new($handler)
try {
 $client.Timeout=[TimeSpan]::FromSeconds(7)
 $client.MaxResponseContentBufferSize=262144
 $client.DefaultRequestHeaders.UserAgent.ParseAdd("Airdows")
 $body=$client.GetStringAsync("https://api.github.com/repos/Nagarjun04/Airdows/releases/latest").GetAwaiter().GetResult()
 $obj=$body | ConvertFrom-Json
 [PSCustomObject]@{
   tag_name=$obj.tag_name
   draft=$obj.draft
   prerelease=$obj.prerelease
   installers=@($obj.assets | Where-Object { $_.state -eq 'uploaded' -and $_.name -like '*.exe' } |
     ForEach-Object { $_.name })
 } | ConvertTo-Json -Compress
} finally { $client.Dispose() }
"""


class InstallerUnavailable(ValueError):
    """The release does not contain a unique uploaded installer for this PC."""


def check_update():
    result = run_script(_CHECK, 12)
    if result.returncode or len(result.stdout) > 1024:
        raise OSError("Cannot read GitHub releases")
    data = json.loads(result.stdout)
    version = parse_release(data)
    if version:
        installers = data.get("installers")
        if not isinstance(installers, list) or installers.count(TARGET.installer) != 1:
            raise InstallerUnavailable(TARGET.installer)
    return version
