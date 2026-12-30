<img src="docs/airdows.png" width="76" height="76" align="right" alt="Airdows tray icon">

# Airdows

[Airdows](https://nagarjun04.github.io/Airdows/) is a free, open-source AirPlay receiver for Windows. Stream music and podcasts from your iPhone over Wi-Fi to your PC’s speakers or headphones. Airdows runs in the system tray and receives audio only.

[![Windows tests](https://github.com/Nagarjun04/Airdows/actions/workflows/windows.yml/badge.svg)](https://github.com/Nagarjun04/Airdows/actions/workflows/windows.yml)
[![License MIT](https://img.shields.io/badge/license-MIT-006b51)](LICENSE)
[![Buy Me a Coffee](https://img.shields.io/badge/Buy_Me_a_Coffee-FFDD00?logo=buymeacoffee&logoColor=000000)](https://buymeacoffee.com/nagarjun4)

**[Windows x64 Setup](https://github.com/Nagarjun04/Airdows/releases/latest/download/AirdowsSetup.exe)** · **[Windows ARM64 Setup](https://github.com/Nagarjun04/Airdows/releases/latest/download/AirdowsSetup-arm64.exe)** · [Airdows for Windows](https://nagarjun04.github.io/Airdows/) · [Release notes](https://github.com/Nagarjun04/Airdows/releases/latest) · [Troubleshooting](#troubleshooting) · [Contribute](CONTRIBUTING.md)

## Airdows 0.9.4

The in-app updater chooses the installer for your PC. On Windows 11 Arm, including Snapdragon laptops, it offers **ARM64** even if you installed the x64 app. On Windows 10 and 11 on Intel and AMD, it offers **x64**. Setup includes Python and the audio libraries, adds a Start menu shortcut and registers Airdows with Installed apps.

The player keeps its windowed layout. Drag the edges to resize, minimize it, or use the tray for quick controls. Click the stream badge to see the audio path. **About → GitHub repository** opens this project.

Windows protects your receiver identity, PIN and pairing records under your sign-in account when Airdows first saves its settings. Keep using the same Windows account after upgrading. See [settings and rollback](SECURITY.md#protect-your-data) before installing an older release.

The slider and mute button on the player adjust Airdows alone. Phone volume sync in shared mode still controls the Windows output.

For quiet streams, open **EQ & more settings → Sound** to check the Windows mixer level. Open **Studio** to try automatic level matching or compare your tuning with the original at a similar volume. The new sound effects are off by default.

<img src="docs/preview/idle.png" width="36%" alt="Speaker and connection instructions"> <img src="docs/preview/playing.png" width="36%" alt="Sample track with artwork, transport controls and stream quality">

These screenshots use sample data. Open Settings with the sliders button or press **Ctrl + ,**. Press **Esc** to go back, then **Esc** again to hide the window. See the [security review](SECURITY.md#091-release-checks) for the checks and remaining risks.

### More settings

<img src="docs/preview/settings.png" width="48%" alt="General settings for playback, startup and networking"> <img src="docs/preview/studio.png" width="48%" alt="Listening studio and output profile settings">

Choose **EQ & more settings** on the main window, press **Ctrl + E** or right-click the tray icon. For a floating player, use the window icon beside Settings, then choose **Pin** to keep it on top. The compact player has its own **EQ** shortcut.

| Page | What you can do |
| --- | --- |
| Sound | Adjust the ten-band equalizer, choose a preset or compare with EQ bypassed. Adaptive adds buffering after underruns. Low latency reduces local prebuffering to 55 ms when the sender supplies no usable clock. |
| Studio | Add up to six parametric EQ bands, try dynamic bass or headphone crossfeed, and save EQ and effects for the current output. |
| Signal | See the incoming codec and bitrate, Windows PCM format, processing and selected device. |
| Rooms | Use **Calibrate sync** to adjust one PC against another. Save profiles with your output, level, extra delay, stereo channel and clock role. See [two-PC setup](#using-two-pcs). |
| Player | Choose a theme and speaker icon, favourite outputs or enable track notifications and a draggable desktop widget. Headphone following recognizes common headphone names when Windows changes its default output. Some newly attached devices require reopening Airdows. |
| Access | Approve playback, require a PIN with compatible senders, trust Windows networks, stop receiving on lock or approve switching to a second sender. Private listening hides tracks from Windows media controls, tray labels and new notifications. |
| Live | See output mode, resampling, buffer depth, driver latency, underruns, clock error, UDP sequence gaps and reference round trip. Enable the spectrum or export a JSON report without track or device names. |
| Windows | Assign system-wide shortcuts, set a sleep timer for the connected sender, disconnect after inactivity or follow the Windows default output. Mica and Acrylic frame effects depend on Windows settings and version. |
| Updates | Check for new releases or download an earlier installer. Automatic checks and downloads are opt-in. |
| About | Open the [Airdows repository](https://github.com/Nagarjun04/Airdows) or [Buy Me a Coffee](https://buymeacoffee.com/nagarjun4). Installation stays manual. |

### Tuning the sound

<img src="docs/preview/equalizer.png" width="600" alt="Sound settings with the Laptop curve, preamp and EQ bypass controls">

Start at a comfortable volume. Choose **Laptop** for more emphasis around 125–250 Hz and clearer vocals, or try **Bass Boost** with headphones or larger speakers. **Bypass EQ** lets you compare the original sound without losing your curve. **Flat** resets all bands and preamp gain to zero. Double-click a band to reset it or use the up and down arrow keys for 1 dB adjustments.

**Studio → Original** bypasses EQ, boost and listening effects. Volume, channel selection, clock correction, rate conversion and peak protection still apply. The comparison menu alternates between original and processed sound with the louder side attenuated. Turning comparison off restores your normal levels.

Automatic level matching estimates stereo power over time, ignores silence and adjusts gain between −9 and +6 dB. Dynamic bass adds low frequencies at quieter levels. Crossfeed blends a small, delayed portion of the opposite channel for headphones. These effects change playback sound. They cannot recover detail lost before the audio reached Airdows.

### When streaming sounds quieter than Windows

1. During shared playback, open **EQ & more settings → Sound**. The mixer button shows the Windows per-app level for the active Airdows session when available. Open it to compare Airdows with your Windows player on the same output. Check **Rooms → Speaker level** for any additional attenuation.
2. If the incoming music is still quiet, start at a low listening volume and choose **Quiet audio boost → +3 dB**. Try **+6 dB** if needed. The setting also offers +9 and +12 dB. Gain rises gradually, and peak protection can reduce it on loud passages.
3. Choose **Off** for the original level. Boost is off by default, is saved separately and works with EQ bypassed. It changes only Airdows playback. It does not change the Windows mixer, raise the received bitrate or recover lost source detail.

### Peak protection

EQ changes crossfade over 25 ms at playback, including for audio that is already buffered. A stereo peak limiter uses up to 4 ms of queued audio to prevent digital sample overload after EQ and app volume. With Quiet audio boost enabled, peak protection runs before the speaker and phone volume controls so their attenuation is preserved. It also estimates peaks between samples at four times the playback rate for AAC, Opus, resampled audio and EQ. Flat native-rate lossless playback with boost off bypasses that extra processing. When it engages, Sound shows the gain reduction. If it engages frequently, lower **Preamp** or reduce the boosts. Preamp and EQ affect only Airdows. Older curves keep their saved values and may appear as Custom.

The [signal tests](tests/test_output_sound.py) measure the delivered frequency response, stereo balance, clipping protection and rate conversion with synthetic audio. EQ changes the tonal balance. It cannot restore information lost in an AAC stream.

### Playback options

The timeline requires sender duration information. Experimental seek is enabled when a compatible remote explicitly offers it. Click the bar or use arrow keys to skip ten seconds. If it does not respond, seek on the phone.

**WASAPI exclusive** tries the incoming rate on the next output open. It looks for native 32-bit float, 32-bit integer or packed 24-bit PCM first, then tries driver conversion and falls back to shared playback if unavailable. Native 24-bit output preserves exact 16- and 24-bit samples at unity gain and dithers fractional results after processing. Exclusive playback can prevent other apps using the device and uses Airdows software volume. Start with a low **Speaker level**. **Phone volume limit** caps new phone volume commands. The current Windows volume and manual changes in Windows are unaffected.

## Install on Windows

1. Open **Settings → System → About → System type** in Windows and choose the matching installer.

   | System type | Windows | Installer |
   | --- | --- | --- |
   | x64-based processor (Intel or AMD) | 10 or 11 | [AirdowsSetup.exe](https://github.com/Nagarjun04/Airdows/releases/latest/download/AirdowsSetup.exe) |
   | ARM-based processor (for example, Snapdragon) | 11 | [AirdowsSetup-arm64.exe](https://github.com/Nagarjun04/Airdows/releases/latest/download/AirdowsSetup-arm64.exe) |

2. If Airdows is already running, choose **Quit** from the tray. Open the downloaded installer, follow the wizard and choose **Install**. Setup shows progress and adds Airdows to your Start menu. The desktop shortcut is optional.
3. Launch Airdows and wait for **Ready**. To uninstall, quit Airdows and choose **Airdows → Uninstall** in **Settings → Apps → Installed apps** or **Control Panel → Programs and Features**.

Setup installs for your Windows account. Uninstall leaves speaker preferences, pairing data and logs in `%APPDATA%\Airdows`. It removes the installed app’s sign-in entry. Firewall rules you approved separately may remain.

If you used an earlier copy that ran directly from a folder, disable its automatic startup and quit it before installing. Launch Airdows from Start and re-enable startup there if desired. Setup keeps your existing settings.

**Switching from x64 to ARM64** on a Windows 11 Arm PC? Starting with 0.9.4, open **Settings → Updates → Check now**. Choose **Download ARM64** even if the version number is unchanged. After the native app is installed, the switch is no longer offered. Both installers use the same app directory and settings under your Windows account.

Versions through 0.9.3 still download the installer for the running app. You can install [ARM64 Setup](https://github.com/Nagarjun04/Airdows/releases/latest/download/AirdowsSetup-arm64.exe) directly, or update the x64 app and then check again. Rollback also selects a matching installer for the PC. The first ARM64 release was 0.9.3.

Under **Settings → Updates**, choose **Check now** and then **Download x64** or **Download ARM64** when available. For rollback, choose **Download previous version**. Airdows checks Setup against both the GitHub asset digest and the published checksum. Choose **Install verified … Setup** and confirm to close Airdows and open the wizard. Earlier releases cannot read the protected settings. Rolling back to 0.9.0 or earlier through the app requires explicit confirmation to convert credentials back to plain text.

Both installers are **unsigned**. Windows may display a publisher or SmartScreen warning. Run `Get-FileHash .\AirdowsSetup.exe -Algorithm SHA256` for x64 or `Get-FileHash .\AirdowsSetup-arm64.exe -Algorithm SHA256` for ARM64. Compare the result with the matching filename in [SHA256SUMS-Windows.txt](https://github.com/Nagarjun04/Airdows/releases/latest/download/SHA256SUMS-Windows.txt). The checksum verifies the file matches this release. It cannot verify a publisher identity.

<details>
<summary>Optional installation with Python</summary>

Use 64-bit [Python 3.13 or 3.12](https://www.python.org/downloads/windows/) with Tk and the Python launcher.

Open PowerShell and run these commands with Python 3.13. If you have Python 3.12, change `-3.13` to `-3.12`.

```powershell
$app = "$env:LOCALAPPDATA\Airdows"
py -3.13 -m venv "$app"
& "$app\Scripts\python.exe" -m pip install "https://github.com/Nagarjun04/Airdows/releases/download/v0.9.4/airdows-0.9.4-py3-none-any.whl"
& "$app\Scripts\airdows.exe"
```

To open it again, press **Win + R** and enter `%LOCALAPPDATA%\Airdows\Scripts\airdows.exe`. You can pin this launcher to Start. Leave its folder in place.

</details>

## Connect an iPhone

See [how to stream iPhone audio to a Windows PC](https://nagarjun04.github.io/Airdows/iphone-audio-to-windows/) for setup and connection checks. For codec and volume settings, see [Apple Music on Windows with AirPlay](https://nagarjun04.github.io/Airdows/apple-music-airplay-windows/).

1. Join the same trusted Wi-Fi network on both devices. Start Airdows and wait for **Ready**. Use **Rename speaker** in the tray menu to give the speaker a name like *Desk*.
2. Play audio in Spotify, Apple Music, Podcasts, or another app. Open **Control Center**, press and hold **Now Playing**, tap **AirPlay**, and select your speaker. In Spotify, use the iPhone’s AirPlay picker even if the speaker is missing from the Spotify Connect list.
3. Select **Output** in Airdows to choose speakers or headphones. Use **Hide to tray** to keep listening. Closing the window also leaves the receiver running. Choose **Quit** to disconnect.

After sleep or a Wi-Fi change, Airdows refreshes discovery. If the phone ended the session, select the speaker again. **Live → Connection check** shows the receiver address, timing and whether the private firewall rules match the running program and local subnet. In **Access**, enable **Allow requests to switch senders** to get a local confirmation before replacing a stream. Only one sender can play at a time.

Open Airdows from Start or your desktop shortcut at any time. If it’s already in the tray, the same window reopens while your stream continues. **Quit** stops the receiver.

For automatic startup, enable **Start with Windows** in the tray menu. Airdows will start hidden when you sign in to Windows. You can also change this in the app under **Settings**.

> [!IMPORTANT]
> Airdows accepts audio without a PIN by default. Anyone who can reach the receiver may be able to play audio. Use a trusted network and avoid exposing the app to the internet. See [Security](SECURITY.md) for the network and privacy details.

## What works

- One audio sender at a time, with track and artist information when available.
- Discovery through Apple Bonjour if installed, with a built-in Zeroconf fallback.
- Buffered AAC and real-time ALAC playback tested over Wi-Fi from an iPhone on v0.2.2. Automated tests also cover PCM, classic RAOP, pause, track changes, and reconnects.
- Windows audio through WASAPI, with DirectSound and MME fallback where available.
- Higher-quality sample rate conversion when Windows and the sender use different rates, smooth volume changes and additional buffering for brief Wi-Fi delays.

This project focuses on audio. Video, screen mirroring and Spotify Connect are outside its scope. Some protected content, older encrypted streams and seek behavior may be unsupported.

## Mini player

Start a track on your iPhone, select Airdows in AirPlay and open the tray window. **Previous**, **Play/Pause** and **Next** send commands to the connected player. Use the iPhone if the app limits skips or omits remote controls. The player shows the title, artist and square album cover when available. A record icon appears when the sender omits cover art.

On Windows 11, press **Win + A** during playback to find the Airdows media card in Quick Settings. It shows the track and cover when available and sends supported playback commands back to the phone. You can also use your keyboard's media keys. Windows chooses which session is in focus when several apps play audio. The Airdows window stays hidden when you start a stream from the tray.

## Volume control

**Sync iPhone volume** in Settings links the phone to the Windows master slider for the output Airdows is playing through. This setting is on by default in the tray app. Adjusting the phone during playback changes the level for **all apps using that output**. Check the volume before listening on headphones. Windows mute remains separate.

Airdows reports the Windows level at connection and when the phone asks for it. A Windows-side change might only appear on the phone when it asks again or reconnects. The separate Windows per-app mixer can still reduce Airdows playback. Turn off the switch to control Airdows alone. If the output is unavailable or ambiguous, the panel shows **App only** and uses software volume.

## Audio quality

To try another **Audio mode**, switch to **iPhone Speaker**, choose a mode in Airdows, then reconnect. The choice is saved on this PC.

| Mode | What the receiver offers |
| --- | --- |
| **Automatic** (default) | AirPlay 2 with AAC and ALAC, plus classic playback. Recommended for regular Wi-Fi and multiple speakers. |
| **Prefer Lossless** | Requests ALAC by advertising only ALAC formats. If the sender still sends AAC, Airdows plays it and shows **Lossy**. |
| **Classic Lossless** | Advertises only a classic RAOP speaker requesting stereo ALAC at 16-bit/44.1 kHz. For one speaker, without AirPlay 2 multi-room sync. Unavailable if a PIN is required or RAOP is disabled. |

Both lossless modes are experimental. Some iPhones or apps may refuse to connect. Return to **Automatic** and reselect the speaker if needed.

During playback, **Lossless** identifies ALAC or PCM on the AirPlay connection. **Lossy** identifies AAC or Opus. The label follows the audio reaching playback, even when a sender changes formats between songs. Click the badge to open **Signal**. Choose **Audio details** for an explanation and a shortcut to Windows Sound settings.

- **AirPlay input** shows the AirPlay codec, sample rate and audio payload in kbps. Airdows measures compressed audio over about one second of music, excluding packet headers and network overhead. PCM uses its fixed bitrate. The bit depth is shown for PCM and Apple Lossless (ALAC).
- **Windows output** shows the stereo PCM that Airdows sends to Windows. At 48 kHz this is 3,072 kbps for shared 32-bit float or 2,304 kbps for native packed 24-bit playback. This number describes the app’s output buffer. It cannot tell you the bitrate of the original recording or what a Bluetooth device receives.
- Check **Audio details** to see when Windows uses the same sample rate as the incoming audio. Airdows converts only when needed and keeps the output device open across buffered AAC and ALAC changes.

Automatic advertises stereo ALAC at 16 or 24 bits and 44.1 or 48 kHz, alongside buffered AAC stereo. The [playback tests](tests/test_playback_fidelity.py) check all four ALAC combinations, AAC decoding and native PCM packing. The sender chooses what to transmit. For Apple Music, turn on [Lossless Audio](https://support.apple.com/en-us/118295) on your iPhone and choose Lossless for Wi-Fi streaming. Reconnect to Airdows and check **AirPlay input**. A lossless AirPlay connection can still carry a song that was compressed earlier. Volume, timing corrections and Windows processing can also change samples.

For **Dolby Atmos**, open **Audio details** to see which spatial sound modes Windows reports for your output and which one is active. Choose **Open Sound settings**, select the device, and check [Spatial sound](https://support.microsoft.com/en-us/windows/hardware/drivers/how-to-turn-on-spatial-sound-in-windows). Dolby Access may be required. Airdows delivers stereo to Windows. It does not decode or pass through native Atmos objects or turn a stereo song into an Atmos mix.

## Playing on two PCs

**iPhone Personal Hotspot** uses NTP timing automatically. Every five seconds, Airdows checks whether the active Windows Wi-Fi route uses gateway `172.20.10.1` and subnet `172.20.10.0/28`. It does not read your Wi-Fi name. A network with the same settings can also match. On regular Wi-Fi, Airdows makes PTP available again for multi-speaker sync when its ports are free. If playback stops during a network change, select the speaker again in AirPlay.

The panel shows **Hotspot · NTP** on a matching hotspot. If you previously set `enable_ptp` to `false` in `config.json`, that keeps NTP on all networks. Set it to `true` with Airdows closed to restore automatic switching.

Install the same version on both PCs, give them different speaker names and start with **Sync offset** at **0 ms** on both. When your iPhone lets you select both receivers, use the same AirPlay session. **Sender clock active** means Airdows is scheduling playback from the sender’s timing information and compensating for the audio driver’s reported delay. If a matching clock is unavailable, playback uses local buffering.

If you hear an echo, open **Sync offset** on the PC you hear **first**. Increase it by 5 ms at a time, then fine-tune in 1 ms steps. Leave the slower PC at 0 ms. Try built-in or wired speakers while testing. Two-PC sync is experimental and has been tested with simulated clocks. Wireless speakers, different drivers and Wi-Fi conditions can still introduce delay.

### Using two PCs

For a stereo pair, choose **Left** on one PC and **Right** on the other under **EQ & more settings → Rooms**. Each PC plays its assigned channel through both of its output channels. Select **Stereo** on both for whole-room playback.

**Independent** is the default. For experimental alignment on a trusted private subnet, choose **Reference** on one PC and **Follow** on the other. Enter the reference IP shown on the first PC. Use the same control port on both. Select both speakers on the iPhone. Airdows cannot create the group for the sender. Follow monitors network round trip and tracks the reference's estimated presentation offset while both PCs share a PTP clock. The adjustment is bounded to −10 through +250 ms. It cannot measure acoustic delay. Start with zero extra delay on the reference and adjust the follower if needed. Return to Independent for separate manual offsets.

## Troubleshooting

| Symptom | What to try |
| --- | --- |
| Speaker missing | Check **Ready**, then open the full **Test in iPhone Safari** address displayed by Airdows. If it says *Airdows is reachable*, the control port works. Choose **Refresh discovery** in the tray and reopen the [AirPlay picker](https://support.apple.com/en-ie/105068). |
| Safari cannot reach the PC | Check for guest Wi-Fi isolation, a VPN, or a firewall blocking the app. Review the [Windows network profile](https://support.microsoft.com/en-us/windows/experience/connectivity-networking/essential-network-settings-and-tasks-in-windows). Keep public networks marked Public. |
| Unable to connect after restarting | Open Airdows, wait for **Ready**, check **Output**, then select the speaker again. The iPhone may still list a speaker after the receiver closes. |
| Connected but silent | Check **Output**, the Windows volume mixer, and iPhone volume. Try a voice memo. If only one app fails, include its name in your report. |

On a trusted Private network, **Allow on private Wi-Fi** requests Windows administrator approval for local firewall rules. This is optional. The [security guide](SECURITY.md) explains how the rules differ between Python and standalone builds.

Still stuck? [Open a bug report](https://github.com/Nagarjun04/Airdows/issues/new?template=bug_report.yml) with your Windows and iOS versions and the steps you tried. Remove names, addresses, and identifiers from any log excerpts. Keep `config.json` private.

## Build a standalone executable

Download and extract the [source archive](https://github.com/Nagarjun04/Airdows/archive/refs/tags/v0.9.4.zip) or clone the repository. Open PowerShell in the folder containing `pyproject.toml`.

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[build]"
.\build.ps1
```

The unsigned developer build is in `dist\Airdows.exe`. You can run it without Python. Quit any running copy before replacing it. The public download uses a smaller, audio-only FFmpeg build. Follow the [release build guide](packaging/README.md) to reproduce that version or [CONTRIBUTING.md](CONTRIBUTING.md) to run the tests.

## Contribute

Reports from different Windows audio devices and iOS versions are especially useful. You can also improve the setup guide, add a regression test, or [propose a feature](https://github.com/Nagarjun04/Airdows/issues/new?template=feature_request.yml). See the [contributor guide](CONTRIBUTING.md) and [community guidelines](CODE_OF_CONDUCT.md).

## License and credits

Airdows is free and open source under the [MIT License](LICENSE). Thanks to the projects behind [PyAV](https://pyav.org/), [python-sounddevice](https://python-sounddevice.readthedocs.io/), [Zeroconf](https://github.com/python-zeroconf/python-zeroconf), [pylibairplay](https://github.com/feedthedogs/pylibairplay), and [pyatv](https://github.com/postlund/pyatv). [Dependency notes](docs/dependencies.md) cover the other libraries and their licenses.

The Windows executable uses FFmpeg under the LGPL v2.1 or later. The [release assets](https://github.com/Nagarjun04/Airdows/releases/latest) include the matching build sources and [third-party notices](https://github.com/Nagarjun04/Airdows/releases/latest/download/THIRD-PARTY-NOTICES.txt).

Airdows is an independent project. AirPlay is a trademark of Apple Inc. Apple and Spotify do not sponsor or endorse this project.
