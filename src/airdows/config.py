"""Persistent configuration management for Airdows."""

from __future__ import annotations

import hashlib
import json
import os
import socket
import tempfile
import threading
import uuid
from copy import deepcopy
from dataclasses import asdict, dataclass, field
from enum import StrEnum
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

_WRITE_LOCK = threading.RLock()
_PRIVATE_FIELDS = (
    "identity_seed_hex",
    "credentials",
    "pin_code",
    "require_pin",
    "trusted_only",
    "trusted_networks",
    "trusted_controllers",
    "ask_before_play",
    "allow_handoff",
    "lock_receiver",
)
_PROTECTED = "dpapi-v1:"


def _read_settings(raw):
    if not isinstance(raw, dict):
        raise ValueError("Expected a settings object")
    # Older readers must reject protected files instead of starting with an
    # open identity. Use the old seed field as the versioned envelope.
    token = raw.get("identity_seed_hex", "")
    if not isinstance(token, str):
        raise ValueError("Invalid receiver identity")
    if "protection" in raw or token.startswith(_PROTECTED):
        if os.name != "nt" or raw.get("protection") != 1 or not token.startswith(_PROTECTED):
            raise ValueError("Incompatible settings protection")
        from .windows.protection import unprotect

        private = unprotect(token[len(_PROTECTED) :])
        if private.keys() != set(_PRIVATE_FIELDS) or not private.get("identity_seed_hex"):
            raise ValueError("Incomplete private settings")
        raw.update(private)
    for name in (
        "require_pin",
        "ask_before_play",
        "trusted_only",
        "lock_receiver",
        "allow_handoff",
        "private_listening",
        "link_windows_volume",
    ):
        if name in raw and type(raw[name]) is not bool:
            raise ValueError("Invalid access or privacy preference")
    pin = raw.get("pin_code", "3939")
    if not isinstance(pin, str) or (
        raw.get("require_pin")
        and (len(pin) != 4 or not pin.isascii() or not pin.isdigit() or pin == "3939")
    ):
        raise ValueError("Invalid PIN settings")
    if not isinstance(raw.get("credentials", {}), dict):
        raise ValueError("Invalid pairing data")
    if "port" in raw and (type(raw["port"]) is not int or not 0 <= raw["port"] <= 65535):
        raise ValueError("Invalid control port")
    return raw


class QualityMode(StrEnum):
    AUTOMATIC = "Automatic"
    PREFER = "Prefer Lossless"
    CLASSIC = "Classic Lossless"


def default_config_dir() -> Path:
    """Return the per-user application data directory for Airdows."""
    appdata = os.environ.get("APPDATA")
    if appdata:
        return Path(appdata) / "Airdows"
    return Path.home() / ".airdows"


def default_speaker_name() -> str:
    """Return a clean default AirPlay speaker name based on the PC hostname."""
    host = socket.gethostname().strip() or "Windows PC"
    if host.lower().endswith(".local"):
        host = host[:-6]
    return normalize_speaker_name(f"Airdows ({host})")


def normalize_speaker_name(name: str) -> str:
    # A DNS-SD label can contain 63 bytes, including RAOP's 12 hex digits + @.
    name = " ".join(name.replace("\0", "").split())
    return name.encode("utf-8")[:50].decode("utf-8", "ignore").strip(" .") or "Airdows"


def _derive_device_id(seed_bytes: bytes) -> str:
    digest = hashlib.sha256(b"airdows-mac:" + seed_bytes).digest()
    raw = bytearray(digest[:6])
    # Locally administered unicast MAC address.
    raw[0] = (raw[0] & 0xFE) | 0x02
    return ":".join(f"{b:02X}" for b in raw)


@dataclass
class AirdowsConfig:
    """Runtime and persisted settings for the AirPlay audio receiver."""

    speaker_name: str = field(default_factory=default_speaker_name)
    port: int = 7000
    bind_address: str = "0.0.0.0"
    device_id: str = ""
    pi_uuid: str = ""
    identity_seed_hex: str = field(default="", repr=False)
    credentials: dict[str, str] = field(default_factory=dict, repr=False)
    output_device: str | None = None
    latency_offset_ms: int = 0
    buffer_ms: int = 180
    master_volume: float = 1.0
    link_windows_volume: bool = True
    pin_code: str = field(default="3939", repr=False)
    require_pin: bool = False
    enable_ptp: bool = True
    enable_raop: bool = True
    quality_mode: QualityMode = QualityMode.AUTOMATIC
    eq_db: list[int] = field(default_factory=lambda: [0] * 10)
    eq_bypass: bool = False
    boost_db: int = 0
    eq_preamp_db: int = 0
    exclusive: bool = False
    buffer_mode: str = "Standard"
    volume_limit: int = 100
    channel: str = "Stereo"
    favourite_outputs: list[str] = field(default_factory=list)
    follow_headphones: bool = False
    rooms: dict[str, dict] = field(default_factory=dict, repr=False)
    sync_role: str = "Independent"
    reference_ip: str = field(default="", repr=False)
    theme: str = "System"
    icon_style: str = "Green"
    visualizer: bool = False
    always_on_top: bool = False
    notifications: bool = False
    private_listening: bool = False
    ask_before_play: bool = False
    lock_receiver: bool = False
    trusted_only: bool = False
    trusted_networks: list[str] = field(default_factory=list, repr=False)
    trusted_controllers: list[str] = field(default_factory=list, repr=False)
    auto_updates: bool = False
    auto_download: bool = False
    original: bool = False
    normalize: bool = False
    dynamic_bass: bool = False
    crossfeed: bool = False
    parametric: list = field(default_factory=list)
    sound_profiles: dict = field(default_factory=dict, repr=False)
    active_profile: str = ""
    base_tuning: dict = field(default_factory=dict, repr=False)
    follow_default: bool = False
    allow_handoff: bool = False
    shortcuts: dict = field(default_factory=dict)
    idle_minutes: int = 0
    desktop_widget: bool = False
    backdrop: str = "Mica"

    def tuning(self):
        return {
            key: deepcopy(getattr(self, key))
            for key in (
                "eq_db",
                "eq_preamp_db",
                "eq_bypass",
                "parametric",
                "normalize",
                "dynamic_bass",
                "crossfeed",
            )
        }

    def load_tuning(self, values):
        # Only the explicitly supported sound settings can be recalled by a device.
        for key in self.tuning():
            if key in values:
                setattr(self, key, values[key])
        self.validate_sound()

    def activate_profile(self, name):
        if self.active_profile == name and name in self.sound_profiles:
            return False
        if self.active_profile:
            self.load_tuning(self.base_tuning)
            self.active_profile = ""
            self.base_tuning = {}
        if name and name in self.sound_profiles:
            self.base_tuning = self.tuning()
            self.load_tuning(self.sound_profiles[name])
            self.active_profile = name
        return True

    def validate_sound(self):
        if not isinstance(self.parametric, list):
            self.parametric = []
        self.parametric = [
            list(b)
            for b in self.parametric[:6]
            if isinstance(b, (list, tuple))
            and len(b) == 3
            and all(type(v) in (int, float) for v in b)
            and 20 <= b[0] <= 20000
            and -12 <= b[1] <= 12
            and 0.2 <= b[2] <= 10
        ]
        for key in ("normalize", "dynamic_bass", "crossfeed", "eq_bypass"):
            setattr(self, key, getattr(self, key) is True)
        if (
            not isinstance(self.eq_db, list)
            or len(self.eq_db) != 10
            or any(type(v) is not int or not -12 <= v <= 12 for v in self.eq_db)
        ):
            self.eq_db = [0] * 10
        if type(self.eq_preamp_db) is not int:
            self.eq_preamp_db = 0
        self.eq_preamp_db = max(-12, min(0, self.eq_preamp_db))

    def __post_init__(self):
        self.validate_sound()
        if type(self.master_volume) not in (float, int) or not 0 <= self.master_volume <= 1:
            self.master_volume = 0.0
        if type(self.buffer_ms) is not int or not 1 <= self.buffer_ms <= 3000:
            self.buffer_ms = 180
        if type(self.latency_offset_ms) is not int or not 0 <= self.latency_offset_ms <= 1500:
            self.latency_offset_ms = 0
        if not isinstance(self.output_device, str):
            self.output_device = None
        if not isinstance(self.reference_ip, str):
            self.reference_ip = ""
        if not isinstance(self.sound_profiles, dict):
            self.sound_profiles = {}
        self.sound_profiles = {
            name: v
            for name, v in self.sound_profiles.items()
            if isinstance(name, str) and isinstance(v, dict)
        }
        if self.active_profile and isinstance(self.base_tuning, dict):
            self.load_tuning(self.base_tuning)
        self.base_tuning = {}
        self.active_profile = ""
        if not isinstance(self.shortcuts, dict):
            self.shortcuts = {}
        if type(self.idle_minutes) is not int or not 0 <= self.idle_minutes <= 180:
            self.idle_minutes = 0
        if self.backdrop not in ("Solid", "Mica", "Acrylic"):
            self.backdrop = "Solid"
        for key in (
            "auto_updates",
            "auto_download",
            "allow_handoff",
            "desktop_widget",
            "follow_default",
            "original",
        ):
            setattr(self, key, getattr(self, key) is True)
        if not isinstance(self.rooms, dict):
            self.rooms = {}
        self.rooms = {
            name: room
            for name, room in self.rooms.items()
            if isinstance(name, str)
            and isinstance(room, dict)
            and "output_device" in room
            and isinstance(room["output_device"], str | None)
            and isinstance(room.get("master_volume"), float | int)
            and 0 <= room["master_volume"] <= 1
            and isinstance(room.get("latency_offset_ms"), int)
            and 0 <= room["latency_offset_ms"] <= 1500
            and room.get("channel") in ("Stereo", "Left", "Right")
            and room.get("sync_role") in ("Reference", "Follow", "Independent")
            and isinstance(room.get("reference_ip"), str)
        }
        for key in ("trusted_networks", "trusted_controllers", "favourite_outputs"):
            items = getattr(self, key)
            if not isinstance(items, list) or any(not isinstance(item, str) for item in items):
                setattr(self, key, [])
        if type(self.boost_db) is not int or self.boost_db not in (0, 3, 6, 9, 12):
            self.boost_db = 0
        self.volume_limit = max(0, min(100, self.volume_limit)) if type(self.volume_limit) is int else 0
        if self.channel not in ("Stereo", "Left", "Right"):
            self.channel = "Stereo"
        if self.buffer_mode not in ("Standard", "Adaptive", "Low latency"):
            self.buffer_mode = "Standard"
        if self.sync_role not in ("Independent", "Reference", "Follow"):
            self.sync_role = "Independent"
        try:
            self.quality_mode = QualityMode(self.quality_mode)
        except ValueError:
            self.quality_mode = QualityMode.AUTOMATIC
        if self.quality_mode == QualityMode.CLASSIC and (self.require_pin or not self.enable_raop):
            self.quality_mode = QualityMode.AUTOMATIC

    def ensure_identity(self) -> Ed25519PrivateKey:
        """Ensure an Ed25519 keypair, MAC device ID, and UUID exist; return private key."""
        if not self.identity_seed_hex:
            key = Ed25519PrivateKey.generate()
            self.identity_seed_hex = key.private_bytes_raw().hex()
        else:
            key = Ed25519PrivateKey.from_private_bytes(bytes.fromhex(self.identity_seed_hex))

        if not self.device_id:
            self.device_id = _derive_device_id(bytes.fromhex(self.identity_seed_hex))
        if not self.pi_uuid:
            self.pi_uuid = str(uuid.uuid5(uuid.NAMESPACE_DNS, f"airdows:{self.device_id}"))
        self.speaker_name = normalize_speaker_name(self.speaker_name or default_speaker_name())
        return key

    def credential_map(self) -> dict[bytes, bytes]:
        """Return stored controller LTPKs keyed by raw controller ID bytes."""
        out: dict[bytes, bytes] = {}
        for cid_hex, ltpk_hex in self.credentials.items():
            try:
                out[bytes.fromhex(cid_hex)] = bytes.fromhex(ltpk_hex)
            except (ValueError, TypeError):
                continue
        return out

    def add_credential(self, controller_id: bytes, ltpk: bytes) -> None:
        """Record a paired controller Ed25519 public key."""
        self.credentials[controller_id.hex()] = ltpk.hex()

    @classmethod
    def load(cls, path: Path | None = None) -> AirdowsConfig:
        """Load configuration from disk or initialize defaults."""
        target = path or (default_config_dir() / "config.json")
        if target.exists():
            try:
                raw = _read_settings(json.loads(target.read_text(encoding="utf-8")))
                known = {f.name for f in cls.__dataclass_fields__.values()}
                filtered = {k: v for k, v in raw.items() if k in known}
                cfg = cls(**filtered)
                cfg.ensure_identity()
                return cfg
            except (OSError, ValueError, TypeError, AttributeError, OverflowError, RecursionError):
                raise ValueError(f"Cannot read settings. Check {target}") from None
        cfg = cls()
        cfg.ensure_identity()
        return cfg

    def change_and_save(self, **changes):
        """Serialize access changes with other writes. Undo a failed save."""
        with _WRITE_LOCK:
            previous = {key: getattr(self, key) for key in changes}
            try:
                for key, value in changes.items():
                    setattr(self, key, value)
                self.save()
            except Exception:
                for key, value in previous.items():
                    setattr(self, key, value)
                raise

    def save(self, path: Path | None = None, *, legacy=False) -> Path:
        """Serialize concurrent callers so an older snapshot can't replace a newer one."""
        with _WRITE_LOCK:
            return self._write(path, legacy)

    def _write(self, path, legacy):
        """Protect private fields before writing even the temporary file."""
        target = path or (default_config_dir() / "config.json")
        self.ensure_identity()
        data = asdict(self)
        if os.name == "nt" and not legacy:
            from .windows.protection import protect

            private = {name: data.pop(name) for name in _PRIVATE_FIELDS}
            data["identity_seed_hex"] = _PROTECTED + protect(private)
            data["protection"] = 1
        target.parent.mkdir(parents=True, exist_ok=True)
        # Multiple threads can persist settings. Give each writer its own file
        # in the destination directory and close it before a Windows replace.
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=target.parent, prefix=".airdows-", delete_on_close=False
        ) as stream:
            json.dump(data, stream, indent=2, allow_nan=False)
            stream.close()
            Path(stream.name).replace(target)
        return target
