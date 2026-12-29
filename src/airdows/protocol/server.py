"""Top-level async AirPlay audio receiver server."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time

from ..config import AirdowsConfig, QualityMode
from ..discovery import AirPlayAdvertiser, ReceiverDescriptor, detect_local_ipv4_addresses
from ..windows.access import network_id, unlocked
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
        self._sessions = {}
        self.rooms = None
        self.on_poll = None
        self.approve = None
        self.approve_switch = None
        self.sleep_deadline = 0.0
        self.sleep_owner = None
        self.wake = False
        self.blocked = ""
        self._allowed_ip = None
        self._access_task = None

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
        self._monitor = asyncio.create_task(self._monitor_network())
        self._access_task = asyncio.create_task(self._monitor_lock())
        log.info("Airdows listening on port %d", bound_port)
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
            trusted = True
            if self.config.trusted_only:
                profile = await asyncio.to_thread(network_id, addresses[0])
                trusted = bool(profile and profile in self.config.trusted_networks)
            self.blocked = (
                "Locked"
                if self.config.lock_receiver and not unlocked()
                else "Untrusted network"
                if not trusted
                else ""
            )
            self._allowed_ip = addresses[0] if trusted else None
            for writer in list(self._clients):
                local = writer.get_extra_info("sockname")
                if self.blocked or (
                    self.config.trusted_only and (not local or local[0] != self._allowed_ip)
                ):
                    self._drop(writer)
            if self.blocked:
                self._published = None
                if self.rooms:
                    self.rooms.reset()
                if self._advertiser:
                    await self._advertiser.stop()
                    self._advertiser = None
                if self._ptp:
                    await self._ptp.stop()
                    self._ptp = None
                return
            if self.config.trusted_only:
                addresses = addresses[:1]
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

    def _drop(self, writer):
        task = self._clients.get(writer)
        writer.close()
        if task and not task.cancelling():
            task.cancel()

    async def disconnect(self, all_clients=False):
        tasks = []
        for session, writer in list(self._sessions.items()):
            if all_clients or session is self._owner:
                tasks.append(self._clients[writer])
                self._drop(writer)
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    async def change_access(self, **options):
        if options.get("require_pin") and self.config.quality_mode == QualityMode.CLASSIC:
            raise ValueError("Choose Automatic or Prefer Lossless before setting a PIN.")
        if options.get("require_pin"):
            code = options.get("pin_code", "")
            if len(code) != 4 or not code.isascii() or not code.isdigit() or code == "3939":
                raise ValueError("Enter four digits. 3939 is reserved for open playback.")
        forget = options.pop("forget", False) or "require_pin" in options
        if forget:
            options.update(credentials={}, trusted_controllers=[])
        async with self._network_lock:
            # Commit before altering live permissions or existing connections.
            self.config.change_and_save(**options)
            if forget:
                self.credentials.clear()
            self._allowed_ip = None
            self.blocked = "Updating access"
            await self.disconnect(True)
        await self._refresh_network(force=True)

    async def _monitor_lock(self):
        while self._running:
            await asyncio.sleep(1)
            if self.config.lock_receiver and (self.blocked == "Locked") == unlocked():
                if self.blocked != "Locked":
                    self.blocked = "Locked"
                    await self.disconnect(True)
                try:
                    await self._refresh_network()
                except Exception:
                    log.exception("Unable to update lock status")

    def set_timer(self, minutes):
        self.sleep_owner = self._owner if minutes else None
        self.sleep_deadline = time.monotonic() + minutes * 60 if self.sleep_owner else 0.0

    async def check_timers(self):
        now = time.monotonic()
        if self.sleep_owner is not self._owner:
            self.set_timer(0)
        expired = self.sleep_deadline and now >= self.sleep_deadline
        idle = (
            self._owner
            and self.config.idle_minutes
            and now - self._owner.last_packet_at >= 60 * self.config.idle_minutes
        )
        if expired or idle:
            self.set_timer(0)
            await self.disconnect()

    async def recover(self):
        """Forget stale sockets, then publish again even on the same IP."""
        self.wake = False
        if self._owner and time.monotonic() - self._owner.last_packet_at > 8:
            await self.disconnect()
        async with self._network_lock:
            if self._advertiser:
                await self._advertiser.stop()
                self._advertiser = None
            # Keep the old address until the forced refresh can retire its sockets.
            if self.rooms:
                self.rooms.reset()
        await self._refresh_network(force=True)

    async def _monitor_network(self) -> None:
        """Re-register the receiver after a Wi-Fi change or coming out of sleep."""
        last = time.monotonic()
        while self._running:
            await asyncio.sleep(2)
            try:
                await self.check_timers()
                now = time.monotonic()
                if self.wake or now - last > 20:
                    await self.recover()
                elif now - last >= 5:
                    await self._refresh_network()
                else:
                    if self.on_poll and (self.config.follow_headphones or self.config.follow_default):
                        self.on_poll()
                    continue
                last = time.monotonic()
                if self.rooms and not self.blocked:
                    await self.rooms.poll(self.address)
                if self.on_poll:
                    self.on_poll()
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
        if self._access_task is not None:
            self._access_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._access_task
            self._access_task = None
        if self._monitor is not None:
            self._monitor.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._monitor
            self._monitor = None
        if self._tcp_server is not None:
            self._tcp_server.close()
        tasks = list(self._clients.values())
        for writer in list(self._clients):
            self._drop(writer)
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
        if self.credentials.get(controller_id) == ltpk:
            return
        updated = {**self.config.credentials, controller_id.hex(): ltpk.hex()}
        self.config.change_and_save(credentials=updated)
        self.credentials[controller_id] = ltpk

    def _can_receive(self, session):
        return (
            not self.blocked
            and (
                not self.config.trusted_only
                or (self._allowed_ip is not None and session.local_ip == self._allowed_ip)
            )
            and (not self.config.lock_receiver or unlocked())
        )

    async def _can_start(self, session):
        """Reconfirm local access after waits for setup or user approval."""
        if self.config.trusted_only:
            profile = await asyncio.to_thread(network_id, session.local_ip)
            if not profile or profile not in self.config.trusted_networks:
                return False
        return self._can_receive(session) and (not self.config.require_pin or bool(session.secure))

    async def _dispatch(self, session: AirPlayControlSession, req: RtspRequest) -> RtspResponse:
        """Only the session that opened the stream can control the shared player."""
        method = req.method.upper()
        if not self._can_receive(session):
            return RtspResponse(403, "Forbidden", {"Connection": "close"})
        if method == "GET" and req.uri == "/airdows/sync" and self.rooms:
            return self.rooms.response(session)
        if method == "SETUP":
            async with self._setup_lock:
                if self.config.quality_mode == QualityMode.CLASSIC and (
                    "transport" not in req.headers or req.body
                ):
                    return RtspResponse(461, "Unsupported Transport")
                previous = self._owner
                switching = previous not in (None, session)
                if switching and not (self.config.allow_handoff and self.approve_switch):
                    return RtspResponse(453, "Not Enough Bandwidth")
                if not await self._can_start(session):
                    return RtspResponse(403, "Forbidden", {"Connection": "close"})
                if self.config.ask_before_play and not session.approved:
                    key = session.fingerprint()
                    if not key or key not in self.config.trusted_controllers:
                        choice = None
                        if self.approve:
                            with contextlib.suppress(TimeoutError):
                                choice = await asyncio.wait_for(
                                    self.approve(session.peer_ip, bool(key)), 18
                                )
                        if choice not in ("once", "trust") or not await self._can_start(session):
                            return RtspResponse(403, "Forbidden", {"Connection": "close"})
                        if choice == "trust" and key:
                            self.config.change_and_save(
                                trusted_controllers=[*self.config.trusted_controllers, key]
                            )
                    session.approved = True
                if switching:
                    # Ask even for trusted controllers. Release the old receiver
                    # only when a validated new stream is actually ready.
                    async def replace():
                        if previous is not self._owner:
                            if not self._can_receive(session):
                                raise PermissionError("Access changed")
                            return
                        accepted = False
                        with contextlib.suppress(TimeoutError):
                            accepted = await asyncio.wait_for(
                                self.approve_switch(session.peer_ip, session._client_name), 16
                            )
                        if (
                            not accepted
                            or not self.config.allow_handoff
                            or not await self._can_start(session)
                        ):
                            raise PermissionError("Switch declined")
                        if self._owner is previous:
                            await self.disconnect()
                        if not self._can_receive(session):
                            raise PermissionError("Access changed")

                    session.before_stream = replace
                # A connection can outlive an advertisement or timing change.
                session.ptp = self._ptp if self.ptp_available else None
                try:
                    return await session.handle(req)
                except PermissionError:
                    await session._stop_audio()
                    return RtspResponse(453, "Not Enough Bandwidth", {"Connection": "close"})
                finally:
                    session.before_stream = None
                    if session.has_audio:
                        self._owner = session
                    elif self._owner is session:
                        self._owner = None
        if method == "TEARDOWN":
            response = await session.handle(req)
            if not session.has_audio:
                session.approved = False
                if self._owner is session:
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
            or self.blocked
            or (self.config.trusted_only and self._allowed_ip != local_ip)
            or (self.config.lock_receiver and not unlocked())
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
        self._sessions[session] = writer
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
                chunks_from_plaintext = secure is None
                chunks = [data] if secure is None else secure.feed(data)
                for chunk in chunks:
                    for req in parser.feed(chunk):
                        if secure is not None and chunks_from_plaintext:
                            return
                        try:
                            resp = await self._dispatch(session, req)
                        except (ValueError, OverflowError, TypeError, KeyError, IndexError):
                            log.warning("Invalid %.32s request", req.method)
                            resp = RtspResponse(400, "Bad Request")
                        except Exception:
                            log.exception("RTSP handler error for %.32s", req.method)
                            resp = RtspResponse(500, "Internal Server Error")

                        log.debug("%s %s -> %d", peer_ip, req.method, resp.status)
                        if resp.status >= 400:
                            log.warning("Request %.32s returned %d", req.method, resp.status)
                        resp.protocol = req.protocol
                        wire = resp.encode(cseq=req.cseq)
                        if secure is not None:
                            wire = secure.encrypt(wire)
                        writer.write(wire)
                        await asyncio.wait_for(writer.drain(), timeout=15)

                        if secure is None and session.secure is not None:
                            secure = session.secure
                            parser = RtspMessageParser()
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
                self._sessions.pop(session, None)
                self._clients.pop(writer, None)
                writer.close()
                with contextlib.suppress(Exception):
                    await writer.wait_closed()
