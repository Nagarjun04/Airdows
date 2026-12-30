"""Local reliability and settings migration checks using disposable Windows data."""

import json
import os
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import AsyncMock, Mock, patch

import pytest

from airdows import updates
from airdows.config import AirdowsConfig
from airdows.protocol import AirPlayServer
from airdows.protocol.rtsp import RtspRequest
from airdows.protocol.session import AirPlayControlSession
from airdows.windows import packages

windows = pytest.mark.skipif(os.name != "nt", reason="Windows Data Protection API")


@windows
def test_upgrade_preserves_protected_identity_and_access(tmp_path):
    cfg = AirdowsConfig(
        require_pin=True,
        pin_code="7236",
        trusted_only=True,
        trusted_networks=["private-network"],
        trusted_controllers=["controller-fingerprint"],
        ask_before_play=True,
        lock_receiver=True,
        allow_handoff=True,
    )
    cfg.add_credential(b"mock-controller", b"x" * 32)
    old = cfg.save(tmp_path / "config.json", legacy=True)
    assert json.loads(old.read_text())["pin_code"] == cfg.pin_code
    migrated = AirdowsConfig.load(old)
    migrated.save(old)
    assert migrated == cfg == AirdowsConfig.load(old)
    saved = old.read_text()
    assert json.loads(saved)["identity_seed_hex"].startswith("dpapi-v1:")
    for name in (
        '"pin_code"',
        cfg.identity_seed_hex,
        "private-network",
        "controller-fingerprint",
        (b"x" * 32).hex(),
        '"credentials"',
    ):
        assert name not in saved


@windows
def test_unavailable_protection_does_not_overwrite_or_reset(tmp_path):
    path = AirdowsConfig().save(tmp_path / "config.json")
    saved = path.read_bytes()
    with patch("airdows.windows.protection._convert", side_effect=OSError("Unavailable")):
        with pytest.raises(ValueError, match="Cannot read settings"):
            AirdowsConfig.load(path)
        with pytest.raises(OSError):
            AirdowsConfig().save(path)
    assert path.read_bytes() == saved and list(tmp_path.iterdir()) == [path]


@pytest.mark.parametrize(
    "raw",
    [
        {"protection": 1},
        {"require_pin": True},
        {"require_pin": "false"},
        {"trusted_only": None},
        {"pin_code": 1234},
        {"credentials": []},
        {"port": 99999},
        [],
        {"link_windows_volume": "yes"},
    ],
)
def test_invalid_access_settings_stop_startup(tmp_path, raw):
    p = tmp_path / "config.json"
    p.write_text(json.dumps(raw))
    with pytest.raises(ValueError, match="Cannot read settings"):
        AirdowsConfig.load(p)
    assert json.loads(p.read_text()) == raw


def test_concurrent_saves_keep_identity(tmp_path):
    cfg = AirdowsConfig()
    path = tmp_path / "settings.json"
    with ThreadPoolExecutor(max_workers=6) as pool:
        list(pool.map(lambda _: cfg.save(path), range(32)))
    assert AirdowsConfig.load(path) == cfg
    assert list(tmp_path.iterdir()) == [path]


async def test_failed_access_write_keeps_current_policy_and_sessions():
    cfg = AirdowsConfig(require_pin=True, pin_code="7654", trusted_controllers=["saved"])
    cfg.add_credential(b"phone", b"k" * 32)
    server = AirPlayServer(cfg)
    server.disconnect = AsyncMock()
    with patch.object(cfg, "save", side_effect=OSError), pytest.raises(OSError):
        await server.change_access(require_pin=False, pin_code="3939")
    assert cfg.require_pin and cfg.pin_code == "7654" and cfg.trusted_controllers == ["saved"]
    assert cfg.credential_map() == server.credentials == {b"phone": b"k" * 32}
    server.disconnect.assert_not_awaited()


@pytest.mark.parametrize("changed", ["profile", "lock"])
async def test_recheck_while_approval_dialog_open(changed):
    cfg = AirdowsConfig(
        lock_receiver=True, ask_before_play=True, trusted_only=True, trusted_networks=["home"]
    )
    server = AirPlayServer(cfg)
    server._allowed_ip = "127.0.0.1"
    session = AirPlayControlSession(server.identity, cfg.device_id, dict, local_ip=server._allowed_ip)
    session.handle = AsyncMock()
    with (
        patch("airdows.protocol.server.network_id", return_value="home") as profile,
        patch("airdows.protocol.server.unlocked", return_value=True) as unlocked,
    ):

        async def approve(*_):
            if changed == "profile":
                profile.return_value = None
            else:
                unlocked.return_value = False
            return "once"

        server.approve = approve
        response = await server._dispatch(session, RtspRequest("SETUP", "/", "RTSP/1.0", {}, b""))
    assert response.status == 403 and not session.approved
    session.handle.assert_not_awaited()


@windows
def test_legacy_setup_requires_confirmation_and_restores_on_launch_failure(tmp_path, monkeypatch):
    import hashlib

    cfg = AirdowsConfig(require_pin=True, pin_code="4533")
    path = cfg.save(tmp_path / "config.json")
    monkeypatch.setattr("airdows.config.default_config_dir", lambda: tmp_path)
    monkeypatch.setattr(packages, "default_config_dir", lambda: tmp_path)
    setup = tmp_path / "updates" / "v0.9.0" / updates.TARGET.installer
    setup.parent.mkdir(parents=True)
    setup.write_bytes(b"MZ" + bytes(1_000_000))
    monkeypatch.setattr(
        packages, "pending", ("0.9.0", setup, hashlib.sha256(setup.read_bytes()).hexdigest())
    )

    def unavailable(_):
        assert AirdowsConfig.load(path) == cfg and "pin_code" in json.loads(path.read_text())
        raise OSError("No launch")

    start = Mock(side_effect=unavailable)
    monkeypatch.setattr(packages.os, "startfile", start)
    with pytest.raises(ValueError, match="confirmation"):
        packages.install_pending()
    start.assert_not_called()
    monkeypatch.setattr(packages, "legacy_approved", True)
    with pytest.raises(OSError, match="No launch"):
        packages.install_pending()
    assert AirdowsConfig.load(path) == cfg and "pin_code" not in json.loads(path.read_text())
