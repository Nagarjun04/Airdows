# Security

## Report a vulnerability

Use [GitHub's private reporting form](https://github.com/Nagarjun04/Airdows/security/advisories/new). Include the affected version or commit, the Windows version, the impact, and the smallest safe reproduction you can provide. Please keep sensitive details out of public issues and pull requests.

## Network access

- Airdows listens on all IPv4 interfaces by default. The default control port is TCP 7000. Audio, events, and timing use additional TCP and UDP ports. Discovery uses local multicast DNS.
- The default receiver does not require a PIN. Use it only on trusted networks. Quit the app before joining a public network. Hiding the window keeps the receiver active.
- The Safari connectivity check is a plain HTTP reachability test on the control port. A successful check says nothing about who is allowed to play audio.
- The optional firewall action requests elevation. It creates or replaces the `Airdows-TCP` and `Airdows-UDP` rules for the local subnet on the Windows Private profile. The standalone build scopes the rules to its executable. When running from Python, the rules can apply to other programs using the same interpreter. See [the exact rule definitions](src/airdows/windows/firewall.py).

## Protect your data

The Windows media session makes the current title, artist, album and thumbnail available to Windows media controls, including system surfaces outside the tray window. While **Sync iPhone with Windows volume** is enabled, the connected audio sender can change the Windows volume of the active output for all apps. Disable it to keep phone volume changes local to Airdows. Only use Airdows on a trusted network.

Airdows displays sender artwork from memory. It does not fetch cover URLs or save cover files. The mini player sends AirPlay 2 commands over the audio session's event channel. For classic senders, a button press can resolve a local DACP service and send an HTTP control request to that sender's address. Use classic mode only on a trusted local network.

`%APPDATA%\Airdows\config.json` contains the receiver's private identity and pairing data. Never upload it. The speaker name may include the computer name and is visible on the network. You can change it with **Rename**.

Logs in `%APPDATA%\Airdows\airdows.log` may identify devices and network addresses. Share only the few relevant lines after redacting names, addresses, and identifiers. Check screenshots for the same details. Avoid sharing raw packet captures, credentials, or audio.
