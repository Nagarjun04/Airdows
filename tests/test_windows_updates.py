"""Desktop and update tests use disposable data, never execute a download."""

import hashlib
import json
import sysconfig
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from airdows import __version__, updates
from airdows.windows import packages
from airdows.windows.desktop import parse_shortcut


def test_valid_shortcuts_and_modifier_rules():
    assert parse_shortcut("Alt+Ctrl+P") == parse_shortcut("Ctrl+Alt+P") == (0x4003, 80)
    for invalid in ("Shift+P", "Alt+Alt+P", "Ctrl+F16", "Z", "", "Win+1", None):
        with pytest.raises(ValueError):
            parse_shortcut(invalid)


@pytest.fixture
def downloads(monkeypatch, tmp_path):
    monkeypatch.setattr(updates, "TARGET", updates.UpdateTarget("x64"))
    monkeypatch.setattr(packages, "__version__", "0.9.0")
    monkeypatch.setattr(packages, "default_config_dir", lambda: tmp_path)
    payload = b"MZ" + bytes(1_000_000)
    digest = hashlib.sha256(payload).hexdigest()
    meta = {
        "tag_name": "v0.9.1",
        "prerelease": False,
        "draft": False,
        "assets": [
            {
                "name": "AirdowsSetup.exe",
                "size": len(payload),
                "state": "uploaded",
                "digest": "sha256:" + digest,
            }
        ],
    }
    releases = [dict(meta, tag_name=v) for v in ("v0.7.9", "v0.8.3", "v0.9.0", "v0.9.1")]
    releases.append(dict(meta, tag_name="v0.8.4", prerelease=True))
    files = {
        "releases?per_page=20": json.dumps(releases).encode(),
        "v0.9.1": json.dumps(meta).encode(),
        "SHA256SUMS-Windows.txt": f"{digest}  AirdowsSetup.exe\r\n".encode(),
        "AirdowsSetup.exe": payload,
    }
    monkeypatch.setattr(packages, "_fetch", lambda url, limit: files[url.rsplit("/", 1)[1]])
    return files


def test_update_matches_both_hashes_and_detects_local_changes(downloads, monkeypatch):
    ready = packages.verified_installer("0.9.1")
    _, path, digest = ready
    assert path.read_bytes() == downloads["AirdowsSetup.exe"]
    assert hashlib.sha256(path.read_bytes()).hexdigest() == digest
    monkeypatch.setattr(packages, "pending", ready)
    start = Mock()
    monkeypatch.setattr(packages.os, "startfile", start, raising=False)
    path.write_bytes(b"changed")
    with pytest.raises(ValueError, match="changed"):
        packages.install_pending()
    start.assert_not_called()


def test_wrong_direction_or_conflicting_checksum_fails(downloads):
    assert packages.previous_release() == "0.8.3"
    for version, rollback in [("0.9.0", True), ("0.8.0", False), ("0.9.1", True), ("1.0.0a", False)]:
        with pytest.raises(ValueError):
            packages.verified_installer(version, rollback=rollback)
    downloads["AirdowsSetup.exe"] = b"MZ" + b"x" * 1_000_000
    with pytest.raises(ValueError, match="verification"):
        packages.verified_installer("0.9.1")
    downloads["SHA256SUMS-Windows.txt"] *= 2
    with pytest.raises(ValueError, match="Conflicting"):
        packages.verified_installer("0.9.1")
    downloads["SHA256SUMS-Windows.txt"] = b"invalid"
    with pytest.raises(ValueError, match="Conflicting"):
        packages.verified_installer("0.9.1")


@pytest.mark.parametrize(
    "build,machine,arch,switching",
    [
        ("win-amd64", 0x8664, "x64", False),
        ("win-arm64", 0xAA64, "ARM64", False),
        ("win-amd64", 0xAA64, "ARM64", True),
        ("win-amd64", AttributeError(), "x64", False),
        ("win-arm64", OSError(), "ARM64", False),
        ("win-amd64", 0, "x64", False),
    ],
)
def test_native_target(monkeypatch, build, machine, arch, switching):
    monkeypatch.setattr(updates.sys, "platform", "win32")
    monkeypatch.setattr(sysconfig, "get_platform", lambda: build)
    probe = Mock(side_effect=machine) if isinstance(machine, Exception) else Mock(return_value=machine)
    monkeypatch.setattr(updates, "_native_machine", probe)
    assert updates._detect_target() == updates.UpdateTarget(arch, switching)


@pytest.mark.skipif(updates.sys.platform != "win32", reason="Windows processor API")
def test_windows_machine_probe():
    machine = updates._native_machine()
    assert machine in (0x8664, 0xAA64)
    assert updates.TARGET.architecture == ("ARM64" if machine == 0xAA64 else "x64")


def test_same_release_switch_requires_native_setup(downloads, monkeypatch):
    arm = "AirdowsSetup-arm64.exe"
    data = {"tag_name": "v" + __version__, "prerelease": False, "draft": False}
    monkeypatch.setattr(
        updates, "run_script", lambda *_: SimpleNamespace(returncode=0, stdout=json.dumps(data))
    )
    assert updates.check_update() is None
    monkeypatch.setattr(updates, "TARGET", updates.UpdateTarget("ARM64", switching=True))
    for names in [["AirdowsSetup.exe"], [arm, arm]]:
        data["installers"] = names
        with pytest.raises(updates.InstallerUnavailable):
            updates.check_update()
    data["installers"] = ["AirdowsSetup.exe", arm]
    assert updates.check_update() == __version__
    assert updates.parse_release(data, "99.0.0") is None
    with pytest.raises(ValueError, match="direction"):
        packages.verified_installer("0.9.0", rollback=True)
    with pytest.raises(ValueError, match="direction"):
        packages.verified_installer("0.8.3")

    monkeypatch.setattr(updates, "TARGET", updates.UpdateTarget("ARM64"))
    assert updates.check_update() is None
    with pytest.raises(ValueError, match="direction"):
        packages.verified_installer("0.9.0")


def test_arm_updates_require_matching_installer_and_checksum(downloads, monkeypatch):
    arm = "AirdowsSetup-arm64.exe"
    monkeypatch.setattr(updates, "TARGET", updates.UpdateTarget("ARM64", switching=True))
    with pytest.raises(ValueError, match="No earlier installer"):
        packages.previous_release()
    with pytest.raises(ValueError, match="Missing GitHub digest"):
        packages.verified_installer("0.9.1")

    payload = b"MZ" + b"a" * 1_000_000
    digest = hashlib.sha256(payload).hexdigest()
    meta = json.loads(downloads["v0.9.1"])
    meta["assets"].append(dict(meta["assets"][0], name=arm, digest="sha256:" + digest))
    downloads["v0.9.1"] = json.dumps(meta).encode()
    downloads[arm] = payload
    with pytest.raises(ValueError, match="Conflicting"):
        packages.verified_installer("0.9.1")
    downloads["SHA256SUMS-Windows.txt"] += f"{digest}  {arm}\n".encode()
    _, path, actual = packages.verified_installer("0.9.1")
    assert path.name == arm and path.read_bytes() == payload and actual == digest
    monkeypatch.setattr(packages, "__version__", "0.9.1")
    assert packages.verified_installer("0.9.1") == ("0.9.1", path, digest)
    monkeypatch.setattr(packages, "__version__", "0.9.2")
    downloads["releases?per_page=20"] = json.dumps(
        [
            dict(meta, tag_name="v0.9.0"),
            dict(meta, assets=meta["assets"][:1]),
        ]
    ).encode()
    assert packages.previous_release() == "0.9.0"
    assert packages.verified_installer("0.9.1", rollback=True)[1] == path

    monkeypatch.setattr(packages, "__version__", "0.9.0")
    monkeypatch.setattr(updates, "TARGET", updates.UpdateTarget("x64"))
    monkeypatch.setattr(packages, "pending", ("0.9.1", path, digest))
    with pytest.raises(ValueError, match="Invalid installer path"):
        packages.install_pending()
    _, other, _ = packages.verified_installer("0.9.1")
    assert other != path and other.read_bytes() == downloads["AirdowsSetup.exe"]
