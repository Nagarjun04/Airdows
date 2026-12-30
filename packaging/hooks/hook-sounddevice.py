"""Bundle only the standard native Windows PortAudio library used by this build."""

import sysconfig
from pathlib import Path

from PyInstaller.utils.hooks import get_module_file_attribute

folder = "_sounddevice_data/portaudio-binaries"
name = {"win-amd64": "libportaudio64bit.dll", "win-arm64": "libportaudioarm64.dll"}
dll = Path(get_module_file_attribute("sounddevice")).parent / folder / name[sysconfig.get_platform()]
binaries = [(str(dll), folder)]
