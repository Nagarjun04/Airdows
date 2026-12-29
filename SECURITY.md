# Security

## Report a vulnerability

Use [GitHub's private reporting form](https://github.com/Nagarjun04/Airdows/security/advisories/new). Include the affected version or commit, the Windows version, the impact, and the smallest safe reproduction you can provide. Please keep sensitive details out of public issues and pull requests.

## Network access

- Airdows listens on all IPv4 interfaces by default. The default control port is TCP 7000. Audio, events, and timing use additional TCP and UDP ports. Discovery uses local multicast DNS.
- The default receiver does not require a PIN. Use it only on trusted networks. Quit the app before joining a public network. Hiding the window keeps the receiver active.
- The Safari connectivity check is a plain HTTP reachability test on the control port. A successful check says nothing about who is allowed to play audio.
- The optional firewall action requests elevation. It creates or replaces the `Airdows-TCP` and `Airdows-UDP` rules for the local subnet on the Windows Private profile. The standalone build scopes the rules to its executable. When running from Python, the rules can apply to other programs using the same interpreter. See [the exact rule definitions](src/airdows/windows/firewall.py).

## Optional controls

Open **EQ & more settings → Access**. Admission changes disconnect active senders.

- **Ask before playback** holds new playback setup for approval. Requests expire after 18 seconds. The address is for recognition only. **Trust device** appears only after a PIN-protected session verifies a paired controller key. Some senders only support one-time approval. Changing PIN settings clears pairings. Classic Lossless is unavailable with PIN protection.
- **Trust current network** saves a fingerprint of the active Windows network profile. Enable **Receive only on trusted networks** to enforce the list. Unknown profiles are blocked. Network or lock changes can take several seconds to detect. Keep Windows Firewall enabled and use trusted networks. Control socket binding is unchanged.
- **Stop receiving when Windows locks** checks the current Windows session, stops advertising and drops playback. The phone may need to reselect the speaker after unlocking.
- **Private listening** clears the Windows media session and suppresses new notifications and tray track details. It keeps the local player visible when opened. It cannot erase older Windows notifications.
- **Reference** opts into a read-only HTTP timing response on the existing control port for directly connected private IPv4 peers, even with PIN protection. It exposes an estimated delay and a hash of the active timeline ID. **Follow** queries only the configured private peer. These timing reports are unauthenticated. Use Independent on networks where another device could interfere with sync.
- The optional update checker requests GitHub release metadata over HTTPS using the Windows client. It sends no device settings or track data. Automatic checks and downloads are separate opt-in settings. Setup downloads use Windows HTTPS with a GitHub host allowlist, version and size checks, and SHA-256 verification against the asset digest and release checksums. Both hashes come from the same repository. A compromised publisher account could change both. Installation requires local confirmation and a fresh hash check before opening Setup. Rolling back can reintroduce older bugs. Repository, donation and release buttons open fixed URLs in your browser.

## Protect your data

From 0.9.1, Windows builds use the [Windows Data Protection API](https://learn.microsoft.com/en-us/windows/win32/api/dpapi/nf-dpapi-cryptprotectdata) under the current user to protect the private receiver identity, PIN, controller keys, trusted lists and admission settings. Migration happens on the first successful save, normally at launch. Speaker names, device preferences and room details remain readable. Keep the file private. This protection cannot stop a program running as the same user or someone replacing the settings file. Non-Windows source runs use plain JSON.

If protected settings cannot be read or saved at startup, Airdows stops before listening. Use the same Windows account and check file access. Keep a private backup before changing machines. A fresh identity requires pairing again.

**Rollback to 0.9.0 or earlier** requires the old plain-text format. Use Settings → Updates in the installed app. Conversion happens only after a local confirmation and installer verification. If Setup fails to open, Airdows attempts to restore protection. If you cancel an already opened wizard, run 0.9.1 or later again to protect the settings. Older releases cannot open the protected file directly.

The Windows media session makes the current title, artist, album and thumbnail available to Windows media controls, including system surfaces outside the tray window. While **Sync iPhone with Windows volume** is enabled, the connected audio sender can change the Windows volume of the active output for all apps. Disable it to keep phone volume changes local to Airdows. Only use Airdows on a trusted network.

Sender switching is off by default. An incoming stream must pass the configured access checks and receive local confirmation to replace an active stream, even for remembered devices. A displayed device name is supplied by the sender.

Airdows displays sender artwork from memory. It does not fetch cover URLs or save cover files. The mini player sends AirPlay 2 commands over the audio session's event channel. For classic senders, a button press can resolve a local DACP service and send an HTTP control request to that sender's address. Use classic mode only on a trusted local network.

`%APPDATA%\Airdows\config.json` contains the receiver's private identity and pairing data. Never upload it. The speaker name may include the computer name and is visible on the network. You can change it with **Rename**.

Logs in `%APPDATA%\Airdows\airdows.log` may identify devices and network addresses. Share only the few relevant lines after redacting names, addresses, and identifiers. Check screenshots for the same details. Avoid sharing raw packet captures, credentials, or audio.

## 0.9.1 release checks

- Access rules are checked again after waiting for an approval dialog. If saving a policy change fails, the previous policy remains in effect. [Regression tests](tests/test_settings_protection.py) exercise migration, failed saves, lock and network changes, concurrent writes and rollback.
- Setup downloads require a unique matching checksum entry and a matching asset digest. The updater rejects symbolic links and junctions at its cache, version and file paths. It rechecks size and digest before launch. The executable remains unsigned.
- The Windows connection check reads the active firewall policy and compares direction, profile, program, protocol and local subnet. It does not certify all firewall rules or end-to-end connectivity.
- [Loopback tests](tests/test_receiver.py) repeat setup, pause, teardown and discovery recovery. The [installer test](packaging/check_relaunch.py) checks protected settings, window behavior and a live local connection while reopening the app.

These are targeted engineering checks. They do not cover every device, native library, network or Windows configuration.

## 0.7.0 development review

The review covered the Windows receiver, settings storage, media display, request handling and the pinned Python packages used for Windows builds. The checks used local fixtures, loopback sessions and digital silence. The results do not establish the security of every network, native decoder, audio driver or third-party binary. The review did not include a penetration test or an independent cryptographic assessment.

| Area | Protection and verification |
| --- | --- |
| Incoming requests | The control parser checks header syntax and requires unambiguous body lengths and sequence headers. Response writes have a timeout. Tests cover split messages, ordinary pipelining and rejected headers. |
| Artwork and labels | The receiver limits retained covers to 5 MiB, bounds text before it reaches the desktop, and merges bursts of UI notifications. JPEG, PNG and WebP are the allowed cover formats. The Windows thumbnail is re-encoded without the sender's image profile. |
| Local privacy | Routine startup and connection messages omit speaker and sender names. Configuration object descriptions omit identity material, PINs and pairing entries. Each save uses a separate temporary file in the settings directory, with cleanup on failure. The saved JSON still contains sensitive data in plain text. |
| Windows controls | The panel displays network and PIN status. Unknown network profiles direct users to Windows settings. Tests cover stream ownership, Windows mute, simulated endpoint changes and hidden-window transitions. The standard receiver continues to allow connections without a PIN. |

### Dependency check

On 29 December 2026, [pip-audit](https://pypi.org/project/pip-audit/) 2.10.1 checked all 29 entries in [the Windows constraints file](packaging/constraints.txt). It reported one advisory for Pillow 13.0.0, [GHSA-rr9w-vmjp-9cg9](https://github.com/advisories/GHSA-rr9w-vmjp-9cg9). The advisory lists no fixed version at the time of review. Airdows does not use the affected ImageMath operations. The Windows build explicitly excludes both ImageMath modules and checks the packaged contents. A Python installation can still contain these modules. Keep monitoring Pillow for a patched version.

To repeat the dependency check in an environment with pip-audit installed, run the following from the repository root. The command checks the exact listed versions, excludes unlisted dependencies and keeps the advisory visible.

```powershell
pip-audit --strict --no-deps --disable-pip -r packaging/constraints.txt
```

Run `python -m pytest -q -m "not hardware"` in a development environment to repeat the automated regression checks. The [desktop review tests](tests/test_desktop_review.py) use temporary settings and simulated UI actions. The [playback tests](tests/test_windows_playback.py) use simulated endpoint volumes.
