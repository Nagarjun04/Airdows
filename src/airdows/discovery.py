"""mDNS/Bonjour discovery advertisement for AirPlay 2 and RAOP audio."""

from __future__ import annotations

import asyncio
import logging
import socket
import sys
from dataclasses import dataclass, field
from enum import IntFlag

from zeroconf import ServiceInfo
from zeroconf.asyncio import AsyncZeroconf

from . import __version__
from .config import QualityMode

log = logging.getLogger("airdows.discovery")


class Feature(IntFlag):
    """64-bit AirPlay capability bitmask advertised in mDNS and ``GET /info``."""

    VIDEO = 1 << 0
    PHOTO = 1 << 1
    VIDEO_FAIR_PLAY = 1 << 2
    VIDEO_VOLUME_CONTROL = 1 << 3
    VIDEO_HTTP_LIVE_STREAMING = 1 << 4
    SLIDESHOW = 1 << 5
    SCREEN = 1 << 7
    SCREEN_ROTATE = 1 << 8
    AUDIO = 1 << 9
    AUDIO_REDUNDANT = 1 << 11
    FP_SAP_V2_5_AES_GCM = 1 << 12
    PHOTO_CACHING = 1 << 13
    AUTHENTICATION_4 = 1 << 14
    METADATA_FEATURE_1 = 1 << 15
    METADATA_FEATURE_2 = 1 << 16
    METADATA_FEATURE_0 = 1 << 17
    AUDIO_FORMAT_1 = 1 << 18
    AUDIO_FORMAT_2 = 1 << 19
    AUDIO_FORMAT_3 = 1 << 20
    AUDIO_FORMAT_4 = 1 << 21
    AUDIO_UNENCRYPTED = 1 << 22
    AUTH_FAIRPLAY = 1 << 23
    SUPPORTS_SET_PEERS_EXTENDED = 1 << 52
    SUPPORTS_RAOP = 1 << 30
    SUPPORTS_AP_SYNC = 1 << 32
    SUPPORTS_CORE_UTILS_PAIRING = 1 << 38
    SUPPORTS_BUFFERED_AUDIO = 1 << 40
    SUPPORTS_PTP = 1 << 41
    SUPPORTS_SYSTEM_PAIRING = 1 << 43
    SUPPORTS_HK_PAIRING_ACL = 1 << 46
    SUPPORTS_TRANSIENT_PAIRING = 1 << 48


def format_features(value: int) -> str:
    """Format a 64-bit feature mask as ``0xLO,0xHI``."""
    lo = value & 0xFFFFFFFF
    hi = (value >> 32) & 0xFFFFFFFF
    return f"0x{lo:X},0x{hi:X}"


def build_audio_features(*, transient: bool = True, ptp: bool = True) -> int:
    """Return an audio-only AirPlay 2 feature mask (no video/screen mirroring)."""
    flags = (
        Feature.AUDIO
        | Feature.AUTHENTICATION_4
        | Feature.AUDIO_UNENCRYPTED
        | Feature.METADATA_FEATURE_0
        | Feature.METADATA_FEATURE_1
        | Feature.METADATA_FEATURE_2
        | Feature.AUDIO_FORMAT_1
        | Feature.AUDIO_FORMAT_2
        | Feature.AUDIO_FORMAT_3
        | Feature.SUPPORTS_RAOP
        | Feature.SUPPORTS_CORE_UTILS_PAIRING
        | Feature.SUPPORTS_BUFFERED_AUDIO
    )
    if ptp:
        flags |= Feature.SUPPORTS_PTP
    if transient:
        flags |= Feature.SUPPORTS_TRANSIENT_PAIRING
    return int(flags)


@dataclass
class ReceiverDescriptor:
    """Metadata advertised over mDNS and ``GET /info``."""

    name: str
    device_id: str
    pi_uuid: str
    public_key: bytes
    port: int
    model: str = "Airdows1,1"
    manufacturer: str = "Airdows"
    source_version: str = "366.0"
    protocol_version: str = "1.1"
    require_pin: bool = False
    enable_ptp: bool = True
    enable_raop: bool = True
    extra_txt: dict[str, str] = field(default_factory=dict)
    quality_mode: QualityMode = QualityMode.AUTOMATIC

    @property
    def features(self) -> int:
        flags = build_audio_features(transient=not self.require_pin, ptp=self.enable_ptp)
        if self.quality_mode != QualityMode.AUTOMATIC:
            flags &= ~int(Feature.AUDIO_FORMAT_1 | Feature.AUDIO_FORMAT_3 | Feature.AUDIO_FORMAT_4)
        if self.quality_mode == QualityMode.CLASSIC:
            flags &= ~int(Feature.SUPPORTS_BUFFERED_AUDIO | Feature.SUPPORTS_PTP)
        return flags

    @property
    def status_flags(self) -> int:
        return 0xC if self.require_pin else 0x4

    def airplay_txt(self) -> dict[bytes, bytes]:
        """Build ``_airplay._tcp`` TXT records."""
        txt = {
            "acl": "0",
            "deviceid": self.device_id,
            "features": format_features(self.features),
            "flags": f"0x{self.status_flags:X}",
            "model": self.model,
            "serialNumber": self.device_id.replace(":", ""),
            "fv": __version__,
            "vv": "2",
            "manufacturer": self.manufacturer,
            "protovers": self.protocol_version,
            "srcvers": self.source_version,
            "pi": self.pi_uuid,
            "gid": self.pi_uuid,
            "gcgl": "0",
            "igl": "0",
            "rsf": "0x0",
            "pk": self.public_key.hex(),
        }
        txt.update(self.extra_txt)
        return {k.encode("utf-8"): v.encode("utf-8") for k, v in txt.items()}

    def raop_txt(self) -> dict[bytes, bytes]:
        """Build ``_raop._tcp`` TXT records pointing to the same AirPlay 2 receiver."""
        txt = {
            "txtvers": "1",
            "ch": "2",
            "cn": "0,1,2,3" if self.quality_mode == QualityMode.AUTOMATIC else "1",
            "da": "true",
            "et": "0",
            "ft": format_features(self.features),
            "md": "0,1,2",
            "am": self.model,
            "fv": __version__,
            "pk": self.public_key.hex(),
            "pw": "false",
            "sf": f"0x{self.status_flags:X}",
            "sr": "44100",
            "ss": "16",
            "tp": "UDP",
            "vn": "65537",
            "vs": self.source_version,
            "vv": "2",
        }
        if self.quality_mode == QualityMode.CLASSIC:
            # A classic-only endpoint must not advertise an AirPlay 2 upgrade.
            for key in ("ft", "vv", "pk", "sf"):
                del txt[key]
        return {k.encode("utf-8"): v.encode("utf-8") for k, v in txt.items()}

    def info_plist(self) -> dict:
        """Build the binary plist returned by ``GET /info``."""
        # The RAOP TXT defaults describe classic playback. AirPlay 2 senders
        # discover buffered lossless support separately in GET /info.
        alac_44100_16 = 1 << 18
        alac_48000_24 = 1 << 21
        aac_stereo = (1 << 22) | (1 << 23)
        buffered = alac_44100_16 | alac_48000_24
        if self.quality_mode == QualityMode.AUTOMATIC:
            buffered |= aac_stereo
        elif self.quality_mode == QualityMode.CLASSIC:
            buffered = 0
        txt_bytes = bytearray()
        for k, v in self.airplay_txt().items():
            entry = k + b"=" + v
            txt_bytes.append(len(entry))
            txt_bytes.extend(entry)
        return {
            "deviceID": self.device_id,
            "name": self.name,
            "model": self.model,
            "manufacturer": self.manufacturer,
            "sourceVersion": self.source_version,
            "protocolVersion": self.protocol_version,
            "pi": self.pi_uuid,
            "gid": self.pi_uuid,
            "pk": self.public_key,
            "statusFlags": self.status_flags,
            "features": self.features,
            "supportedFormats": {
                "audioStream": alac_44100_16,
                "bufferStream": buffered,
            },
            "keepAliveLowPower": True,
            "keepAliveSendStatsAsBody": True,
            "txtAirPlay": bytes(txt_bytes),
            "audioLatencies": [
                {"type": 96, "inputLatencyMicros": 0, "outputLatencyMicros": 0},
                {"type": 103, "inputLatencyMicros": 0, "outputLatencyMicros": 0},
                {
                    "type": 100,
                    "audioType": "default",
                    "inputLatencyMicros": 0,
                    "outputLatencyMicros": 0,
                },
            ],
            "displays": [],
        }


def detect_local_ipv4_addresses() -> list[str]:
    """Return active non-loopback IPv4 addresses for LAN mDNS advertisement."""
    addrs: list[str] = []
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect(("8.8.8.8", 80))
        primary = sock.getsockname()[0]
        if primary and not primary.startswith("127."):
            # Only advertise the routed adapter. Windows also resolves the
            # hostname to host-only VMware, Hyper-V and WSL interfaces.
            return [primary]
    except OSError:
        pass
    finally:
        sock.close()

    try:
        hostname = socket.gethostname()
        for info in socket.getaddrinfo(hostname, None, socket.AF_INET):
            ip = info[4][0]
            if ip and not ip.startswith(("127.", "169.254.")) and ip not in addrs:
                addrs.append(ip)
    except OSError:
        pass

    return addrs or ["127.0.0.1"]


class AirPlayAdvertiser:
    """Publishes ``_airplay._tcp`` and ``_raop._tcp`` records via Zeroconf."""

    def __init__(self, descriptor: ReceiverDescriptor, addresses: list[str] | None = None) -> None:
        self.descriptor = descriptor
        self._addresses = addresses
        self._zc: AsyncZeroconf | None = None
        self._bonjour = None
        self._services: list[ServiceInfo] = []
        self._announcements: list[asyncio.Future] = []
        self._active_addresses: list[str] = []
        self._lock = asyncio.Lock()

    @property
    def address(self) -> str:
        return self._active_addresses[0] if self._active_addresses else "127.0.0.1"

    def _build_services(self) -> list[ServiceInfo]:
        ips = self._active_addresses or self._addresses or detect_local_ipv4_addresses()
        packed = [socket.inet_aton(ip) for ip in ips]
        server_host = f"airdows-{self.descriptor.device_id.replace(':', '').lower()}.local."

        services = [
            ServiceInfo(
                "_airplay._tcp.local.",
                f"{self.descriptor.name}._airplay._tcp.local.",
                addresses=packed,
                port=self.descriptor.port,
                properties=self.descriptor.airplay_txt(),
                server=server_host,
            )
        ]
        if self.descriptor.quality_mode == QualityMode.CLASSIC:
            services.clear()
        if self.descriptor.enable_raop:
            mac_compact = self.descriptor.device_id.replace(":", "").upper()
            services.append(
                ServiceInfo(
                    "_raop._tcp.local.",
                    f"{mac_compact}@{self.descriptor.name}._raop._tcp.local.",
                    addresses=packed,
                    port=self.descriptor.port,
                    properties=self.descriptor.raop_txt(),
                    server=server_host,
                )
            )
        return services

    async def start(self) -> None:
        """Let Bonjour own mDNS on PCs that already use it, otherwise use Zeroconf."""
        self._active_addresses = self._addresses or detect_local_ipv4_addresses()
        if sys.platform == "win32" and self.address != "127.0.0.1":
            from .windows.bonjour import BonjourRegistration

            try:
                self._bonjour = BonjourRegistration(self.address, self._build_services())
            except (OSError, AttributeError) as exc:
                log.info("System Bonjour unavailable (%s). Using built-in discovery.", exc)
            else:
                log.info(
                    "Advertising '%s' through Windows Bonjour on %s", self.descriptor.name, self.address
                )
                return
        self._zc = AsyncZeroconf(interfaces=self._active_addresses)
        for svc in self._build_services():
            announcement = await self._zc.async_register_service(svc, allow_name_change=True)
            self._announcements.append(asyncio.ensure_future(announcement))
            self._services.append(svc)
        log.info(
            "Advertising AirPlay audio '%s' on port %d (%s)",
            self.descriptor.name,
            self.descriptor.port,
            ", ".join(self._active_addresses),
        )

    async def update(self, descriptor: ReceiverDescriptor, addresses: list[str] | None = None) -> None:
        """Re-register mDNS records cleanly after rename or config change."""
        async with self._lock:
            self.descriptor = descriptor
            if addresses is not None:
                self._addresses = addresses
            await self.stop()
            await self.start()

    async def stop(self) -> None:
        """Unregister all mDNS records and shut down Zeroconf."""
        if self._bonjour is not None:
            self._bonjour.close()
            self._bonjour = None
        if self._zc is None:
            return
        try:
            # Zeroconf registration and withdrawal each return a second awaitable.
            # Finish sending goodbye packets before closing the underlying sockets.
            for task in self._announcements:
                task.cancel()
            await asyncio.gather(*self._announcements, return_exceptions=True)
            self._announcements.clear()
            goodbyes = []
            for svc in self._services:
                goodbyes.append(await self._zc.async_unregister_service(svc))
            await asyncio.gather(*goodbyes)
        finally:
            self._services.clear()
            await self._zc.async_close()
            self._zc = None
