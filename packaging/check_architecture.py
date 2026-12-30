"""Verify the bootloader and bundled native code before creating Windows Setup."""

import struct
import sys
from pathlib import Path

from PyInstaller.archive.readers import CArchiveReader


def require_machine(name, data, expected):
    if data[:2] != b"MZ":
        raise ValueError(f"Missing DOS header in {name}")
    offset = struct.unpack_from("<I", data, 60)[0]
    signature, machine = struct.unpack_from("<4sH", data, offset)
    if signature != b"PE\0\0" or machine != expected:
        raise ValueError(
            f"Unexpected PE architecture in {name}: {machine:#06x}, expected {expected:#06x}"
        )


def check(exe, arch):
    machine, portaudio = {
        "arm64": (0xAA64, "libportaudioarm64.dll"),
        "x64": (0x8664, "libportaudio64bit.dll"),
    }[arch]
    require_machine(exe.name, exe.read_bytes(), machine)
    archive = CArchiveReader(str(exe))
    libraries = []
    for name in archive.toc:
        if name.lower().endswith((".dll", ".pyd", ".exe")):
            require_machine(name, archive.extract(name), machine)
            libraries.append(Path(name).name.lower())
    if portaudio not in libraries or not any(name.startswith("avcodec-") for name in libraries):
        raise ValueError("Missing native PortAudio or FFmpeg decoder")
    print(f"Verified {arch} executable and {len(libraries)} native modules including {portaudio}")


if __name__ == "__main__":
    check(Path("dist/Airdows.exe"), sys.argv[1])
