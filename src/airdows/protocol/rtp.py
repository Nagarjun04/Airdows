"""AirPlay 2 / RAOP audio packet decryption, jitter reordering, and UDP/TCP receivers."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import struct
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305

from ..crypto.fairplay import decrypt_aes_cbc_packet

log = logging.getLogger("airdows.protocol.rtp")


class StreamCipherMode(StrEnum):
    """Supported RTP payload ciphers for AirPlay 1 and AirPlay 2."""

    NONE = "none"
    CHACHA20_POLY1305 = "chacha20_poly1305"
    AES_128_CBC = "aes_128_cbc"
    AES_128_CTR = "aes_128_ctr"


@dataclass(slots=True)
class AudioPacket:
    """Decoded RTP audio header + decrypted codec payload."""

    payload_type: int
    marker: bool
    sequence: int
    timestamp: int
    ssrc: int
    payload: bytes


class AudioPacketDecryptor:
    """Decrypts AirPlay 2 (ChaCha20-Poly1305) or FairPlay/RAOP (AES-CBC/CTR) RTP packets."""

    def __init__(
        self,
        mode: StreamCipherMode = StreamCipherMode.NONE,
        key: bytes = b"",
        iv: bytes = b"",
    ) -> None:
        self.mode = mode
        self.key = key
        self.iv = iv
        self._aead = (
            ChaCha20Poly1305(key) if mode == StreamCipherMode.CHACHA20_POLY1305 and key else None
        )

    def update_cipher(self, mode: StreamCipherMode, key: bytes, iv: bytes = b"") -> None:
        """Install decryption keys once async FairPlay unwrap finishes."""
        self.mode = mode
        self.key = key
        self.iv = iv
        self._aead = (
            ChaCha20Poly1305(key) if mode == StreamCipherMode.CHACHA20_POLY1305 and key else None
        )

    def decrypt_rtp_packet(self, packet: bytes, *, buffered: bool = False) -> AudioPacket | None:
        """Parse a 12-byte RTP header and decrypt the audio payload."""
        if len(packet) < 12:
            return None
        b0, b1, seq, ts, ssrc = struct.unpack_from(">BBHII", packet, 0)
        if buffered:
            # Type 103 replaces the payload type and 16-bit RTP sequence with
            # a single 24-bit sequence number. Timestamp and SSRC stay put.
            seq |= b1 << 16
            b0, b1 = 0x80, 103
        elif (b0 >> 6) != 2:
            return None
        marker = bool(b1 & 0x80)
        pt = b1 & 0x7F
        csrc_count = b0 & 0x0F
        header_len = 12 + csrc_count * 4
        if len(packet) < header_len:
            return None
        # Handle optional RTP header extension bit.
        if b0 & 0x10:
            if len(packet) < header_len + 4:
                return None
            ext_words = struct.unpack_from(">H", packet, header_len + 2)[0]
            header_len += 4 + ext_words * 4
            if len(packet) < header_len:
                return None

        body = packet[header_len:]
        if self.mode == StreamCipherMode.NONE:
            return AudioPacket(pt, marker, seq, ts, ssrc, body)

        if self.mode == StreamCipherMode.CHACHA20_POLY1305:
            if self._aead is None or len(body) < 24:
                return None
            ciphertext_and_tag = body[:-8]
            nonce_tail = body[-8:]
            nonce = b"\x00\x00\x00\x00" + nonce_tail
            aad = packet[4:12]  # timestamp (4B) + ssrc (4B)
            try:
                clear = self._aead.decrypt(nonce, ciphertext_and_tag, aad)
            except InvalidTag:
                # Fallback AAD variant (full 12-byte RTP header) seen in some stacks.
                try:
                    clear = self._aead.decrypt(nonce, ciphertext_and_tag, packet[:12])
                except InvalidTag as exc:
                    log.debug("ChaCha20-Poly1305 audio decrypt failed seq=%d: %s", seq, exc)
                    return None
            return AudioPacket(pt, marker, seq, ts, ssrc, clear)

        if self.mode == StreamCipherMode.AES_128_CBC:
            clear = decrypt_aes_cbc_packet(body, self.key, self.iv)
            return AudioPacket(pt, marker, seq, ts, ssrc, clear)

        if self.mode == StreamCipherMode.AES_128_CTR:
            decryptor = Cipher(algorithms.AES(self.key), modes.CTR(self.iv)).decryptor()
            clear = decryptor.update(body) + decryptor.finalize()
            return AudioPacket(pt, marker, seq, ts, ssrc, clear)

        return None


def _seq_diff(a: int, b: int) -> int:
    """Signed circular difference ``a - b`` modulo 65536."""
    diff = (a - b) & 0xFFFF
    return diff - 0x10000 if diff >= 0x8000 else diff


class AudioJitterBuffer:
    """Reorders out-of-order 16-bit RTP sequence numbers and handles FLUSH resets."""

    def __init__(self, max_packets: int = 256, max_reorder_wait: int = 6) -> None:
        self._max_packets = max_packets
        self._max_reorder_wait = max_reorder_wait
        self._packets: dict[int, AudioPacket] = {}
        self._next_seq: int | None = None

    def flush(self, until_seq: int | None = None) -> None:
        """Clear buffered audio up to ``until_seq`` (or all packets if None)."""
        if until_seq is None:
            self._packets.clear()
            self._next_seq = None
            return
        for seq in list(self._packets):
            if _seq_diff(seq, until_seq) < 0:
                del self._packets[seq]
        if self._next_seq is not None and _seq_diff(self._next_seq, until_seq) < 0:
            self._next_seq = until_seq & 0xFFFF

    def push(self, pkt: AudioPacket) -> list[AudioPacket]:
        """Insert a packet and return any contiguous in-order packets ready to decode."""
        seq = pkt.sequence & 0xFFFF
        if self._next_seq is None:
            self._next_seq = (seq + 1) & 0xFFFF
            return [pkt]

        delta = _seq_diff(seq, self._next_seq)
        if delta < -self._max_packets:
            # Sender restarted sequence numbering; resync cleanly.
            self._packets.clear()
            self._next_seq = (seq + 1) & 0xFFFF
            return [pkt]
        if delta < 0:
            # Late / duplicate packet already passed.
            return []

        self._packets[seq] = pkt
        while len(self._packets) > self._max_packets:
            # Drop the oldest sequence when buffer fills.
            if self._next_seq in self._packets:
                break
            self._next_seq = (self._next_seq + 1) & 0xFFFF

        ready: list[AudioPacket] = []
        while self._next_seq in self._packets:
            ready.append(self._packets.pop(self._next_seq))
            self._next_seq = (self._next_seq + 1) & 0xFFFF

        # If a gap exceeds reorder tolerance, advance past the missing packet.
        if (
            self._packets
            and max(_seq_diff(s, self._next_seq) for s in self._packets) >= self._max_reorder_wait
        ):
            earliest = min(self._packets, key=lambda s: _seq_diff(s, self._next_seq))
            self._next_seq = earliest
            while self._next_seq in self._packets:
                ready.append(self._packets.pop(self._next_seq))
                self._next_seq = (self._next_seq + 1) & 0xFFFF

        return ready


class _AudioUdpProtocol(asyncio.DatagramProtocol):
    def __init__(self, server: RealtimeAudioUdpServer) -> None:
        self._server = server

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        self._server._on_audio_datagram(data, addr)


class _ControlUdpProtocol(asyncio.DatagramProtocol):
    def __init__(self, server: RealtimeAudioUdpServer) -> None:
        self._server = server

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        self._server._on_control_datagram(data, addr)


class RealtimeAudioUdpServer:
    """UDP audio data + control/retransmit port server (AirPlay type 96 & RAOP)."""

    def __init__(
        self,
        decryptor: AudioPacketDecryptor,
        on_packet: Callable[[AudioPacket], None],
        bind: str = "0.0.0.0",
        peer_ip: str | None = None,
        peer_control_port: int = 0,
        on_sync: Callable[[bytes], None] | None = None,
        reorder_wait: int = 6,
    ) -> None:
        self.decryptor = decryptor
        self.on_packet = on_packet
        self.bind = bind
        self.data_port = 0
        self.control_port = 0
        self.peer_ip = peer_ip
        self.peer_control_port = peer_control_port
        self.on_sync = on_sync
        self._expected: int | None = None
        self._data_transport: asyncio.DatagramTransport | None = None
        self._ctrl_transport: asyncio.DatagramTransport | None = None
        self.jitter = AudioJitterBuffer(max_reorder_wait=reorder_wait)
        self._pending_raw: list[bytes] | None = None

    def defer_until_key_ready(self) -> None:
        """Buffer raw UDP datagrams until async FairPlay ekey decryption finishes."""
        if self._pending_raw is None:
            self._pending_raw = []

    def activate_key(self, mode: StreamCipherMode, key: bytes, iv: bytes = b"") -> None:
        """Install decrypted stream key and replay any buffered initial datagrams."""
        self.decryptor.update_cipher(mode, key, iv)
        pending = self._pending_raw or []
        self._pending_raw = None
        for raw in pending:
            self._process_datagram(raw)

    async def start(self) -> tuple[int, int]:
        loop = asyncio.get_running_loop()
        d_tr, _ = await loop.create_datagram_endpoint(
            lambda: _AudioUdpProtocol(self), local_addr=(self.bind, 0)
        )
        try:
            c_tr, _ = await loop.create_datagram_endpoint(
                lambda: _ControlUdpProtocol(self), local_addr=(self.bind, 0)
            )
        except BaseException:
            d_tr.close()
            raise
        self._data_transport = d_tr  # type: ignore[assignment]
        self._ctrl_transport = c_tr  # type: ignore[assignment]
        self.data_port = self._data_transport.get_extra_info("sockname")[1]
        self.control_port = self._ctrl_transport.get_extra_info("sockname")[1]
        return self.data_port, self.control_port

    def _on_audio_datagram(self, data: bytes, _addr: tuple[str, int]) -> None:
        if not self._data_transport or (self.peer_ip and _addr[0] != self.peer_ip):
            return
        if self._pending_raw is not None:
            if len(self._pending_raw) < 128:
                self._pending_raw.append(data)
            return
        self._process_datagram(data)

    def _on_control_datagram(self, data: bytes, _addr: tuple[str, int]) -> None:
        if self.peer_ip and _addr[0] != self.peer_ip:
            return
        if len(data) >= 20 and (data[1] & 0x7F) in (0x54, 0x57) and self.on_sync:
            self.on_sync(data)
            return
        # Handle retransmitted audio packet wrapped inside an AirPlay control packet (PT=0x56).
        if len(data) > 16 and (data[1] & 0x7F) == 0x56:
            self._on_audio_datagram(data[4:], _addr)

    def _process_datagram(self, data: bytes) -> None:
        pkt = self.decryptor.decrypt_rtp_packet(data)
        if pkt is None:
            return
        gap = _seq_diff(pkt.sequence, self._expected) if self._expected is not None else 0
        if (
            0 < gap <= 32
            and self._ctrl_transport
            and self.peer_ip
            and 0 < self.peer_control_port <= 65535
        ):
            request = struct.pack(">BBHHH", 0x80, 0xD5, 1, self._expected, gap)
            self._ctrl_transport.sendto(request, (self.peer_ip, self.peer_control_port))
        if gap >= 0 or gap < -256:
            self._expected = (pkt.sequence + 1) & 0xFFFF
        for ordered in self.jitter.push(pkt):
            self.on_packet(ordered)

    def flush(self, until_seq: int | None = None) -> None:
        self._expected = None
        if self._pending_raw is not None:
            self._pending_raw.clear()
        self.jitter.flush(until_seq)

    async def stop(self) -> None:
        self._pending_raw = None
        if self._data_transport is not None:
            self._data_transport.close()
            self._data_transport = None
        if self._ctrl_transport is not None:
            self._ctrl_transport.close()
            self._ctrl_transport = None


class BufferedAudioTcpServer:
    """TCP 2-byte length-prefixed buffered audio stream receiver (AirPlay 2 type 103)."""

    def __init__(
        self,
        decryptor: AudioPacketDecryptor,
        on_packet: Callable[[AudioPacket], None],
        bind: str = "0.0.0.0",
        peer_ip: str | None = None,
        buffer_full: Callable[[], bool] = lambda: False,
    ) -> None:
        self.decryptor = decryptor
        self.on_packet = on_packet
        self.bind = bind
        self.data_port = 0
        self._server: asyncio.Server | None = None
        self.peer_ip = peer_ip
        self.buffer_full = buffer_full
        self._writer: asyncio.StreamWriter | None = None
        self._skip_until: int | None = None
        self._skip_from: int | None = None
        self._buf = bytearray()
        self._pending_packets: list[bytes] | None = None

    def defer_until_key_ready(self) -> None:
        if self._pending_packets is None:
            self._pending_packets = []

    def activate_key(self, mode: StreamCipherMode, key: bytes, iv: bytes = b"") -> None:
        self.decryptor.update_cipher(mode, key, iv)
        pending = self._pending_packets or []
        self._pending_packets = None
        for raw in pending:
            self._process_frame(raw)

    async def start(self) -> int:
        self._server = await asyncio.start_server(self._handle_client, self.bind, 0)
        self.data_port = self._server.sockets[0].getsockname()[1]
        return self.data_port

    async def _handle_client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        if (
            self._server is None
            or not self._server.is_serving()
            or self._writer is not None
            or (self.peer_ip and writer.get_extra_info("peername")[0] != self.peer_ip)
        ):
            writer.close()
            return
        self._writer = writer
        try:
            while not writer.is_closing():
                # A sender may write many seconds ahead. Apply TCP backpressure
                # before decoding so the real-time PCM queue never drops music.
                if self.buffer_full() or self._pending_packets is not None:
                    await asyncio.sleep(0.01)
                    continue
                length = int.from_bytes(await reader.readexactly(2), "big")
                if length < 14:
                    break
                frame = await reader.readexactly(length - 2)
                if not writer.is_closing():
                    self._process_frame(frame)
        except (ConnectionError, asyncio.IncompleteReadError):
            pass
        finally:
            self._writer = None
            writer.close()
            with contextlib.suppress(Exception):
                await writer.wait_closed()

    def feed_bytes(self, data: bytes) -> None:
        """Parse 2-byte big-endian inclusive length frames and emit AudioPackets."""
        self._buf.extend(data)
        while len(self._buf) >= 2:
            frame_len = struct.unpack_from(">H", self._buf, 0)[0]
            if frame_len < 2:
                del self._buf[:2]
                continue
            if len(self._buf) < frame_len:
                break
            rtp_bytes = bytes(self._buf[2:frame_len])
            del self._buf[:frame_len]
            self._process_frame(rtp_bytes)

    def _process_frame(self, raw: bytes) -> None:
        if self._pending_packets is not None:
            if len(self._pending_packets) < 128:
                self._pending_packets.append(raw)
            return
        pkt = self.decryptor.decrypt_rtp_packet(raw, buffered=True)
        if pkt is None:
            return
        if self._skip_until is not None:
            if self._skip_from is not None and (pkt.sequence - self._skip_from) & 0x800000:
                self.on_packet(pkt)
                return
            self._skip_from = None
            if (pkt.sequence - self._skip_until) & 0x800000:
                return
            self._skip_until = None
        self.on_packet(pkt)

    def flush(self, until_seq: int | None = None, from_seq: int | None = None) -> None:
        # Keep any partial length-prefixed frame intact across control messages.
        self._skip_from = from_seq
        self._skip_until = until_seq
        if self._pending_packets is not None:
            self._pending_packets.clear()

    async def stop(self) -> None:
        self._pending_packets = None
        if self._server is not None:
            self._server.close()
            if self._writer is not None:
                self._writer.close()
            with contextlib.suppress(Exception):
                await asyncio.wait_for(self._server.wait_closed(), 1.5)
            self._server = None
