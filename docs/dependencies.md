# Dependencies and acknowledgments

The [MIT license](../LICENSE) covers the Airdows source. The Python package contains Airdows code and declares dependencies in [pyproject.toml](../pyproject.toml). Pip installs those libraries separately.

| Project | Role | Package license |
| --- | --- | --- |
| [PyAV](https://pypi.org/project/av/) | Decoding and resampling through FFmpeg | BSD-3-Clause |
| [cryptography](https://pypi.org/project/cryptography/) | Pairing and stream protection | Apache-2.0 or BSD-3-Clause |
| [ifaddr](https://pypi.org/project/ifaddr/) | Network interface lookup | MIT |
| [NumPy](https://pypi.org/project/numpy/) | Stereo sample processing | BSD-3-Clause and bundled component licenses |
| [Pillow](https://pypi.org/project/pillow/) | Album artwork and tray icons | MIT-CMU |
| [pylibairplay](https://github.com/feedthedogs/pylibairplay) | AirPlay protocol helpers | MIT |
| [pystray](https://pypi.org/project/pystray/) | Windows tray controls | LGPLv3 |
| [python-sounddevice](https://pypi.org/project/sounddevice/) | Audio output through PortAudio | MIT |
| [Zeroconf](https://pypi.org/project/zeroconf/) | DNS-SD records and built-in discovery | LGPL-2.1-or-later |

For the exact versions, see the [Windows build constraints](../packaging/constraints.txt). The app uses Windows APIs, Tk, and the installed Bonjour service when available. It does not bundle Apple's Bonjour installer. The test suite also uses [pyatv](https://github.com/postlund/pyatv) as an independent sender, srptools, pytest, and pytest-asyncio. Ruff checks the source. PyInstaller builds the application binary. [Inno Setup 6.7.3](https://github.com/jrsoftware/issrc/releases/tag/is-6_7_3) packages it with the license, notices and Windows uninstaller.

## Windows installer

The [Windows x64](https://github.com/Nagarjun04/Airdows/releases/download/v0.9.3/AirdowsSetup.exe) and [Windows 11 ARM64](https://github.com/Nagarjun04/Airdows/releases/download/v0.9.3/AirdowsSetup-arm64.exe) installers include native CPython, Tk, the matching PortAudio runtime, and FFmpeg 9.1 shared libraries built for audio. The build uses FFmpeg under LGPL-2.1-or-later. The FFmpeg, Zeroconf and pystray sources are included with the build scripts in the release.

- [Notices and license texts](https://github.com/Nagarjun04/Airdows/releases/download/v0.9.3/THIRD-PARTY-NOTICES.txt)
- [Corresponding build sources](https://github.com/Nagarjun04/Airdows/releases/download/v0.9.3/Airdows-0.9.3-build-sources.zip)
- [Rebuild or replace a library](../packaging/README.md)

Developer builds can include a different set of binaries. Check the notices and sources against the actual packages before redistributing a custom build.
