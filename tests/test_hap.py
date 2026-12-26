"""Tests for HAP Pair-Setup (SRP-6a transient & persistent), Pair-Verify, and SecureChannel."""

import hashlib
import os

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305

from airdows.crypto import (
    PairingError,
    PairSetupServer,
    PairVerifyServer,
    SecureChannel,
    Tag,
    control_channel_keys,
    hkdf_sha512,
    tlv_decode,
    tlv_encode,
)
from airdows.crypto.hap import FLAG_TRANSIENT
from airdows.crypto.keys import (
    PAIR_SETUP_ACCESSORY_SIGN_INFO,
    PAIR_SETUP_ACCESSORY_SIGN_SALT,
    PAIR_SETUP_CONTROLLER_SIGN_INFO,
    PAIR_SETUP_CONTROLLER_SIGN_SALT,
    PAIR_SETUP_INFO,
    PAIR_SETUP_SALT,
    PAIR_VERIFY_INFO,
    PAIR_VERIFY_SALT,
)
from airdows.crypto.srp import WIDTH, G, N


def _H(*chunks: bytes) -> bytes:
    h = hashlib.sha512()
    for c in chunks:
        h.update(c)
    return h.digest()


def _pad(x: int) -> bytes:
    return x.to_bytes(WIDTH, "big")


def _srp_client_step(
    username: bytes, pin: bytes, salt: bytes, server_pub: bytes
) -> tuple[bytes, bytes, bytes]:
    a = int.from_bytes(os.urandom(32), "big")
    A = pow(G, a, N)
    B = int.from_bytes(server_pub, "big")
    u = int.from_bytes(_H(_pad(A), _pad(B)), "big")
    k = int.from_bytes(_H(_pad(N), _pad(G)), "big")
    x = int.from_bytes(_H(salt, _H(username + b":" + pin)), "big")
    gx = pow(G, x, N)
    S = pow((B - k * gx) % N, a + u * x, N)
    K = _H(_pad(S))
    hn = int.from_bytes(_H(_pad(N)), "big")
    hg = int.from_bytes(_H(G.to_bytes(1, "big")), "big")
    hxor = (hn ^ hg).to_bytes(64, "big")
    m1 = _H(hxor, _H(username), salt, _pad(A), _pad(B), K)
    return _pad(A), m1, K


def test_transient_pair_setup_m1_to_m4() -> None:
    server = PairSetupServer(pin=b"3939")
    m2_raw = server.handle(
        tlv_encode(
            {
                Tag.STATE: b"\x01",
                Tag.METHOD: b"\x00",
                Tag.FLAGS: FLAG_TRANSIENT.to_bytes(4, "little"),
            }
        )
    )
    m2 = tlv_decode(m2_raw)
    assert m2[Tag.STATE] == b"\x02"
    assert m2[Tag.FLAGS] == FLAG_TRANSIENT.to_bytes(4, "little")

    A_bytes, m1_proof, client_k = _srp_client_step(
        b"Pair-Setup", b"3939", m2[Tag.SALT], m2[Tag.PUBLIC_KEY]
    )
    m4_raw = server.handle(
        tlv_encode({Tag.STATE: b"\x03", Tag.PUBLIC_KEY: A_bytes, Tag.PROOF: m1_proof})
    )
    m4 = tlv_decode(m4_raw)
    assert m4[Tag.STATE] == b"\x04"
    expected_m2 = _H(A_bytes, m1_proof, client_k)
    assert m4[Tag.PROOF] == expected_m2
    assert server.completed is True
    assert server.pairing_secret == client_k


def test_pair_setup_wrong_pin_rejected() -> None:
    server = PairSetupServer(pin=b"3939")
    m2 = tlv_decode(
        server.handle(
            tlv_encode(
                {
                    Tag.STATE: b"\x01",
                    Tag.METHOD: b"\x00",
                    Tag.FLAGS: FLAG_TRANSIENT.to_bytes(4, "little"),
                }
            )
        )
    )
    A_bytes, bad_proof, _ = _srp_client_step(b"Pair-Setup", b"0000", m2[Tag.SALT], m2[Tag.PUBLIC_KEY])
    with pytest.raises(PairingError):
        server.handle(tlv_encode({Tag.STATE: b"\x03", Tag.PUBLIC_KEY: A_bytes, Tag.PROOF: bad_proof}))


def test_persistent_pair_setup_and_pair_verify_and_secure_channel() -> None:
    acc_key = Ed25519PrivateKey.generate()
    ctrl_key = Ed25519PrivateKey.generate()
    acc_id = b"AA:BB:CC:DD:EE:FF"
    ctrl_id = b"iphone-controller-1"

    setup = PairSetupServer(pin=b"3939", identity=acc_key, device_id=acc_id)
    m2 = tlv_decode(setup.handle(tlv_encode({Tag.STATE: b"\x01", Tag.METHOD: b"\x00"})))
    A_bytes, m1_proof, client_k = _srp_client_step(
        b"Pair-Setup", b"3939", m2[Tag.SALT], m2[Tag.PUBLIC_KEY]
    )
    m4 = tlv_decode(
        setup.handle(tlv_encode({Tag.STATE: b"\x03", Tag.PUBLIC_KEY: A_bytes, Tag.PROOF: m1_proof}))
    )
    assert m4[Tag.STATE] == b"\x04"
    assert not setup.completed

    enc_key = hkdf_sha512(client_k, PAIR_SETUP_SALT, PAIR_SETUP_INFO, 32)
    ctrl_x = hkdf_sha512(client_k, PAIR_SETUP_CONTROLLER_SIGN_SALT, PAIR_SETUP_CONTROLLER_SIGN_INFO, 32)
    ctrl_ltpk = ctrl_key.public_key().public_bytes_raw()
    ctrl_sig = ctrl_key.sign(ctrl_x + ctrl_id + ctrl_ltpk)
    m5_sub = tlv_encode({Tag.IDENTIFIER: ctrl_id, Tag.PUBLIC_KEY: ctrl_ltpk, Tag.SIGNATURE: ctrl_sig})
    m5_enc = ChaCha20Poly1305(enc_key).encrypt(b"\x00\x00\x00\x00PS-Msg05", m5_sub, None)

    m6 = tlv_decode(setup.handle(tlv_encode({Tag.STATE: b"\x05", Tag.ENCRYPTED_DATA: m5_enc})))
    assert m6[Tag.STATE] == b"\x06"
    assert setup.completed
    assert setup.controller_id == ctrl_id
    assert setup.controller_ltpk == ctrl_ltpk

    m6_plain = ChaCha20Poly1305(enc_key).decrypt(
        b"\x00\x00\x00\x00PS-Msg06", m6[Tag.ENCRYPTED_DATA], None
    )
    acc_sub = tlv_decode(m6_plain)
    acc_x = hkdf_sha512(client_k, PAIR_SETUP_ACCESSORY_SIGN_SALT, PAIR_SETUP_ACCESSORY_SIGN_INFO, 32)
    acc_key.public_key().verify(acc_sub[Tag.SIGNATURE], acc_x + acc_id + acc_sub[Tag.PUBLIC_KEY])

    # Now perform pair-verify with the persisted controller LTPK.
    creds = {ctrl_id: ctrl_ltpk}
    verify = PairVerifyServer(identity=acc_key, device_id=acc_id, peer_resolver=creds.get)
    cli_eph = X25519PrivateKey.generate()
    cli_eph_pub = cli_eph.public_key().public_bytes_raw()

    pv_m2 = tlv_decode(verify.handle(tlv_encode({Tag.STATE: b"\x01", Tag.PUBLIC_KEY: cli_eph_pub})))
    srv_eph_pub = pv_m2[Tag.PUBLIC_KEY]
    shared = cli_eph.exchange(X25519PublicKey.from_public_bytes(srv_eph_pub))
    verify_key = hkdf_sha512(shared, PAIR_VERIFY_SALT, PAIR_VERIFY_INFO, 32)
    pv_m2_sub = tlv_decode(
        ChaCha20Poly1305(verify_key).decrypt(
            b"\x00\x00\x00\x00PV-Msg02", pv_m2[Tag.ENCRYPTED_DATA], None
        )
    )
    acc_key.public_key().verify(pv_m2_sub[Tag.SIGNATURE], srv_eph_pub + acc_id + cli_eph_pub)

    cli_sig = ctrl_key.sign(cli_eph_pub + ctrl_id + srv_eph_pub)
    pv_m3_sub = tlv_encode({Tag.IDENTIFIER: ctrl_id, Tag.SIGNATURE: cli_sig})
    pv_m3_enc = ChaCha20Poly1305(verify_key).encrypt(b"\x00\x00\x00\x00PV-Msg03", pv_m3_sub, None)
    pv_m4 = tlv_decode(verify.handle(tlv_encode({Tag.STATE: b"\x03", Tag.ENCRYPTED_DATA: pv_m3_enc})))
    assert pv_m4[Tag.STATE] == b"\x04"
    assert verify.completed

    # Verify bidirectional SecureChannel encryption across large & split frames.
    srv_read, srv_write = control_channel_keys(shared)
    server_chan = SecureChannel(read_key=srv_read, write_key=srv_write)
    # Client POV swaps read/write keys.
    client_chan = SecureChannel(read_key=srv_write, write_key=srv_read)

    large_msg = b"A" * 70000
    wire = client_chan.encrypt(large_msg)
    assert int.from_bytes(wire[:2], "little") == 1024
    # Feed byte chunks split across boundaries.
    decoded_blocks = []
    for i in range(0, len(wire), 1337):
        decoded_blocks.extend(server_chan.feed(wire[i : i + 1337]))
    assert b"".join(decoded_blocks) == large_msg

    reply_wire = server_chan.encrypt(b"RTSP/1.0 200 OK\r\n\r\n")
    assert b"".join(client_chan.feed(reply_wire)) == b"RTSP/1.0 200 OK\r\n\r\n"
