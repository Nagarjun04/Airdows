# Contributing to Airdows

Airdows has one main goal. Pick a speaker in the iPhone AirPlay menu and hear audio through a Windows PC. Help us keep that path short.

## Ways to help

- [Report a bug](https://github.com/Nagarjun04/Airdows/issues/new?template=bug_report.yml). Tell us whether the speaker was missing, failed to connect, or connected without sound. Those symptoms point to different parts of the app.
- Test a headset, a USB audio interface, or a different iOS version. Include what worked as well as what failed.
- Improve the setup instructions, especially steps that were unclear on a fresh Windows install.
- [Discuss a feature](https://github.com/Nagarjun04/Airdows/issues/new?template=feature_request.yml) before starting a larger change.

Please follow the [community guidelines](CODE_OF_CONDUCT.md). Report vulnerabilities [privately](SECURITY.md).

## Set up the project

Fork the repository and clone your fork. Create a branch for your change. In PowerShell, open the repository root and run the following commands with 64-bit Python 3.13 and Tk installed. Python 3.12 is also supported.

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev,build]"
.\.venv\Scripts\python.exe -m airdows
```

Quit the tray app before starting a second receiver. To inspect audio devices, watch a connection, or preview firewall commands, use the console entry point. Starting the receiver saves any name, port, output and offset overrides to the current user's settings.

```powershell
.\.venv\Scripts\python.exe -m airdows --list-devices
.\.venv\Scripts\python.exe -m airdows --no-tray -v
.\.venv\Scripts\python.exe -m airdows --print-firewall
```

## Find your way around

| Area | Start here |
| --- | --- |
| Speaker discovery | [discovery.py](src/airdows/discovery.py) and [windows/bonjour.py](src/airdows/windows/bonjour.py) |
| Session control and packet delivery | [protocol/](src/airdows/protocol/) |
| Decoding, buffering, and playback | [audio/](src/airdows/audio/) and [app.py](src/airdows/app.py) |
| Tray, settings, and Windows integration | [windows/](src/airdows/windows/) and [config.py](src/airdows/config.py) |
| Independent sender tests | [test_sender.py](tests/test_sender.py) |

## Check a change

```powershell
.\.venv\Scripts\ruff.exe check src tests launcher.py
.\.venv\Scripts\ruff.exe format --check src tests launcher.py
.\.venv\Scripts\python.exe -m pytest -q
```

On machines without an audio endpoint, use `-m "not hardware"` with pytest. The [Windows workflow](.github/workflows/windows.yml) runs that suite on Python 3.12 and 3.13 and builds the standalone app on 3.13. The full suite also opens a real output with silence and checks that the tray worker can reopen it.

For playback changes, try connecting, pausing, resuming, disconnecting, and reconnecting from a phone. For packaging changes, quit any running copy from `dist`, run `.\build.ps1`, and launch `dist\Airdows.exe`.

## Update the website

GitHub Pages serves [the download page](https://nagarjun04.github.io/Airdows/) from [docs/](docs/) on main. Run `python -m http.server 8080 --bind 127.0.0.1 --directory docs` from the repository root and open [the local preview](http://127.0.0.1:8080/). The page uses plain HTML, CSS and JavaScript. Fonts and their license files live in `docs/assets`.

When publishing a new Windows build, update the release links, version, file sizes and SHA-256 hashes for both architectures in `docs/index.html`. The single download button uses the same two installer links that work without JavaScript.

With the local preview running, you can check automatic selection, manual changes and checksum matching in Edge. Install the optional test dependency with `python -m pip install playwright`, then run `python tests/check_download_page.py`. Pass a page URL as the first argument to test a deployment.

## Send a pull request

Keep each pull request focused. Describe the problem, your change, and the checks you ran. Include a regression test for a bug fix when possible. Use synthetic audio and fictional device names in tests. Keep personal logs, private keys, network captures, and media out of the repository.

Contribute only material you can share under the project's [MIT License](LICENSE). Credit upstream work and preserve applicable notices.
