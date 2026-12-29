"""Read-only timing beacons on the receiver's existing HTTP listener."""

import asyncio
import hashlib
import ipaddress
import json
import math
import time

import ifaddr

from .rtsp import RtspResponse


def local_peer(host, local):
    """Require a directly connected private IPv4 peer, never resolve names."""
    try:
        addr = ipaddress.IPv4Address(host)
        if not any(
            addr in ipaddress.ip_network(cidr)
            for cidr in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")
        ):
            return False
        for adapter in ifaddr.get_adapters():
            for item in adapter.ips:
                if item.ip == local:
                    net = ipaddress.ip_network((local, item.network_prefix), strict=False)
                    return (
                        addr in net
                        and addr not in (net.network_address, net.broadcast_address)
                        and host != local
                    )
    except (ValueError, OSError):
        pass
    return False


def timeline_id(player):
    if player.sync_active and player.timeline and player.playing_quality:
        return hashlib.sha256(str(player.timeline).encode()).hexdigest()[:16]
    return ""


class RoomLink:
    def __init__(self, config, player):
        self.config = config
        self.player = player
        self.rtt = None
        self.matched = False
        self.peer = None

    def response(self, session):
        if self.config.sync_role != "Reference" or not local_peer(session.peer_ip, session.local_ip):
            return RtspResponse(404, "Not Found", {"Connection": "close"})
        stats = self.player.stats()
        info = {
            "clock": timeline_id(self.player),
            "offset": self.player.latency_offset_ms - (stats["error_ms"] or 0),
        }
        return RtspResponse(
            200,
            "OK",
            {"Connection": "close", "Content-Type": "application/json", "Cache-Control": "no-store"},
            json.dumps(info).encode(),
        )

    def reset(self):
        self.rtt = None
        self.matched = False
        self.player.peer_ms = self.player.peer_timeline = 0
        self.peer = None

    def apply(self, info, elapsed):
        clock = timeline_id(self.player)
        if not isinstance(info, dict) or not clock or info.get("clock") != clock:
            self.reset()
            self.rtt = elapsed
            return
        offset = float(info["offset"])
        if not math.isfinite(offset) or abs(offset) > 1510:
            raise ValueError("Invalid timing sample")
        # Compare estimated presentation times in the common sender domain.
        # RTT is diagnostic only. Never assume symmetric network delay.
        target = max(-10, min(250, offset))
        if self.matched and self.player.peer_timeline == self.player.timeline:
            target = self.player.peer_ms * 0.8 + 0.2 * target
        self.player.peer_ms = target
        self.player.peer_timeline = self.player.timeline
        self.rtt = elapsed
        self.matched = True

    async def poll(self, local):
        peer = self.config.reference_ip
        if self.config.sync_role != "Follow" or not local_peer(peer, local):
            self.reset()
            return
        if self.peer != peer:
            self.reset()
            self.peer = peer
        try:
            async with asyncio.timeout(1.5):
                start = time.monotonic()
                reader, writer = await asyncio.open_connection(
                    peer, self.config.port, limit=1024, local_addr=(local, 0)
                )
                try:
                    writer.write(
                        f"GET /airdows/sync HTTP/1.1\r\nHost: {peer}\r\nConnection: close\r\n\r\n".encode()
                    )
                    await writer.drain()
                    header = await reader.readuntil(b"\r\n\r\n")
                    if not header.startswith(b"HTTP/1.1 200 "):
                        raise ValueError("Reference unavailable")
                    body = await reader.readuntil(b"}")
                    elapsed = round(1000 * (time.monotonic() - start), 1)
                    if self.config.sync_role == "Follow" and self.config.reference_ip == peer:
                        self.apply(json.loads(body), elapsed)
                    else:
                        self.reset()
                finally:
                    writer.close()
        except (
            OSError,
            ValueError,
            TypeError,
            KeyError,
            OverflowError,
            asyncio.IncompleteReadError,
            asyncio.LimitOverrunError,
        ):
            self.reset()
