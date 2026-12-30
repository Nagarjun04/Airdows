"""Collect the Windows release's notices, rebuild inputs and checksums."""

import hashlib
import importlib.metadata as md
import subprocess
import sys
import sysconfig
import tomllib
import urllib.request
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

ROOT = Path(__file__).resolve().parents[1]
MEDIA = ROOT / "build/media"
DIST = ROOT / "dist"
VERSION = tomllib.loads((ROOT / "pyproject.toml").read_text("utf-8"))["project"]["version"]
ARM64 = sysconfig.get_platform() == "win-arm64"
SETUP = "AirdowsSetup-arm64.exe" if ARM64 else "AirdowsSetup.exe"
NOTICES = DIST / "THIRD-PARTY-NOTICES.txt"
SOURCES = DIST / f"Airdows-{VERSION}-build-sources.zip"

# Libraries outside the Python package metadata.
FILES = {
    "pywinrt.txt": (
        "https://raw.githubusercontent.com/pywinrt/pywinrt/wheels/v3.2.1/LICENSE",
        "6e898069e8b3c6d8d23dc70ac7067cc2b7c9db14c36df873026758db82c0891d",
    ),
    "portaudio.txt": (
        "https://raw.githubusercontent.com/PortAudio/portaudio/v19.7.0/LICENSE.txt",
        "ec52a1952d701f94e5135719a47376da4ee0b4a0201f1cafb49f61db6480ac3d",
    ),
    "libffi.txt": (
        "https://raw.githubusercontent.com/libffi/libffi/v3.4.8/LICENSE",
        "67894089811f93fca47a76f85e017da6f8582d4ba0905963c6e0f1ad6df7a195",
    ),
    "openssl.txt": (
        "https://raw.githubusercontent.com/openssl/openssl/openssl-3.5.3/LICENSE.txt",
        "7d5450cb2d142651b8afa315b5f238efc805dad827d91ba367d8516bc9d49e7a",
    ),
    "tcl.txt": (
        "https://raw.githubusercontent.com/tcltk/tcl/core-8-6-16/license.terms",
        "c0a69a2bfd757361ec7e6143973b103c90409316b49e9c88db26ad6388e79f16",
    ),
    "tk.txt": (
        "https://raw.githubusercontent.com/tcltk/tk/core-8-6-16/license.terms",
        "2cde822b93ca16ae535c954b7dfe658b4ad10df2a193628d1b358f1765e8b198",
    ),
    "pystray-0.19.5.tar.gz": (
        "https://codeload.github.com/moses-palmer/pystray/tar.gz/refs/tags/v0.19.5",
        "2ab6bd15c14b400c9e8271a82c9de8adc0f1a0cacfc14080bdd4fb42bb88ec92",
    ),
    "zeroconf-0.154.1.tar.gz": (
        "https://files.pythonhosted.org/packages/66/84/bfbf32f777495ff9d96aff380570cd1b38e05f8787c0d6d4cc6a144c2033/zeroconf-0.154.1.tar.gz",
        "2fca3578ef75cbb4d623b35679849b7dfbb2ed956910153039354d297e1910b9",
    ),
}


def checksum(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def collect():
    for name, (url, digest) in FILES.items():
        target = MEDIA / name
        if not target.exists():
            with urllib.request.urlopen(url, timeout=60) as response:
                target.write_bytes(response.read())
        if checksum(target) != digest:
            raise ValueError(f"Unexpected download for {name}")

    notices = [
        f"Airdows {VERSION} for Windows {'ARM64' if ARM64 else 'x64'}",
        f"Built with Python {sys.version} on Windows.",
        "Uses FFmpeg 9.1 (LGPL 2.1 or later), Zeroconf (LGPL 2.1 or later) "
        "and pystray (LGPL 3). Their unmodified sources, the application source "
        "and the build scripts are available in " + SOURCES.name + " at",
        f"https://github.com/Nagarjun04/Airdows/releases/tag/v{VERSION}",
        "You may modify and rebuild the libraries and debug the resulting application. "
        "See packaging/README.md for replacement instructions.",
        (ROOT / "LICENSE").read_text("utf-8"),
    ]
    for name in (
        "av",
        "cffi",
        "comtypes",
        "psutil",
        "pycaw",
        "typing_extensions",
        "cryptography",
        "ifaddr",
        "numpy",
        "pillow",
        "pycparser",
        "pylibairplay",
        "pystray",
        "six",
        "sounddevice",
        "zeroconf",
        "pyinstaller",
    ):
        dist = md.distribution(name)
        files = [f for f in dist.files if f.name.upper().startswith(("LICENSE", "COPYING", "NOTICE"))]
        if not files:
            raise ValueError(f"Missing license for {name}")
        for file in files:
            notices.extend(
                [f"--- {name} {dist.version} / {file.name} ---", file.read_text(encoding="utf-8")]
            )
    for file in [
        Path(sys.base_prefix) / "LICENSE.txt",
        MEDIA / "sdk/COPYING.LGPLv2.1",
        MEDIA / "sdk/LICENSE.md",
        *(MEDIA / n for n in FILES if n.endswith(".txt")),
    ]:
        notices.extend([f"--- {file.name} ---", file.read_text("utf-8")])
    NOTICES.write_text("\n\n".join(notices), encoding="utf-8")


def version_resource():
    parts = (*map(int, VERSION.split(".")), 0)
    fields = {
        "CompanyName": "Airdows contributors",
        "FileDescription": "Airdows audio receiver",
        "FileVersion": VERSION,
        "OriginalFilename": "Airdows.exe",
        "ProductName": "Airdows",
        "ProductVersion": VERSION,
    }
    strings = ", ".join(f"StringStruct({key!r}, {value!r})" for key, value in fields.items())
    data = f"""VSVersionInfo(
        ffi=FixedFileInfo(filevers={parts}, prodvers={parts}, OS=0x40004, fileType=1),
        kids=[StringFileInfo([StringTable('040904B0', [{strings}])]),
              VarFileInfo([VarStruct('Translation', [1033, 1200])])])"""
    (ROOT / "build/version.txt").write_text(data, encoding="utf-8")


def bundle_sources():
    # Use the Git tree, never the developer's working directory, for published files.
    archive = ROOT / "build/app-source.zip"
    subprocess.run(
        ["git", "archive", "--format=zip", f"--output={archive}", "HEAD"], cwd=ROOT, check=True
    )
    with ZipFile(SOURCES, "w", compression=ZIP_DEFLATED) as out, ZipFile(archive) as source:
        for name in source.namelist():
            if not name.endswith("/"):
                out.writestr("Airdows/" + name, source.read(name))
        for name in ["ffmpeg-9.1.tar.xz", "av-19.1.0.tar.gz", *FILES]:
            out.write(MEDIA / name, "upstream/" + name)
        out.write(NOTICES, NOTICES.name)
        out.writestr("upstream/changes.diff", "")
        out.writestr("upstream/BUILD.txt", (ROOT / "packaging/README.md").read_bytes())
    files = (DIST / SETUP, NOTICES, SOURCES)
    (DIST / "SHA256SUMS-Windows.txt").write_text(
        "".join(f"{checksum(path)}  {path.name}\n" for path in files), encoding="ascii"
    )


if __name__ == "__main__":
    if sys.argv[1:] == ["prepare"]:
        DIST.mkdir(exist_ok=True)
        collect()
        version_resource()
    elif sys.argv[1:] == ["finish"]:
        bundle_sources()
    else:
        raise SystemExit("Expected prepare or finish")
