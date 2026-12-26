"""AirPlay NTP and IEEE-1588 PTPv2 timing services."""

from __future__ import annotations

import asyncio
import logging
import struct
import time

log = logging.getLogger("airdows.protocol.timing")

_NTP_EPOCH_OFFSET = 2208988800


def _now_ntp_parts() -> tuple[int, int]:
    now = time.time() + _NTP_EPOCH_OFFSET
    secs = int(now)
    frac = int((now - secs) * (1 << 32))
    return secs & 0xFFFFFFFF, frac & 0xFFFFFFFF


class _NtpProtocol(asyncio.DatagramProtocol):
    def __init__(self) -> None:
        self.transport: asyncio.DatagramTransport | None = None

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        self.transport = transport  # type: ignore[assignment]

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        if self.transport is None:
            return
        # AirPlay custom 32-byte timing request (byte 1 == 0xD2).
        if len(data) >= 32 and data[1] == 0xD2:
            rx_sec, rx_frac = _now_ntp_parts()
            reply = bytearray(32)
            reply[0:4] = b"\x80\xd3\x00\x07"
            reply[4:8] = b"\x00\x00\x00\x00"
            # Originate timestamp copied from client transmit timestamp (bytes 24..32).
            reply[8:16] = data[24:32]
            struct.pack_into(">II", reply, 16, rx_sec, rx_frac)
            tx_sec, tx_frac = _now_ntp_parts()
            struct.pack_into(">II", reply, 24, tx_sec, tx_frac)
            self.transport.sendto(bytes(reply), addr)


class NtpTimingServer:
    """UDP NTP timing responder and optional peer timing probe."""

    def __init__(self, bind: str = "0.0.0.0") -> None:
        self.bind = bind
        self.port = 0
        self._transport: asyncio.DatagramTransport | None = None
        self._probe_task: asyncio.Task[None] | None = None

    async def start(self) -> int:
        loop = asyncio.get_running_loop()
        transport, _ = await loop.create_datagram_endpoint(_NtpProtocol, local_addr=(self.bind, 0))
        self._transport = transport  # type: ignore[assignment]
        self.port = self._transport.get_extra_info("sockname")[1]
        return self.port

    def start_peer_probe(self, host: str, peer_port: int) -> None:
        """Send periodic AirPlay timing queries to the sender's timingPort."""
        if not peer_port or self._transport is None:
            return
        if self._probe_task is not None and not self._probe_task.done():
            return

        async def _loop() -> None:
            while self._transport is not None:
                try:
                    pkt = bytearray(32)
                    pkt[0:4] = b"\x80\xd2\x00\x07"
                    secs, frac = _now_ntp_parts()
                    struct.pack_into(">II", pkt, 24, secs, frac)
                    self._transport.sendto(bytes(pkt), (host, peer_port))
                except OSError:
                    return
                await asyncio.sleep(3.0)

        self._probe_task = asyncio.create_task(_loop())

    async def stop(self) -> None:
        if self._probe_task is not None:
            self._probe_task.cancel()
            self._probe_task = None
        if self._transport is not None:
            self._transport.close()
            self._transport = None


class _PtpDatagramProtocol(asyncio.DatagramProtocol):
    def __init__(self, service: PtpClockService, port: int) -> None:
        self._service = service
        self._port = port

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        if len(data) < 34:
            return
        msg_type = data[0] & 0x0F
        seq_id = struct.unpack_from(">H", data, 30)[0]
        self._service.handle_packet(self._port, msg_type, seq_id, data, addr[0])


class PtpClockService:
    """Lightweight UDP 319/320 IEEE-1588 PTPv2 listener for AirPlay 2 clock sync."""

    MSG_SYNC = 0x00
    MSG_DELAY_REQ = 0x01
    MSG_FOLLOW_UP = 0x08
    MSG_ANNOUNCE = 0x0B
    MSG_SIGNALING = 0x0C

    def __init__(self, bind: str = "0.0.0.0") -> None:
        self.bind = bind
        self._transports: list[asyncio.DatagramTransport] = []
        self.active = False
        self.master_offset_ns: int = 0
        self._last_sync_local_ns: dict[int, int] = {}

    async def start(self) -> bool:
        """Bind PTP UDP ports 319 and 320; returns False gracefully if unavailable."""
        loop = asyncio.get_running_loop()
        opened: list[asyncio.DatagramTransport] = []
        for port in (319, 320):
            try:
                transport, _ = await loop.create_datagram_endpoint(
                    lambda p=port: _PtpDatagramProtocol(self, p),
                    local_addr=(self.bind, port),
                )
                opened.append(transport)  # type: ignore[arg-type]
            except OSError as exc:
                log.warning("PTP UDP port %d unavailable (%s); falling back gracefully", port, exc)
                for tr in opened:
                    tr.close()
                self.active = False
                return False
        self._transports = opened
        self.active = True
        log.info("PTP timing service listening on UDP ports 319 and 320")
        return True

    def handle_packet(self, port: int, msg_type: int, seq_id: int, data: bytes, peer_ip: str) -> None:
        """Track master clock offset from PTP Sync/Follow_Up frames."""
        now_ns = time.monotonic_ns()
        if msg_type == self.MSG_SYNC and len(data) >= 44:
            self._last_sync_local_ns[seq_id] = now_ns
        elif msg_type == self.MSG_FOLLOW_UP and len(data) >= 44:
            sec_hi, sec_lo, nsec = struct.unpack_from(">HII", data, 34)
            master_ns = ((sec_hi << 32) | sec_lo) * 1_000_000_000 + nsec
            local_ns = self._last_sync_local_ns.pop(seq_id, now_ns)
            self.master_offset_ns = master_ns - local_ns
        elif msg_type in (self.MSG_ANNOUNCE, self.MSG_SIGNALING):
            log.debug("PTP msg type=0x%02x seq=%d from %s on port %d", msg_type, seq_id, peer_ip, port)

    async def stop(self) -> None:
        for tr in self._transports:
            tr.close()
        self._transports.clear()
        self.active = False
