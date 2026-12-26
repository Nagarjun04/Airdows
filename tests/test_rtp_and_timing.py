"""Tests for RTP ChaCha20-Poly1305 decryption, jitter buffering, TCP framing, and NTP/PTP."""

import asyncio
import struct

import pytest
from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305

from airdows.protocol.rtp import (
    AudioJitterBuffer,
    AudioPacket,
    AudioPacketDecryptor,
    BufferedAudioTcpServer,
    StreamCipherMode,
)
from airdows.protocol.timing import NtpTimingServer, PtpClockService


def _encrypt_ap2_rtp(pt: int, seq: int, ts: int, ssrc: int, payload: bytes, shk: bytes) -> bytes:
    header = struct.pack(">BBHII", 0x80, pt, seq & 0xFFFF, ts, ssrc)
    nonce_tail = (seq & 0xFFFF).to_bytes(2, "little") + b"\x00" * 6
    nonce = b"\x00\x00\x00\x00" + nonce_tail
    aad = header[4:12]
    ct_tag = ChaCha20Poly1305(shk).encrypt(nonce, payload, aad)
    return header + ct_tag + nonce_tail


def test_chacha20_poly1305_rtp_decrypt() -> None:
    shk = bytes(range(32))
    raw = _encrypt_ap2_rtp(96, 42, 123456, 0x01020304, b"audio-frame-data", shk)
    dec = AudioPacketDecryptor(StreamCipherMode.CHACHA20_POLY1305, shk)
    pkt = dec.decrypt_rtp_packet(raw)
    assert pkt is not None
    assert pkt.payload_type == 96
    assert pkt.sequence == 42
    assert pkt.timestamp == 123456
    assert pkt.payload == b"audio-frame-data"


def test_jitter_buffer_reordering_wraparound_and_flush() -> None:
    jb = AudioJitterBuffer(max_reorder_wait=5)
    seqs = [65534, 0, 65535, 1, 1, 2]  # out-of-order + wraparound + duplicate
    emitted: list[int] = []
    for seq in seqs:
        for pkt in jb.push(AudioPacket(96, False, seq, seq * 352, 1, b"x")):
            emitted.append(pkt.sequence)
    assert emitted == [65534, 65535, 0, 1, 2]

    jb.flush(until_seq=10)
    assert [p.sequence for p in jb.push(AudioPacket(96, False, 10, 3520, 1, b"y"))] == [10]


def test_buffered_tcp_length_framing_across_fragments() -> None:
    shk = bytes(range(32))
    dec = AudioPacketDecryptor(StreamCipherMode.CHACHA20_POLY1305, shk)
    received: list[AudioPacket] = []
    srv = BufferedAudioTcpServer(dec, received.append)

    rtp1 = _encrypt_ap2_rtp(103, 1, 1024, 99, b"frame-1", shk)
    rtp2 = _encrypt_ap2_rtp(103, 2, 2048, 99, b"frame-2", shk)
    wire = struct.pack(">H", len(rtp1) + 2) + rtp1 + struct.pack(">H", len(rtp2) + 2) + rtp2

    for i in range(0, len(wire), 7):
        srv.feed_bytes(wire[i : i + 7])

    assert [p.payload for p in received] == [b"frame-1", b"frame-2"]


@pytest.mark.asyncio
async def test_ntp_timing_server_and_ptp_offset() -> None:
    ntp = NtpTimingServer("127.0.0.1")
    port = await ntp.start()
    try:
        loop = asyncio.get_running_loop()
        reply_fut: asyncio.Future[bytes] = loop.create_future()

        class _Client(asyncio.DatagramProtocol):
            def datagram_received(self, data: bytes, _addr) -> None:
                if not reply_fut.done():
                    reply_fut.set_result(data)

        tr, _ = await loop.create_datagram_endpoint(_Client, remote_addr=("127.0.0.1", port))
        req = bytearray(32)
        req[0:4] = b"\x80\xd2\x00\x07"
        req[24:32] = b"\x11\x22\x33\x44\x55\x66\x77\x88"
        tr.sendto(bytes(req))
        resp = await asyncio.wait_for(reply_fut, timeout=2.0)
        assert len(resp) == 32
        assert resp[1] == 0xD3
        assert resp[8:16] == b"\x11\x22\x33\x44\x55\x66\x77\x88"
        tr.close()
    finally:
        await ntp.stop()

    ptp = PtpClockService("127.0.0.1")
    sync = bytearray(44)
    sync[0] = PtpClockService.MSG_SYNC
    struct.pack_into(">H", sync, 30, 7)
    ptp.handle_packet(319, PtpClockService.MSG_SYNC, 7, bytes(sync), "127.0.0.1")
    follow = bytearray(44)
    follow[0] = PtpClockService.MSG_FOLLOW_UP
    struct.pack_into(">H", follow, 30, 7)
    struct.pack_into(">HII", follow, 34, 0, 100, 500)
    ptp.handle_packet(320, PtpClockService.MSG_FOLLOW_UP, 7, bytes(follow), "127.0.0.1")
    assert ptp.master_offset_ns != 0
