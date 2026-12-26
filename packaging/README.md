# Rebuild the standalone Windows download

The public build is a 64-bit PyInstaller executable with a Python runtime, Tk, the Airdows app and its dependencies. Airdows uses FFmpeg under the GNU Lesser General Public License (LGPL) version 2.1 or later. It also uses the LGPL libraries Zeroconf and pystray. You can replace these libraries and rebuild the executable. No signing key or online activation is required.

## Build on GitHub

1. On your fork's main branch, run **Actions → Audio libraries → Run workflow**. The Ubuntu job compiles the seven shared FFmpeg libraries. The Windows job builds the PyAV wheel from source against that SDK.
2. Copy the numeric run ID from the completed run URL. Within five days, run **Standalone Windows build** with that ID. The workflow retrieves the two artifacts from the same repository, creates the executable, checks the audio pipeline and tests startup with a system-only PATH.
3. Download the **Airdows-Windows-x64** artifact. Verify the ZIP digest from the workflow, then the file hashes in `SHA256SUMS-Windows.txt`. Test the executable on a Windows PC. Both build workflows use read-only repository access.
4. To add the verified files to an existing public release, run **Publish verified Windows files** on main. Supply the standalone build run ID, the release tag, and the SHA-256 of the artifact ZIP. This separate workflow has write access. It checks the build provenance, refuses to overwrite mismatched files, and downloads the public assets again to verify their contents.

## Build locally or substitute a library

Use the Airdows source directory in the release build-sources ZIP or a clean checkout of the packaging commit. The ZIP also contains `upstream/` with unmodified source archives for FFmpeg, PyAV, pystray and Zeroconf. The empty changes.diff records that there are no FFmpeg patches. The complete FFmpeg configuration is in `packaging/ffmpeg.sh`.

1. On Ubuntu 24.04 install `gcc-mingw-w64-x86-64-win32`, `nasm`, `make`, `curl`, and `xz-utils`. From the repository root, run `bash packaging/ffmpeg.sh`. To use your own FFmpeg source, substitute the download and checksum lines with your archive and its hash. Keep the same ABI and shared library names.
2. Copy `build/media` to the same path in a fresh Git checkout on Windows x64. Use CPython 3.13 with Tk, Visual Studio C++ Build Tools, the Windows SDK, Git and PowerShell 7. Run `.\packaging\pyav.ps1` from a disposable Python environment. This builds and tests the bindings. If substituting PyAV, change the archive URL and checksum or use a local source archive.
3. From the repository root run `.\packaging\windows.ps1`. The script creates a new `.venv`. To substitute a Python library such as pystray or Zeroconf, install your own wheel in that environment before `distribution.py prepare`, update the matching version constraint, and include its source in the archive. To replace an ABI-compatible FFmpeg DLL, copy it to `build/media/sdk/bin` before packaging.
4. Keep the Git tree current with your changes. The source bundle uses `git archive HEAD`. If starting with extracted source, initialize a local repository and commit the source first. Check `dist` for the executable, notices, source bundle and checksums.

The regular `build.ps1` developer build uses the FFmpeg libraries provided by the installed PyAV package. Its contents can differ from the public download.
