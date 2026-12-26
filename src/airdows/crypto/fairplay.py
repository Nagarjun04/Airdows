"""FairPlay SAP handshake and stream key decryption helpers."""

from __future__ import annotations

import logging
from dataclasses import dataclass

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from pylibairplay.fairplay_v1 import phase1_reply, phase2_reply
from pylibairplay.fp_setup import decrypt_ekey_full

from .keys import audio_stream_keys

log = logging.getLogger("airdows.crypto.fairplay")


@dataclass
class FairPlayContext:
    """Tracks ``/fp-setup`` phase-1 and phase-2 state for FairPlay ekey decryption."""

    last_phase1: bytes | None = None
    last_phase2: bytes | None = None

    def handle_fp_setup(self, body: bytes) -> bytes:
        """Process a FairPlay ``/fp-setup`` request and return the reply bytes."""
        if len(body) > 6 and body[:4] == b"FPLY":
            phase = body[6]
            if phase == 0x01:
                self.last_phase1 = body
                reply = phase1_reply(body)
                if not reply:
                    log.warning("Unknown FairPlay phase-1 selector (len=%d)", len(body))
                return reply
            if phase == 0x03:
                self.last_phase2 = body
                return phase2_reply(body)
        return phase1_reply(body) or phase2_reply(body)

    def decrypt_ekey(self, ekey: bytes) -> bytes | None:
        """Recover the 16-byte FairPlay secret from a SETUP ``ekey`` blob."""
        if not ekey or not self.last_phase1 or not self.last_phase2:
            return None
        secret = decrypt_ekey_full(self.last_phase1, self.last_phase2, ekey)
        if len(secret) != 16:
            log.warning("Unexpected FairPlay decrypted secret length: %d", len(secret))
            return None
        return secret

    def derive_audio_aes_cbc(
        self, ekey: bytes, eiv: bytes | None, stream_connection_id: int
    ) -> tuple[bytes, bytes] | None:
        """Return ``(aes_key, iv)`` from FairPlay ``ekey``/``eiv`` if available."""
        secret = self.decrypt_ekey(ekey)
        if secret is None:
            return None
        if eiv and len(eiv) == 16:
            # AirPlay 2 FairPlay audio uses SHA-512 derived key when scid is set,
            # or direct 16-byte secret with eiv depending on stream type.
            if stream_connection_id:
                key, _derived_iv = audio_stream_keys(secret, stream_connection_id)
                return key, eiv
            return secret, eiv
        return audio_stream_keys(secret, stream_connection_id)


def decrypt_aes_cbc_packet(payload: bytes, key: bytes, iv: bytes) -> bytes:
    """Decrypt AirPlay audio payload with AES-128-CBC (trailing <16B left unencrypted)."""
    aligned = (len(payload) // 16) * 16
    if aligned == 0:
        return payload
    decryptor = Cipher(algorithms.AES(key), modes.CBC(iv)).decryptor()
    clear = decryptor.update(payload[:aligned]) + decryptor.finalize()
    if aligned < len(payload):
        return clear + payload[aligned:]
    return clear
