# Dependencies and acknowledgments

The [MIT license](../LICENSE) covers the Airdows source. The Python package contains Airdows code and declares dependencies in [pyproject.toml](../pyproject.toml). Pip installs those libraries separately.

| Project | Role | License listed by the package used for 0.2.2 |
| --- | --- | --- |
| [PyAV](https://pypi.org/project/av/) | Decoding and resampling through FFmpeg | BSD-3-Clause |
| [cryptography](https://pypi.org/project/cryptography/) | Pairing and stream protection | Apache-2.0 or BSD-3-Clause |
| [ifaddr](https://pypi.org/project/ifaddr/) | Network interface lookup | MIT |
| [NumPy](https://pypi.org/project/numpy/) | Stereo sample processing | BSD-3-Clause and bundled component licenses |
| [Pillow](https://pypi.org/project/pillow/) | Tray artwork | MIT-CMU |
| [pylibairplay](https://github.com/feedthedogs/pylibairplay) | AirPlay protocol helpers | MIT |
| [pystray](https://pypi.org/project/pystray/) | Windows tray controls | LGPLv3 |
| [python-sounddevice](https://pypi.org/project/sounddevice/) | Audio output through PortAudio | MIT |
| [Zeroconf](https://pypi.org/project/zeroconf/) | DNS-SD records and built-in discovery | LGPL-2.1-or-later |

The app uses Windows APIs, Tk, and the installed Bonjour service when available. It does not bundle Apple's Bonjour installer. The test suite also uses [pyatv](https://github.com/postlund/pyatv) as an independent sender, srptools, pytest, and pytest-asyncio. Ruff checks the source. PyInstaller builds the standalone executable.

A standalone build includes a Python runtime and third-party binaries such as FFmpeg and PortAudio. Their contents and licenses can vary with the installed packages. Before redistributing such a build, review the licenses, notices, and source requirements for the exact versions included. This overview is not a complete set of binary distribution notices.
