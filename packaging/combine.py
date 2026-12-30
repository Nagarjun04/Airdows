"""Combine two independently tested native builds for a single Windows release."""

import hashlib
import shutil
import tomllib
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

NOTICES = "THIRD-PARTY-NOTICES.txt"
SUMS = "SHA256SUMS-Windows.txt"
SETUPS = {"x64": "AirdowsSetup.exe", "arm64": "AirdowsSetup-arm64.exe"}


def checksums(folder, names):
    lines = []
    for name in names:
        with (folder / name).open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        lines.append(f"{digest}  {name}\n")
    return "".join(lines)


def combine(build, dest, version):
    source = f"Airdows-{version}-build-sources.zip"
    dest.mkdir(exist_ok=True)
    notices = []
    for arch, setup in SETUPS.items():
        folder = build / f"Airdows-build-{arch}"
        files = [setup, NOTICES, source]
        if {path.name for path in folder.iterdir()} != {*files, SUMS}:
            raise ValueError(f"Unexpected files in {arch} build")
        if checksums(folder, files) != (folder / SUMS).read_text("ascii"):
            raise ValueError(f"Checksum mismatch for {arch}")
        notices.append((folder / NOTICES).read_bytes())
        shutil.copyfile(folder / setup, dest / setup)

    # The two CPUs share the same source code, but native license texts can differ.
    combined = b"\n\n".join(notices)
    (dest / NOTICES).write_bytes(combined)
    with (
        ZipFile(build / "Airdows-build-x64" / source) as x64,
        ZipFile(build / "Airdows-build-arm64" / source) as arm,
        ZipFile(dest / source, "w", compression=ZIP_DEFLATED) as out,
    ):
        if sorted(x64.namelist()) != sorted(arm.namelist()):
            raise ValueError("Source lists differ")
        for name in x64.namelist():
            if name == NOTICES:
                continue
            data = x64.read(name)
            if data != arm.read(name):
                raise ValueError(f"Source mismatch for {name}")
            out.writestr(name, data)
        out.writestr(NOTICES, combined)

    sums = checksums(dest, [*SETUPS.values(), NOTICES, source])
    (dest / SUMS).write_text(sums, encoding="ascii", newline="\n")
    print(sums, end="")


if __name__ == "__main__":
    version = tomllib.loads(Path("pyproject.toml").read_text("utf-8"))["project"]["version"]
    combine(Path("build/windows"), Path("dist"), version)
