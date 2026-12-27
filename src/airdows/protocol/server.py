"""Top-level async AirPlay audio receiver server."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time

from ..config import AirdowsConfig, QualityMode
from ..discovery import AirPlayAdvertiser, ReceiverDescriptor, detect_local_ipv4_addresses
from ..windows.hotspot import is_iphone_hotspot
from .rtsp import RtspMessageParser, RtspRequest, RtspResponse
from .session import AirPlayControlSession, ReceiverCallbacks
from .timing import PtpClockService

log = logging.getLogger("airdows.protocol.server")


def _network_snapshot(bind: str) -> tuple[list[str], bool]:
    addresses = detect_local_ipv4_addresses() if bind == "0.0.0.0" else [bind]
    return addresses, is_iphone_hotspot(addresses[0])


class AirPlayServer:
    """Hosts mDNS discovery, PTP clock sync, and RTSP control connections."""

    def __init__(self, config: AirdowsConfig, callbacks: ReceiverCallbacks | None = None) -> None:
        self.config = config
        self.identity = config.ensure_identity()
        self.credentials = config.credential_map()
        self.callbacks = callbacks or ReceiverCallbacks()

        self._ptp: PtpClockService | None = None
        self.on_hotspot = False
        self._network_lock = asyncio.Lock()
        self._published: tuple[list[str], bool, bool] | None = None
        self._retry_ptp_at = 0.0
        self._advertiser: AirPlayAdvertiser | None = None
        self._tcp_server: asyncio.Server | None = None
        self._clients: dict[asyncio.StreamWriter, asyncio.Task] = {}
        self._owner: AirPlayControlSession | None = None
        self._setup_lock = asyncio.Lock()
        self._monitor: asyncio.Task | None = None
        self._running = False

    def build_descriptor(self) -> ReceiverDescriptor:
        """Build the live AirPlay/RAOP service descriptor from current config."""
        pk = self.identity.public_key().public_bytes_raw()
        return ReceiverDescriptor(
            name=self.config.speaker_name,
            device_id=self.config.device_id,
            pi_uuid=self.config.pi_uuid,
            public_key=pk,
            port=self.config.port,
            require_pin=self.config.require_pin,
            enable_ptp=self.ptp_available,
            enable_raop=self.config.enable_raop,
            quality_mode=self.config.quality_mode,
        )

    async def start(self) -> int:
        """Start PTP listener, TCP control server, and mDNS broadcaster."""
        if self._running:
            return self.config.port
        try:
            return await self._start()
        except BaseException:
            await self.stop()
            raise

    async def _start(self) -> int:
        self._tcp_server = await asyncio.start_server(
            self._handle_control_client,
            self.config.bind_address,
            self.config.port,
        )
        bound_port = self._tcp_server.sockets[0].getsockname()[1]
        self.config.port = bound_port

        await self._refresh_network()
        self._running = True
        if self.config.bind_address == "0.0.0.0":
            self._monitor = asyncio.create_task(self._monitor_network())
        log.info(
            "Airdows listening on %s:%d as '%s'",
            self.config.bind_address,
            bound_port,
            self.config.speaker_name,
        )
        return bound_port

    @property
    def address(self) -> str:
        return self._advertiser.address if self._advertiser else "127.0.0.1"

    @property
    def ptp_available(self) -> bool:
        return self._ptp is not None and self._ptp.active

    @property
    def active_session(self) -> AirPlayControlSession | None:
        return self._owner

    async def _refresh_network(self, *, force: bool = False) -> None:
        """Use one route snapshot for the timing service, /info and both Bonjour records."""
        async with self._network_lock:
            addresses, hotspot = await asyncio.to_thread(_network_snapshot, self.config.bind_address)
            self.on_hotspot = hotspot
            previous = self._published
            if previous is None or previous[:2] != (addresses, hotspot):
                self._retry_ptp_at = 0.0

            if (
                self.config.enable_ptp
                and not hotspot
                and self.config.quality_mode != QualityMode.CLASSIC
            ):
                if not self.ptp_available and time.monotonic() >= self._retry_ptp_at:
                    self._ptp = PtpClockService(self.config.bind_address)
                    if not await self._ptp.start():
                        self._retry_ptp_at = time.monotonic() + 30
            elif self._ptp is not None:
                await self._ptp.stop()
                self._ptp = None

            current = (addresses, hotspot, self.ptp_available)
            if current == previous and not force:
                return
            if previous and previous[0][0] != addresses[0]:
                # A phone that changed networks cannot tear down its old stream.
                # Release that connection so it cannot hold the player for 120s.
                for writer in list(self._clients):
                    local = writer.get_extra_info("sockname")
                    if local and local[0] == previous[0][0] and local[0] not in addresses:
                        writer.close()

            self._published = None  # Retry on the next poll if registration fails.
            descriptor = self.build_descriptor()
            if self._advertiser is None:
                self._advertiser = AirPlayAdvertiser(descriptor, addresses)
                await self._advertiser.start()
            else:
                await self._advertiser.update(descriptor, addresses)
            self._published = current
            log.info(
                "Timing available: %s%s",
                "PTP" if self.ptp_available else "NTP",
                " (iPhone hotspot)" if hotspot else "",
            )

    async def _monitor_network(self) -> None:
        """Re-register the receiver after a Wi-Fi change or coming out of sleep."""
        while self._running:
            await asyncio.sleep(5)
            try:
                await self._refresh_network()
            except Exception:
                log.exception("Could not refresh discovery. Will retry.")

    async def update_advertisement(self) -> None:
        """Refresh mDNS advertisement after renaming the speaker or changing settings."""
        if self._advertiser is not None:
            await self._refresh_network(force=True)

    async def change_quality_mode(self, mode: QualityMode) -> None:
        """Switch discovery profiles only between sessions. Preserve the working choice on failure."""
        mode = QualityMode(mode)
        if mode == QualityMode.CLASSIC and (self.config.require_pin or not self.config.enable_raop):
            raise ValueError("Classic requires RAOP and is unavailable with a PIN.")
        async with self._setup_lock:
            if self._owner is not None:
                raise ValueError("Switch to iPhone Speaker before changing the AirPlay mode.")
            previous = self.config.quality_mode
            if previous == mode:
                return
            self.config.quality_mode = mode
            try:
                await self.update_advertisement()
                self.config.save()
            except Exception:
                self.config.quality_mode = previous
                await self.update_advertisement()
                raise

    async def serve_forever(self) -> None:
        """Start and run until cancelled."""
        await self.start()
        assert self._tcp_server is not None
        try:
            async with self._tcp_server:
                await self._tcp_server.serve_forever()
        finally:
            await self.stop()

    async def stop(self) -> None:
        """Gracefully close sessions, TCP server, mDNS, and PTP."""
        self._running = False
        if self._monitor is not None:
            self._monitor.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._monitor
            self._monitor = None
        if self._tcp_server is not None:
            self._tcp_server.close()
        tasks = list(self._clients.values())
        for writer in self._clients:
            writer.close()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

        if self._advertiser is not None:
            await self._advertiser.stop()
            self._advertiser = None
        self._published = None

        if self._tcp_server is not None:
            self._tcp_server.close()
            with contextlib.suppress(Exception):
                # Windows can leave a reset transport attached after the peer disappears.
                await asyncio.wait_for(self._tcp_server.wait_closed(), 1.5)
            self._tcp_server = None

        if self._ptp is not None:
            await self._ptp.stop()
            self._ptp = None

    def _on_pair(self, controller_id: bytes, ltpk: bytes) -> None:
        self.credentials[controller_id] = ltpk
        self.config.add_credential(controller_id, ltpk)
        with contextlib.suppress(OSError):
            self.config.save()

    async def _dispatch(self, session: AirPlayControlSession, req: RtspRequest) -> RtspResponse:
        """Only the session that opened the stream can control the shared player."""
        method = req.method.upper()
        if method == "SETUP":
            async with self._setup_lock:
                if self.config.quality_mode == QualityMode.CLASSIC and (
                    "transport" not in req.headers or req.body
                ):
                    return RtspResponse(461, "Unsupported Transport")
                if self._owner not in (None, session):
                    return RtspResponse(453, "Not Enough Bandwidth")
                # A connection can outlive an advertisement or timing change.
                session.ptp = self._ptp if self.ptp_available else None
                try:
                    return await session.handle(req)
                finally:
                    self._owner = session if session.has_audio else None
        if method == "TEARDOWN":
            response = await session.handle(req)
            if self._owner is session and not session.has_audio:
                self._owner = None
            return response
        if self._owner not in (None, session) and (
            method in ("SET_PARAMETER", "PAUSE", "FLUSH", "FLUSHBUFFERED", "SETRATEANCHORTIME")
            or req.uri.split("?", 1)[0] in ("/flush", "/command")
        ):
            return RtspResponse(455, "Method Not Valid in This State")
        return await session.handle(req)

    async def _handle_control_client(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        peer = writer.get_extra_info("peername")
        local = writer.get_extra_info("sockname")
        peer_ip = peer[0] if peer else "127.0.0.1"
        local_ip = local[0] if local else detect_local_ipv4_addresses()[0]

        task = asyncio.current_task()
        if (
            task is None
            or self._tcp_server is None
            or not self._tcp_server.is_serving()
            or len(self._clients) >= 24
        ):
            writer.close()
            return
        self._clients[writer] = task
        if peer_ip not in (local_ip, "127.0.0.1"):
            log.info("Incoming network connection to Airdows")
        session = AirPlayControlSession(
            self.identity,
            self.config.device_id,
            info_provider=lambda: self.build_descriptor().info_plist(),
            pin=self.config.pin_code.encode("utf-8"),
            require_pin=self.config.require_pin,
            credentials=self.credentials,
            on_pair=self._on_pair,
            callbacks=self.callbacks,
            bind=self.config.bind_address,
            local_ip=local_ip,
            peer_ip=peer_ip,
        )
        parser = RtspMessageParser()
        secure = None

        try:
            while True:
                try:
                    data = await asyncio.wait_for(reader.read(65536), timeout=120)
                except TimeoutError:
                    if session.has_audio and time.monotonic() - session.last_packet_at < 120:
                        continue
                    break
                if not data:
                    break
                chunks = [data] if secure is None else secure.feed(data)
                for chunk in chunks:
                    for req in parser.feed(chunk):
                        try:
                            resp = await self._dispatch(session, req)
                        except (ValueError, OverflowError, TypeError, KeyError, IndexError):
                            log.warning("Invalid %s request from %s", req.method, peer_ip)
                            resp = RtspResponse(400, "Bad Request")
                        except Exception:
                            log.exception("RTSP handler error for %s", req.method)
                            resp = RtspResponse(500, "Internal Server Error")

                        log.debug("%s %s -> %d", peer_ip, req.method, resp.status)
                        if resp.status >= 400:
                            log.warning("Request %s returned %d", req.method, resp.status)
                        resp.protocol = req.protocol
                        wire = resp.encode(cseq=req.cseq)
                        if secure is not None:
                            wire = secure.encrypt(wire)
                        writer.write(wire)
                        await writer.drain()

                        if secure is None and session.secure is not None:
                            secure = session.secure
                        if resp.headers.get("Connection") == "close":
                            return
        except (ConnectionError, asyncio.IncompleteReadError, TimeoutError, ValueError):
            pass
        except Exception:
            log.exception("Control connection error from %s", peer)
        finally:
            try:
                await session.close()
            finally:
                if self._owner is session:
                    self._owner = None
                self._clients.pop(writer, None)
                writer.close()
                with contextlib.suppress(Exception):
                    await writer.wait_closed()
