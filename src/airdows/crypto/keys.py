"""HKDF-SHA-512 key derivations for AirPlay 2 and HAP."""

from __future__ import annotations

import hashlib
import hmac

PAIR_SETUP_SALT = b"Pair-Setup-Encrypt-Salt"
PAIR_SETUP_INFO = b"Pair-Setup-Encrypt-Info"
PAIR_SETUP_CONTROLLER_SIGN_SALT = b"Pair-Setup-Controller-Sign-Salt"
PAIR_SETUP_CONTROLLER_SIGN_INFO = b"Pair-Setup-Controller-Sign-Info"
PAIR_SETUP_ACCESSORY_SIGN_SALT = b"Pair-Setup-Accessory-Sign-Salt"
PAIR_SETUP_ACCESSORY_SIGN_INFO = b"Pair-Setup-Accessory-Sign-Info"

PAIR_VERIFY_SALT = b"Pair-Verify-Encrypt-Salt"
PAIR_VERIFY_INFO = b"Pair-Verify-Encrypt-Info"

CONTROL_SALT = b"Control-Salt"
CONTROL_READ_INFO = b"Control-Read-Encryption-Key"
CONTROL_WRITE_INFO = b"Control-Write-Encryption-Key"

EVENT_SALT = b"Events-Salt"
EVENT_READ_INFO = b"Events-Read-Encryption-Key"
EVENT_WRITE_INFO = b"Events-Write-Encryption-Key"

DATASTREAM_SALT = b"DataStream-Salt"
DATASTREAM_OUT_INFO = b"DataStream-Output-Encryption-Key"
DATASTREAM_IN_INFO = b"DataStream-Input-Encryption-Key"


def hkdf_sha512(ikm: bytes, salt: bytes, info: bytes, length: int) -> bytes:
    """Derive ``length`` bytes using RFC 5869 HKDF with HMAC-SHA-512."""
    prk = hmac.new(salt, ikm, hashlib.sha512).digest()
    out = bytearray()
    prev = b""
    counter = 1
    while len(out) < length:
        prev = hmac.new(prk, prev + info + bytes((counter,)), hashlib.sha512).digest()
        out.extend(prev)
        counter += 1
    return bytes(out[:length])


def control_channel_keys(shared_secret: bytes) -> tuple[bytes, bytes]:
    """Return receive and send keys for the accessory (labels use controller POV)."""
    read_key = hkdf_sha512(shared_secret, CONTROL_SALT, CONTROL_READ_INFO, 32)
    write_key = hkdf_sha512(shared_secret, CONTROL_SALT, CONTROL_WRITE_INFO, 32)
    return write_key, read_key


def event_channel_keys(shared_secret: bytes) -> tuple[bytes, bytes]:
    """Return ``(read_key, write_key)`` for the HAP encrypted event channel."""
    read_key = hkdf_sha512(shared_secret, EVENT_SALT, EVENT_READ_INFO, 32)
    write_key = hkdf_sha512(shared_secret, EVENT_SALT, EVENT_WRITE_INFO, 32)
    return read_key, write_key


def audio_stream_keys(secret: bytes, stream_connection_id: int) -> tuple[bytes, bytes]:
    """Derive AES-128 key and IV from a 16-byte FairPlay secret and stream ID."""
    sid = str(stream_connection_id & 0xFFFF_FFFF_FFFF_FFFF).encode("ascii")
    key = hashlib.sha512(b"AirPlayStreamKey" + sid + secret).digest()[:16]
    iv = hashlib.sha512(b"AirPlayStreamIV" + sid + secret).digest()[:16]
    return key, iv
