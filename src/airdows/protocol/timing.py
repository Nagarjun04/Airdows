"""AirPlay NTP and IEEE-1588 PTPv2 timing services."""

from __future__ import annotations

import asyncio
import logging
import struct
import time
from collections import deque
from dataclasses import dataclass

log = logging.getLogger("airdows.protocol.timing")

_NTP_EPOCH_OFFSET = 2208988800
_NS = 1_000_000_000
_MASK64 = (1 << 64) - 1


def _ntp_ns(stamp: int) -> int:
    return (stamp * _NS) >> 32


@dataclass(frozen=True)
class _Measurement:
    local_ns: int
    offset_ns: int
    delay_ns: int


class _ClockFilter:
    """Publish an immutable sample for the audio thread, ignoring late Wi-Fi packets."""

    def __init__(self) -> None:
        self._samples: deque[_Measurement] = deque(maxlen=32)
        self._best: _Measurement | None = None

    def observe(self, local_ns: int, offset_ns: int, delay_ns: int) -> None:
        self._samples.append(_Measurement(local_ns, offset_ns, delay_ns))
        while local_ns - self._samples[0].local_ns > 6 * _NS:
            self._samples.popleft()
        self._best = min(self._samples, key=lambda s: s.delay_ns)

    def offset(self, now_ns: int) -> int | None:
        sample = self._best
        if sample and 0 <= now_ns - sample.local_ns < 10 * _NS:
            return sample.offset_ns
        return None


def _now_ntp_parts() -> tuple[int, int]:
    now = time.time() + _NTP_EPOCH_OFFSET
    secs = int(now)
    frac = int((now - secs) * (1 << 32))
    return secs & 0xFFFFFFFF, frac & 0xFFFFFFFF


class _NtpProtocol(asyncio.DatagramProtocol):
    def __init__(self, service: NtpTimingServer) -> None:
        self.service = service
        self.transport: asyncio.DatagramTransport | None = None

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        self.transport = transport  # type: ignore[assignment]

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        if self.transport is None:
            return
        if len(data) >= 32 and data[1] == 0xD3:
            self.service.receive_reply(data, addr, time.monotonic_ns())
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
        self._pending: tuple[tuple[str, int], bytes, int] | None = None
        self.clock = _ClockFilter()

    async def start(self) -> int:
        loop = asyncio.get_running_loop()
        transport, _ = await loop.create_datagram_endpoint(
            lambda: _NtpProtocol(self), local_addr=(self.bind, 0)
        )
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
                    peer = (host, peer_port)
                    self._pending = (peer, bytes(pkt[24:]), time.monotonic_ns())
                    self._transport.sendto(bytes(pkt), peer)
                except OSError:
                    return
                await asyncio.sleep(3.0)

        self._probe_task = asyncio.create_task(_loop())

    def receive_reply(self, data: bytes, addr: tuple[str, int], now_ns: int) -> None:
        if not self._pending or (addr, data[8:16]) != self._pending[:2]:
            return
        sent = self._pending[2]
        self._pending = None
        rx, tx = struct.unpack_from(">QQ", data, 16)
        rx_ns, tx_ns = _ntp_ns(rx), _ntp_ns(tx)
        delay = (now_ns - sent) - (tx_ns - rx_ns)
        if rx and tx >= rx and 0 <= delay <= _NS // 4:
            # Compare midpoints so changes to Windows wall time cannot move playback.
            self.clock.observe(now_ns, (rx_ns + tx_ns - sent - now_ns) // 2, delay)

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
        self._last_sync_local_ns: dict[tuple[str, int, int], tuple[int, int]] = {}
        self._clocks: dict[tuple[str, int], _ClockFilter] = {}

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
        if len(data) < 44 or msg_type not in (self.MSG_SYNC, self.MSG_FOLLOW_UP):
            return
        now_ns = time.monotonic_ns()
        identity = int.from_bytes(data[20:28], "big")
        key = (peer_ip, identity, seq_id)
        correction = int.from_bytes(data[8:16], "big", signed=True) >> 16
        secs = int.from_bytes(data[34:40], "big")
        nanos = int.from_bytes(data[40:44], "big")
        local_ns = now_ns
        if msg_type == self.MSG_SYNC:
            if port != 319:
                return
            if data[6] & 2 or not (secs or nanos):
                if len(self._last_sync_local_ns) >= 128:
                    self._last_sync_local_ns.pop(next(iter(self._last_sync_local_ns)))
                self._last_sync_local_ns[key] = (now_ns, correction)
                return
        else:
            sync = self._last_sync_local_ns.pop(key, None)
            if port != 320 or not sync or now_ns - sync[0] > _NS:
                return
            local_ns, sync_correction = sync
            correction += sync_correction
        if nanos >= _NS or not (secs or nanos):
            return
        offset = secs * _NS + nanos + correction - local_ns
        self.master_offset_ns = offset
        source = (peer_ip, identity)
        if source not in self._clocks:
            if len(self._clocks) >= 32:
                self._clocks.pop(next(iter(self._clocks)))
            self._clocks[source] = _ClockFilter()
        # With one-way Sync, the largest master-minus-local offset has least transit delay.
        self._clocks[source].observe(local_ns, offset, -offset)

    def offset(self, peer: str, identity: int, now_ns: int) -> int | None:
        clock = self._clocks.get((peer, identity))
        return clock.offset(now_ns) if clock else None

    async def stop(self) -> None:
        for tr in self._transports:
            tr.close()
        self._transports.clear()
        self._last_sync_local_ns.clear()
        self._clocks.clear()
        self.active = False


class PlaybackClock:
    """Translate a stream's 32-bit RTP sample times to local monotonic deadlines."""

    def __init__(self, rate: int, peer: str, service: PtpClockService | NtpTimingServer):
        self.rate = rate
        self.peer = peer
        self.service = service
        self._timeline: int | None = None
        self.anchor: tuple[int, int, int] | None = None

    def set_rate_anchor(self, body: dict) -> None:
        self.anchor = None
        if not isinstance(self.service, PtpClockService):
            return
        try:
            seconds = int(body["networkTimeSecs"])
            fraction = int(body["networkTimeFrac"]) & _MASK64
            timeline = int(body.get("networkTimeTimelineID", self._timeline)) & _MASK64
            rtp = int(body["rtpTime"]) & 0xFFFFFFFF
        except (KeyError, ValueError, TypeError, OverflowError):
            return
        self._timeline = timeline
        self.anchor = (rtp, seconds * _NS + ((fraction * _NS) >> 64), timeline)

    def receive_sync(self, data: bytes) -> None:
        if len(data) < 20:
            return
        kind = data[1] & 0x7F
        # The first timestamp already accounts for the sender's playback latency.
        rtp, stamp = struct.unpack_from(">IQ", data, 4)
        if kind == 0x57 and len(data) >= 28 and isinstance(self.service, PtpClockService):
            self.anchor = (rtp, stamp, int.from_bytes(data[20:28], "big"))
        elif kind == 0x54 and isinstance(self.service, NtpTimingServer):
            self.anchor = (rtp, _ntp_ns(stamp), 0)

    def deadline_ns(self, timestamp: int, now_ns: int, sample_rate: int | None = None) -> int | None:
        anchor = self.anchor
        if anchor is None:
            return None
        rtp, network_ns, identity = anchor
        if isinstance(self.service, PtpClockService):
            offset = self.service.offset(self.peer, identity, now_ns)
        else:
            offset = self.service.clock.offset(now_ns)
        if offset is None:
            return None
        delta = ((timestamp - rtp + 0x80000000) & 0xFFFFFFFF) - 0x80000000
        # Old and new formats can coexist in the output queue during a track change.
        return network_ns - offset + delta * _NS // (sample_rate or self.rate)
