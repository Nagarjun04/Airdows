"""Bundle only the standard Windows x64 PortAudio library used by this build."""

from pathlib import Path

from PyInstaller.utils.hooks import get_module_file_attribute

folder = "_sounddevice_data/portaudio-binaries"
dll = Path(get_module_file_attribute("sounddevice")).parent / folder / "libportaudio64bit.dll"
binaries = [(str(dll), folder)]
