"""Verify that a release contains only the tested installers and matching sources."""

import hashlib
import runpy
from pathlib import Path
from zipfile import ZipFile

import pytest

combine = runpy.run_path(str(Path(__file__).parents[1] / "packaging" / "combine.py"))["combine"]
SOURCE = "Airdows-1.2.3-build-sources.zip"
NOTICES = "THIRD-PARTY-NOTICES.txt"
SUMS = "SHA256SUMS-Windows.txt"


def create_build(parent, arch, installer, source=b"same tree"):
    folder = parent / f"Airdows-build-{arch}"
    folder.mkdir()
    (folder / installer).write_bytes(arch.encode())
    (folder / NOTICES).write_bytes(f"License for {arch}".encode())
    with ZipFile(folder / SOURCE, "w") as out:
        out.writestr("Airdows/README.md", source)
        out.write(folder / NOTICES, NOTICES)
    lines = [
        f"{hashlib.sha256((folder / n).read_bytes()).hexdigest()}  {n}\n"
        for n in (installer, NOTICES, SOURCE)
    ]
    (folder / SUMS).write_text("".join(lines), encoding="ascii")
    return folder


def test_two_native_installers_share_sources_and_retain_both_notices(tmp_path):
    create_build(tmp_path, "x64", "AirdowsSetup.exe")
    create_build(tmp_path, "arm64", "AirdowsSetup-arm64.exe")
    dest = tmp_path / "dist"
    combine(tmp_path, dest, "1.2.3")
    names = ["AirdowsSetup.exe", "AirdowsSetup-arm64.exe", NOTICES, SOURCE]
    assert {f.name for f in dest.iterdir()} == {*names, SUMS}
    with ZipFile(dest / SOURCE) as bundle:
        assert (
            bundle.read(NOTICES)
            == (dest / NOTICES).read_bytes()
            == b"License for x64\n\nLicense for arm64"
        )
    sums = (dest / SUMS).read_text("ascii").splitlines()
    assert sums == [f"{hashlib.sha256((dest / n).read_bytes()).hexdigest()}  {n}" for n in names]


@pytest.mark.parametrize("change", ["unexpected executable", "installer changed", "different source"])
def test_reject_mismatched_builds(tmp_path, change):
    create_build(tmp_path, "x64", "AirdowsSetup.exe")
    arm = create_build(
        tmp_path,
        "arm64",
        "AirdowsSetup-arm64.exe",
        b"different" if change == "different source" else b"same tree",
    )
    if change == "unexpected executable":
        (arm / "Airdows.exe").write_bytes(b"extra")
    if change == "installer changed":
        (arm / "AirdowsSetup-arm64.exe").write_bytes(b"changed")
    with pytest.raises(ValueError):
        combine(tmp_path, tmp_path / "dist", "1.2.3")
