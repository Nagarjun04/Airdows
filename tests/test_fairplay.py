"""Tests for FairPlay handshake replies and AES-128-CBC audio decryption."""

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from airdows.crypto.fairplay import FairPlayContext, decrypt_aes_cbc_packet


def test_fairplay_phase1_and_phase2_replies() -> None:
    ctx = FairPlayContext()
    p1_req = bytes.fromhex("46504c590301010000000004020002bb")
    p1_resp = ctx.handle_fp_setup(p1_req)
    assert len(p1_resp) == 142
    assert p1_resp[:4] == b"FPLY"
    assert p1_resp[12:14] == b"\x02\x02"

    tail = bytes(range(20))
    p2_req = bytes.fromhex("46504c5903010300") + b"\x00" * (164 - 8 - 20) + tail
    p2_resp = ctx.handle_fp_setup(p2_req)
    assert len(p2_resp) == 32
    assert p2_resp[:12] == bytes.fromhex("46504c590301040000000014")
    assert p2_resp[12:] == tail


def test_aes_cbc_packet_decrypt_preserves_unaligned_tail() -> None:
    key = bytes(range(16))
    iv = bytes(range(16, 32))
    plaintext = b"0123456789ABCDEF" * 2 + b"tail!"  # 37 bytes (5 unaligned tail)
    enc = Cipher(algorithms.AES(key), modes.CBC(iv)).encryptor()
    ciphertext = enc.update(plaintext[:32]) + enc.finalize() + plaintext[32:]
    assert decrypt_aes_cbc_packet(ciphertext, key, iv) == plaintext
