"""Tests for configuration persistence, mDNS TXT records, and Windows helpers."""

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from airdows.config import AirdowsConfig
from airdows.discovery import AirPlayAdvertiser, Feature, ReceiverDescriptor, format_features
from airdows.windows.firewall import build_firewall_ps_command
from airdows.windows.hotspot import is_iphone_hotspot


@pytest.mark.parametrize(
    "address, prefix, route, expected",
    [
        ("172.20.10.2", 28, (7, "172.20.10.1"), True),
        ("172.20.10.14", 28, (7, "172.20.10.1"), True),
        ("172.20.10.4", 24, (7, "172.20.10.1"), False),
        ("172.20.10.4", 28, (8, "172.20.10.1"), False),
        ("172.20.10.4", 28, (7, "172.20.10.9"), False),
        ("172.20.10.4", 28, None, False),
        ("172.20.10.4", 28, OSError("adapter removed"), False),
        ("172.20.10.1", 28, (7, "172.20.10.1"), False),
        ("172.20.10.15", 28, (7, "172.20.10.1"), False),
        ("192.168.1.4", 24, (7, "192.168.1.1"), False),
    ],
)
def test_iphone_hotspot_requires_matching_active_wifi_route(
    monkeypatch, address, prefix, route, expected
):
    monkeypatch.setattr("airdows.windows.hotspot.sys.platform", "win32")
    lookup = Mock(side_effect=route) if isinstance(route, OSError) else Mock(return_value=route)
    monkeypatch.setattr("airdows.windows.hotspot._wifi_gateway", lookup)
    ip = SimpleNamespace(ip=address, network_prefix=prefix)
    monkeypatch.setattr(
        "airdows.windows.hotspot.ifaddr.get_adapters", lambda: [SimpleNamespace(index=7, ips=[ip])]
    )
    assert is_iphone_hotspot(address) is expected


def test_config_roundtrip_and_identity(tmp_path: Path) -> None:
    cfg_path = tmp_path / "config.json"
    cfg = AirdowsConfig(speaker_name="Living Room PC", port=7001)
    key = cfg.ensure_identity()
    assert len(cfg.device_id.split(":")) == 6
    first_byte = int(cfg.device_id.split(":")[0], 16)
    assert (first_byte & 0x03) == 0x02  # locally administered unicast MAC

    cfg.add_credential(b"ctrl-1", key.public_key().public_bytes_raw())
    cfg.save(cfg_path)

    loaded = AirdowsConfig.load(cfg_path)
    assert loaded.speaker_name == "Living Room PC"
    assert loaded.port == 7001
    assert loaded.device_id == cfg.device_id
    assert loaded.pi_uuid == cfg.pi_uuid
    assert loaded.credential_map()[b"ctrl-1"] == key.public_key().public_bytes_raw()


def test_descriptor_txt_and_info_plist() -> None:
    cfg = AirdowsConfig(speaker_name="Desk Audio")
    key = cfg.ensure_identity()
    desc = ReceiverDescriptor(
        name=cfg.speaker_name,
        device_id=cfg.device_id,
        pi_uuid=cfg.pi_uuid,
        public_key=key.public_key().public_bytes_raw(),
        port=7000,
    )
    airplay_txt = desc.airplay_txt()
    raop_txt = desc.raop_txt()
    assert airplay_txt[b"deviceid"].decode() == cfg.device_id
    assert airplay_txt[b"features"] == raop_txt[b"ft"] == format_features(desc.features).encode()
    assert desc.features & Feature.AUTHENTICATION_4
    assert desc.features & Feature.AUDIO_UNENCRYPTED
    assert desc.features & Feature.SUPPORTS_TRANSIENT_PAIRING
    assert not desc.features & (Feature.SCREEN | Feature.VIDEO)
    assert airplay_txt[b"model"] == raop_txt[b"am"]
    assert airplay_txt[b"vv"] == raop_txt[b"vv"] == b"2"
    assert airplay_txt[b"flags"] == b"0x4"
    assert raop_txt[b"pw"] == b"false"
    assert raop_txt[b"sr"] == b"44100"

    info = desc.info_plist()
    assert info["supportedFormats"] == {"audioStream": 0x3C0000, "bufferStream": 0xFC0000}
    assert info["name"] == "Desk Audio"
    assert info["displays"] == []
    assert isinstance(info["txtAirPlay"], bytes)
    assert b"features=" in info["txtAirPlay"]


async def test_native_windows_registration_and_fallback(monkeypatch):
    from unittest.mock import AsyncMock, Mock, patch

    from airdows.protocol import AirPlayServer

    monkeypatch.setattr("airdows.discovery.sys.platform", "win32")
    desc = AirPlayServer(AirdowsConfig(speaker_name="Studio")).build_descriptor()
    advertiser = AirPlayAdvertiser(desc, ["192.0.2.1"])
    with (
        patch("airdows.windows.bonjour.BonjourRegistration") as native,
        patch("airdows.discovery.AsyncZeroconf") as fallback,
    ):
        await advertiser.start()
        address, services = native.call_args.args
        assert address == "192.0.2.1"
        assert {s.type for s in services} == {"_airplay._tcp.local.", "_raop._tcp.local."}
        fallback.assert_not_called()
        await advertiser.stop()
        native.return_value.close.assert_called_once()

        async def done():
            return None

        async def announce(*args, **kwargs):
            return done()

        native.side_effect = OSError("Unavailable")
        zc = fallback.return_value = Mock()
        zc.async_register_service = AsyncMock(side_effect=announce)
        zc.async_unregister_service = AsyncMock(side_effect=announce)
        zc.async_close = AsyncMock()
        await advertiser.start()
        assert zc.async_register_service.await_count == 2
        await advertiser.stop()
        assert zc.async_unregister_service.await_count == 2
        zc.async_close.assert_awaited_once()


def test_firewall_ps_command_includes_required_ports() -> None:
    cmd = build_firewall_ps_command(port=7123, python_exe=r"C:\Python\python.exe")
    assert "7123" in cmd
    assert "'319','320'" in cmd
    assert "-RemoteAddress LocalSubnet" in cmd and "-Profile Private" in cmd
    assert "-Program $program" in cmd
    assert "5353" in cmd
    assert r"C:\Python\python.exe" in cmd
