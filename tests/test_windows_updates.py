"""Desktop and update tests use disposable data, never execute a download."""

import hashlib
import json
from unittest.mock import Mock

import pytest

from airdows.windows import packages
from airdows.windows.desktop import parse_shortcut


def test_valid_shortcuts_and_modifier_rules():
    assert parse_shortcut("Alt+Ctrl+P") == parse_shortcut("Ctrl+Alt+P") == (0x4003, 80)
    for invalid in ("Shift+P", "Alt+Alt+P", "Ctrl+F16", "Z", "", "Win+1", None):
        with pytest.raises(ValueError):
            parse_shortcut(invalid)


@pytest.fixture
def downloads(monkeypatch, tmp_path):
    monkeypatch.setattr(packages, "_SETUP", "AirdowsSetup.exe")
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


def test_native_installer_name():
    import sysconfig

    expected = (
        "AirdowsSetup-arm64.exe" if sysconfig.get_platform() == "win-arm64" else "AirdowsSetup.exe"
    )
    assert expected == packages._SETUP


def test_arm_updates_require_matching_installer_and_checksum(downloads, monkeypatch):
    arm = "AirdowsSetup-arm64.exe"
    monkeypatch.setattr(packages, "_SETUP", arm)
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
    monkeypatch.setattr(packages, "_SETUP", "AirdowsSetup.exe")
    _, other, _ = packages.verified_installer("0.9.1")
    assert other != path and other.read_bytes() == downloads["AirdowsSetup.exe"]
