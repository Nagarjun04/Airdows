"""HAP pairing state machines (pair-setup, pair-verify) and encrypted framing."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305

from . import keys, tlv8
from .srp import SrpServer
from .tlv8 import Tag

STATE_M1 = 1
STATE_M2 = 2
STATE_M3 = 3
STATE_M4 = 4
STATE_M5 = 5
STATE_M6 = 6

FLAG_TRANSIENT = 0x00000010
ERR_AUTHENTICATION = 0x02
SRP_USERNAME = b"Pair-Setup"
DEFAULT_PIN = b"3939"
MAX_SECURE_BLOCK = 1024


class PairingError(Exception):
    """Raised when a HAP pairing step fails validation."""

    def __init__(self, tlv_error: int, message: str = "") -> None:
        super().__init__(message or f"Pairing error {tlv_error}")
        self.tlv_error = tlv_error


def _hap_nonce(label: bytes) -> bytes:
    return b"\x00\x00\x00\x00" + label


@dataclass
class PairSetupServer:
    """Server-side HAP pair-setup supporting both transient (M1-M4) and full PIN (M1-M6)."""

    pin: bytes = DEFAULT_PIN
    identity: Ed25519PrivateKey | None = None
    device_id: bytes = b""
    _srp: SrpServer | None = None
    _session_key: bytes = b""
    _client_flags: bytes | None = None
    transient: bool = False
    pairing_secret: bytes | None = None
    controller_id: bytes | None = None
    controller_ltpk: bytes | None = None
    completed: bool = False

    def handle(self, body: bytes) -> bytes:
        """Process a TLV8 pair-setup payload and return the TLV8 reply."""
        tlv = tlv8.decode(body)
        state = int.from_bytes(tlv.get(Tag.STATE, b""), "little")
        if state == STATE_M1:
            return self._handle_m1(tlv)
        if state == STATE_M3:
            return self._handle_m3(tlv)
        if state == STATE_M5:
            return self._handle_m5(tlv)
        raise PairingError(ERR_AUTHENTICATION, f"Unexpected pair-setup state: {state}")

    def _handle_m1(self, tlv: dict[int, bytes]) -> bytes:
        self._session_key = b""
        self.controller_id = self.controller_ltpk = self.pairing_secret = None
        self.completed = False
        self._client_flags = tlv.get(Tag.FLAGS)
        flags = int.from_bytes(self._client_flags or b"\x00", "little")
        self.transient = bool(flags & FLAG_TRANSIENT)
        self._srp = SrpServer(SRP_USERNAME, self.pin)
        reply: dict[int, bytes] = {
            Tag.STATE: bytes((STATE_M2,)),
            Tag.PUBLIC_KEY: self._srp.public,
            Tag.SALT: self._srp.salt,
        }
        # Echo client flags so bit-9 agreement lets iOS proceed to M5 when expected.
        if self._client_flags:
            reply[Tag.FLAGS] = self._client_flags
        return tlv8.encode(reply)

    def _handle_m3(self, tlv: dict[int, bytes]) -> bytes:
        if self._srp is None or self._session_key:
            raise PairingError(ERR_AUTHENTICATION, "Received M3 before M1")
        try:
            self._srp.set_client_public(tlv[Tag.PUBLIC_KEY])
            proof_m2 = self._srp.verify_proof(tlv[Tag.PROOF])
        except (KeyError, ValueError, OverflowError) as exc:
            self._srp = None
            raise PairingError(ERR_AUTHENTICATION, f"SRP verification failed: {exc}") from exc

        self._session_key = self._srp.session_key
        if self.transient:
            self.pairing_secret = self._session_key
            self.completed = True
        return tlv8.encode({Tag.STATE: bytes((STATE_M4,)), Tag.PROOF: proof_m2})

    def _handle_m5(self, tlv: dict[int, bytes]) -> bytes:
        if not self._session_key or self.transient or self.completed:
            raise PairingError(ERR_AUTHENTICATION, "Unexpected pair-setup M5")
        if self.identity is None:
            raise PairingError(ERR_AUTHENTICATION, "Missing accessory identity for M5/M6")
        enc_key = keys.hkdf_sha512(self._session_key, keys.PAIR_SETUP_SALT, keys.PAIR_SETUP_INFO, 32)
        try:
            plaintext = ChaCha20Poly1305(enc_key).decrypt(
                _hap_nonce(b"PS-Msg05"), tlv[Tag.ENCRYPTED_DATA], None
            )
        except Exception as exc:
            raise PairingError(ERR_AUTHENTICATION, "Pair-setup M5 decryption failed") from exc

        sub = tlv8.decode(plaintext)
        try:
            ctrl_id = sub[Tag.IDENTIFIER]
            ctrl_ltpk = sub[Tag.PUBLIC_KEY]
            ctrl_sig = sub[Tag.SIGNATURE]
        except KeyError as exc:
            raise PairingError(ERR_AUTHENTICATION, "Pair-setup M5 missing identity fields") from exc

        ctrl_x = keys.hkdf_sha512(
            self._session_key,
            keys.PAIR_SETUP_CONTROLLER_SIGN_SALT,
            keys.PAIR_SETUP_CONTROLLER_SIGN_INFO,
            32,
        )
        try:
            Ed25519PublicKey.from_public_bytes(ctrl_ltpk).verify(ctrl_sig, ctrl_x + ctrl_id + ctrl_ltpk)
        except Exception as exc:
            raise PairingError(ERR_AUTHENTICATION, "Pair-setup M5 signature invalid") from exc

        self.controller_id = ctrl_id
        self.controller_ltpk = ctrl_ltpk

        acc_ltpk = self.identity.public_key().public_bytes_raw()
        acc_x = keys.hkdf_sha512(
            self._session_key,
            keys.PAIR_SETUP_ACCESSORY_SIGN_SALT,
            keys.PAIR_SETUP_ACCESSORY_SIGN_INFO,
            32,
        )
        acc_sig = self.identity.sign(acc_x + self.device_id + acc_ltpk)
        acc_sub = tlv8.encode(
            {
                Tag.IDENTIFIER: self.device_id,
                Tag.PUBLIC_KEY: acc_ltpk,
                Tag.SIGNATURE: acc_sig,
            }
        )
        encrypted = ChaCha20Poly1305(enc_key).encrypt(_hap_nonce(b"PS-Msg06"), acc_sub, None)
        self.completed = True
        return tlv8.encode({Tag.STATE: bytes((STATE_M6,)), Tag.ENCRYPTED_DATA: encrypted})


@dataclass
class PairVerifyServer:
    """Server-side HAP pair-verify establishing an ephemeral Curve25519 shared secret."""

    identity: Ed25519PrivateKey
    device_id: bytes
    peer_resolver: Callable[[bytes], bytes | None] = field(default=lambda _cid: None)
    _eph_priv: X25519PrivateKey | None = None
    _eph_pub: bytes = b""
    _peer_eph_pub: bytes = b""
    verified_key: bytes | None = None
    _verify_key: bytes = b""
    shared_secret: bytes | None = None
    completed: bool = False

    def handle(self, body: bytes) -> bytes:
        """Process a TLV8 pair-verify payload and return the TLV8 reply."""
        tlv = tlv8.decode(body)
        state = int.from_bytes(tlv.get(Tag.STATE, b""), "little")
        if state == STATE_M1:
            return self._handle_m1(tlv)
        if state == STATE_M3:
            return self._handle_m3(tlv)
        raise PairingError(ERR_AUTHENTICATION, f"Unexpected pair-verify state: {state}")

    def _handle_m1(self, tlv: dict[int, bytes]) -> bytes:
        try:
            self.verified_key = None
            self.completed = False
            self._peer_eph_pub = tlv[Tag.PUBLIC_KEY]
        except KeyError as exc:
            raise PairingError(ERR_AUTHENTICATION, "Pair-verify M1 missing public key") from exc
        self._eph_priv = X25519PrivateKey.generate()
        self._eph_pub = self._eph_priv.public_key().public_bytes_raw()
        shared = self._eph_priv.exchange(X25519PublicKey.from_public_bytes(self._peer_eph_pub))
        self.shared_secret = shared
        self._verify_key = keys.hkdf_sha512(shared, keys.PAIR_VERIFY_SALT, keys.PAIR_VERIFY_INFO, 32)
        signature = self.identity.sign(self._eph_pub + self.device_id + self._peer_eph_pub)
        sub = tlv8.encode({Tag.IDENTIFIER: self.device_id, Tag.SIGNATURE: signature})
        encrypted = ChaCha20Poly1305(self._verify_key).encrypt(_hap_nonce(b"PV-Msg02"), sub, None)
        return tlv8.encode(
            {
                Tag.STATE: bytes((STATE_M2,)),
                Tag.PUBLIC_KEY: self._eph_pub,
                Tag.ENCRYPTED_DATA: encrypted,
            }
        )

    def _handle_m3(self, tlv: dict[int, bytes]) -> bytes:
        if not self._verify_key:
            raise PairingError(ERR_AUTHENTICATION, "Received pair-verify M3 before M1")
        try:
            plain = ChaCha20Poly1305(self._verify_key).decrypt(
                _hap_nonce(b"PV-Msg03"), tlv[Tag.ENCRYPTED_DATA], None
            )
        except Exception as exc:
            raise PairingError(ERR_AUTHENTICATION, "Pair-verify M3 decryption failed") from exc

        sub = tlv8.decode(plain)
        peer_id = sub.get(Tag.IDENTIFIER, b"")
        peer_pub = self.peer_resolver(peer_id)
        if peer_pub is None:
            raise PairingError(ERR_AUTHENTICATION, "Unknown controller")
        signed = self._peer_eph_pub + peer_id + self._eph_pub
        try:
            Ed25519PublicKey.from_public_bytes(peer_pub).verify(sub[Tag.SIGNATURE], signed)
        except Exception as exc:
            raise PairingError(ERR_AUTHENTICATION, "Pair-verify peer signature invalid") from exc

        self.verified_key = peer_pub
        self.completed = True
        return tlv8.encode({Tag.STATE: bytes((STATE_M4,))})


class SecureChannel:
    """Length-prefixed ChaCha20-Poly1305 encrypted framing for HAP control/event channels."""

    def __init__(self, read_key: bytes, write_key: bytes) -> None:
        self._read = ChaCha20Poly1305(read_key)
        self._write = ChaCha20Poly1305(write_key)
        self._read_counter = 0
        self._write_counter = 0
        self._buf = bytearray()

    @staticmethod
    def _nonce(counter: int) -> bytes:
        return b"\x00\x00\x00\x00" + counter.to_bytes(8, "little")

    def encrypt(self, plaintext: bytes) -> bytes:
        """Encrypt and frame an outbound message in 1 KiB HAP blocks."""
        out = bytearray()
        if not plaintext:
            aad = b"\x00\x00"
            ct = self._write.encrypt(self._nonce(self._write_counter), b"", aad)
            self._write_counter += 1
            return aad + ct
        for offset in range(0, len(plaintext), MAX_SECURE_BLOCK):
            block = plaintext[offset : offset + MAX_SECURE_BLOCK]
            aad = len(block).to_bytes(2, "little")
            ct = self._write.encrypt(self._nonce(self._write_counter), block, aad)
            self._write_counter += 1
            out.extend(aad)
            out.extend(ct)
        return bytes(out)

    def feed(self, data: bytes) -> list[bytes]:
        """Decrypt any complete frames buffered so far."""
        self._buf.extend(data)
        blocks: list[bytes] = []
        while len(self._buf) >= 2:
            length = int.from_bytes(self._buf[:2], "little")
            frame_end = 2 + length + 16
            if len(self._buf) < frame_end:
                break
            aad = bytes(self._buf[:2])
            ct = bytes(self._buf[2:frame_end])
            plain = self._read.decrypt(self._nonce(self._read_counter), ct, aad)
            self._read_counter += 1
            blocks.append(plain)
            del self._buf[:frame_end]
        return blocks
