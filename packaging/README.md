# Rebuild the Windows installer

The Windows installer includes a 64-bit application built with PyInstaller, a Python runtime, Tk, the Airdows app and its dependencies. Airdows uses FFmpeg under the GNU Lesser General Public License (LGPL) version 2.1 or later. It also uses the LGPL libraries Zeroconf and pystray. You can replace these libraries and rebuild the executable. No signing key or online activation is required.

## Build on GitHub

1. On your fork's main branch, run **Actions → Audio libraries → Run workflow**. The Ubuntu job compiles the seven shared FFmpeg libraries. The Windows job builds the PyAV wheel from source against that SDK.
2. Copy the numeric run ID from the completed run URL. Within five days, run **Standalone Windows build** with that ID. The workflow retrieves both artifacts, verifies the pinned Inno Setup 6.7.3 compiler and embeds `Airdows.exe` in `AirdowsSetup.exe`. A disposable Windows runner tests installation, reinstallation, shortcuts, Windows uninstall registration, startup with a system-only PATH and removal. It also launches the installed receiver in the tray and checks that reopening restores the same window and preserves a live AirPlay control connection.
3. Download the **Airdows-Windows-x64** artifact. Verify the ZIP digest from the workflow, then the file hashes in `SHA256SUMS-Windows.txt`. Only Setup, the notices, sources and checksums are exported. Test the installer on a Windows PC. Both build workflows use read-only repository access.
4. Tag the exact build commit, create a draft release for that tag and run **Publish verified Windows files** on main. Supply the standalone build run ID, the release tag and the SHA-256 of the artifact ZIP. This workflow has write access. It checks the build provenance and tag, refuses to overwrite mismatched files, publishes a staged draft as latest and downloads the public files to verify their contents.

## Signing

The public workflow builds an unsigned installer. For a signed local distribution, install the trusted code-signing identity in the Windows current user certificate store, put the Windows SDK's `signtool.exe` on PATH, and set `AIRDOWS_SIGN_THUMBPRINT` to the certificate's 40-character thumbprint. Keep the private key out of the repository. The build signs the installed app, embedded uninstaller and setup program with SHA-256 and a timestamp, then checks the app and installer signatures before computing checksums. A requested signing failure stops the build.

An approved cloud signing service would need its own authentication and release workflow. The [SignPath Foundation](https://signpath.org/) offers signing for eligible open-source projects. A valid signature identifies the publisher. [Microsoft SmartScreen](https://learn.microsoft.com/en-us/windows/apps/package-and-deploy/smartscreen-reputation) also considers file reputation.

## Build locally or substitute a library

Use the Airdows source directory in the release build-sources ZIP or a clean checkout of the packaging commit. The ZIP also contains `upstream/` with unmodified source archives for FFmpeg, PyAV, pystray and Zeroconf. The empty changes.diff records that there are no FFmpeg patches. The complete FFmpeg configuration is in `packaging/ffmpeg.sh`.

1. On Ubuntu 24.04 install `gcc-mingw-w64-x86-64-win32`, `nasm`, `make`, `curl`, and `xz-utils`. From the repository root, run `bash packaging/ffmpeg.sh`. To use your own FFmpeg source, substitute the download and checksum lines with your archive and its hash. Keep the same ABI and shared library names.
2. Copy `build/media` to the same path in a fresh Git checkout on Windows x64. Use CPython 3.13 with Tk, Visual Studio C++ Build Tools, the Windows SDK, Git and PowerShell 7. Run `.\packaging\pyav.ps1` from a disposable Python environment. This builds and tests the bindings. If substituting PyAV, change the archive URL and checksum or use a local source archive.
3. Install [Inno Setup 6.7.3](https://github.com/jrsoftware/issrc/releases/tag/is-6_7_3) and add `ISCC.exe` to PATH or set `$env:ISCC` to its full path. Run `.\packaging\windows.ps1` from the repository root. The script creates a new `.venv`. To substitute a Python library such as pystray or Zeroconf, install your own wheel in that environment before `distribution.py prepare`, update the matching version constraint, and include its source in the archive. To replace an ABI-compatible FFmpeg DLL, copy it to `build/media/sdk/bin` before packaging.
4. Keep the Git tree current with your changes. The source bundle uses `git archive HEAD`. If starting with extracted source, initialize a local repository and commit the source first. Check `dist` for the installer, notices, source bundle and checksums.

The regular `build.ps1` developer build uses the FFmpeg libraries provided by the installed PyAV package. Its contents can differ from the public download.
