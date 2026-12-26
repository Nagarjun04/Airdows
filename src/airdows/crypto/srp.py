"""SRP-6a (RFC 5054 3072-bit, SHA-512) server for AirPlay/HAP pair-setup."""

from __future__ import annotations

import hashlib
import hmac
import os

_N_HEX = (
    "FFFFFFFFFFFFFFFFC90FDAA22168C234C4C6628B80DC1CD129024E088A67CC74"
    "020BBEA63B139B22514A08798E3404DDEF9519B3CD3A431B302B0A6DF25F1437"
    "4FE1356D6D51C245E485B576625E7EC6F44C42E9A637ED6B0BFF5CB6F406B7ED"
    "EE386BFB5A899FA5AE9F24117C4B1FE649286651ECE45B3DC2007CB8A163BF05"
    "98DA48361C55D39A69163FA8FD24CF5F83655D23DCA3AD961C62F356208552BB"
    "9ED529077096966D670C354E4ABC9804F1746C08CA18217C32905E462E36CE3B"
    "E39E772C180E86039B2783A2EC07A28FB5C55DF06F4C52C9DE2BCBF695581718"
    "3995497CEA956AE515D2261898FA051015728E5A8AAAC42DAD33170D04507A33"
    "A85521ABDF1CBA64ECFB850458DBEF0A8AEA71575D060C7DB3970F85A6E1E4C7"
    "ABF5AE8CDB0933D71E8C94E04A25619DCEE3D2261AD2EE6BF12FFA06D98A0864"
    "D87602733EC86A64521F2B18177B200CBBE117577A615D6C770988C0BAD946E2"
    "08E24FA074E5AB3143DB5BFCE0FD108E4B82D120A93AD2CAFFFFFFFFFFFFFFFF"
)

N = int(_N_HEX, 16)
G = 5
WIDTH = (N.bit_length() + 7) // 8
_G_MIN_BYTES = G.to_bytes((G.bit_length() + 7) // 8, "big")


def _sha512(*chunks: bytes) -> bytes:
    h = hashlib.sha512()
    for chunk in chunks:
        h.update(chunk)
    return h.digest()


def _pad(val: int) -> bytes:
    return val.to_bytes(WIDTH, "big")


def _to_int(raw: bytes) -> int:
    return int.from_bytes(raw, "big")


class SrpServer:
    """Accessory-side SRP-6a verifier using AirPlay/HAP asymmetric ``g`` padding."""

    def __init__(
        self,
        username: bytes,
        password: bytes,
        *,
        salt: bytes | None = None,
        secret_b: int | None = None,
    ) -> None:
        self.username = username
        self.salt = salt if salt is not None else os.urandom(16)
        x = _to_int(_sha512(self.salt, _sha512(username + b":" + password)))
        self.verifier = pow(G, x, N)
        # AirPlay/iOS uses PAD(g) for k, and minimal g for H(g) in the proof.
        self.k = _to_int(_sha512(_pad(N), _pad(G)))
        self._b = secret_b if secret_b is not None else _to_int(os.urandom(32))
        self.B = (self.k * self.verifier + pow(G, self._b, N)) % N
        self._A: int | None = None
        self._K: bytes | None = None
        self._expected_m1: bytes | None = None

    @property
    def public(self) -> bytes:
        return _pad(self.B)

    @property
    def session_key(self) -> bytes:
        if self._K is None:
            raise RuntimeError("set_client_public must be called first")
        return self._K

    def set_client_public(self, client_public: bytes | int) -> None:
        """Compute shared session key and expected M1 proof from client public A."""
        a_int = client_public if isinstance(client_public, int) else _to_int(client_public)
        if a_int % N == 0:
            raise ValueError("Invalid SRP client public value A")
        self._A = a_int
        u = _to_int(_sha512(_pad(a_int), _pad(self.B)))
        shared_s = pow(a_int * pow(self.verifier, u, N), self._b, N)
        self._K = _sha512(_pad(shared_s))

        hn = _to_int(_sha512(_pad(N)))
        hg = _to_int(_sha512(_G_MIN_BYTES))
        hxor = (hn ^ hg).to_bytes(64, "big")
        self._expected_m1 = _sha512(
            hxor,
            _sha512(self.username),
            self.salt,
            _pad(a_int),
            _pad(self.B),
            self._K,
        )

    def verify_proof(self, client_m1: bytes) -> bytes:
        """Validate client proof M1 and return server proof M2."""
        if self._expected_m1 is None or self._A is None or self._K is None:
            raise RuntimeError("set_client_public must be called first")
        if not hmac.compare_digest(client_m1, self._expected_m1):
            raise ValueError("SRP client proof mismatch")
        return _sha512(_pad(self._A), client_m1, self._K)
