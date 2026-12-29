"""Per-connection AirPlay 2 and RAOP RTSP control session."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import logging
import math
import plistlib
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from enum import IntEnum

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from ..crypto import (
    FairPlayContext,
    PairingError,
    PairSetupServer,
    PairVerifyServer,
    SecureChannel,
    Tag,
    control_channel_keys,
    tlv_decode,
    tlv_encode,
)
from .remote import COMMANDS, ClassicRemote, EventRemote, supported_commands
from .rtp import (
    AudioPacket,
    AudioPacketDecryptor,
    BufferedAudioTcpServer,
    RealtimeAudioUdpServer,
    StreamCipherMode,
)
from .rtsp import (
    MAX_COVER_BYTES,
    RtspRequest,
    RtspResponse,
    TrackMetadata,
    display_string,
    parse_dmap_metadata,
)
from .timing import NtpTimingServer, PlaybackClock, PtpClockService

log = logging.getLogger("airdows.protocol.session")

STREAM_TYPE_REALTIME = 96
STREAM_TYPE_BUFFERED = 103


class AudioCodec(IntEnum):
    """Audio codecs, numbered using the AirPlay compression bit flags."""

    PCM = 1
    ALAC = 2
    AAC_LC = 4
    AAC_ELD = 8
    OPUS = 32


@dataclass
class AudioStreamConfig:
    """Negotiated audio stream configuration passed to the decoder/player."""

    codec: AudioCodec
    sample_rate: int = 44100
    channels: int = 2
    bit_depth: int = 16
    samples_per_frame: int = 352
    fmtp: list[int] = field(default_factory=list)
    asc: bytes = b""
    stream_type: int = STREAM_TYPE_REALTIME
    clock: PlaybackClock | None = field(default=None, repr=False, compare=False)

    @property
    def reorder_wait(self) -> int:
        """Allow about 80 ms for retransmits, bounded for unusual packet sizes."""
        return max(2, min(32, round(0.080 * self.sample_rate / self.samples_per_frame)))


@dataclass
class ReceiverCallbacks:
    """Hooks delivered by the protocol engine to audio output and UI."""

    on_session_start: Callable[[str, AudioStreamConfig], None] = lambda _name, _cfg: None
    on_audio_packet: Callable[[AudioPacket, AudioStreamConfig], None] = lambda _pkt, _cfg: None
    on_volume: Callable[[float], None] = lambda _db: None
    read_volume: Callable[[], float | None] = lambda: None
    on_metadata: Callable[[TrackMetadata], None] = lambda _meta: None
    on_flush: Callable[[int | None], None] = lambda _seq: None
    on_pause: Callable[[], None] = lambda: None
    on_rate: Callable[[bool], None] = lambda _playing: None
    buffer_full: Callable[[], bool] = lambda: False
    on_session_end: Callable[[], None] = lambda: None
    on_pin_requested: Callable[[str], None] = lambda _pin: None


def _codec_from_audio_format(audio_format: int, ct: int | None) -> AudioCodec:
    # A specific audioFormat is unambiguous. Some senders use ordinal
    # compression values and others use flags, particularly for AAC.
    if audio_format & 0x003C0000:
        return AudioCodec.ALAC
    if audio_format & 0x00C00000:
        return AudioCodec.AAC_LC
    if audio_format & 0x18F000000:
        return AudioCodec.AAC_ELD
    if audio_format & 0x70000000:
        return AudioCodec.OPUS
    if audio_format & 0x0003FFFC:
        return AudioCodec.PCM
    if ct is not None:
        if int(ct) == 3:
            return AudioCodec.AAC_LC
        return AudioCodec(int(ct))
    return AudioCodec.ALAC


def _data_field(value: object, limit: int = 4096) -> bytes:
    if value is None:
        return b""
    if not isinstance(value, bytes) or len(value) > limit:
        raise ValueError("Invalid binary field")
    return value


def _format_defaults(audio_format: int) -> tuple[int, int, int]:
    """Return sample rate, channels, depth for single-bit AirPlay audio formats."""
    bit = audio_format.bit_length() - 1
    if 2 <= bit <= 17:
        rate = (8000, 16000, 24000, 32000, 44100, 44100, 48000, 48000)[(bit - 2) // 2]
        return rate, 1 + bit % 2, 24 if bit in (12, 13, 16, 17) else 16
    if 26 <= bit <= 32:
        return (16000, 24000, 16000, 24000, 48000, 44100, 48000)[bit - 26], 1, 16
    return (48000 if bit in (20, 21, 23, 25) else 44100, 2, 24 if bit in (19, 21) else 16)


def buffered_format(cfg: AudioStreamConfig, ssrc: int) -> AudioStreamConfig:
    """A buffered sender can change formats without another SETUP.

    For the six advertised stereo formats the high byte of SSRC is the
    audioFormat bit index. Leave ordinary RTP identifiers alone.
    """
    if cfg.stream_type != STREAM_TYPE_BUFFERED or ssrc not in (
        0x12000000,
        0x13000000,
        0x14000000,
        0x15000000,
        0x16000000,
        0x17000000,
    ):
        return cfg
    fmt = 1 << (ssrc >> 24)
    codec = _codec_from_audio_format(fmt, None)
    rate, channels, depth = _format_defaults(fmt)
    if (cfg.codec, cfg.sample_rate, cfg.channels) == (codec, rate, channels) and (
        codec != AudioCodec.ALAC or cfg.bit_depth == depth
    ):
        return cfg
    return replace(
        cfg,
        codec=codec,
        sample_rate=rate,
        channels=channels,
        bit_depth=depth,
        samples_per_frame=352 if codec == AudioCodec.ALAC else 1024,
        fmtp=[],
        asc=b"",
    )


class AirPlayControlSession:
    """Handles RTSP/HTTP commands, pairing, FairPlay, stream setup, and metadata."""

    def __init__(
        self,
        identity: Ed25519PrivateKey,
        device_id: str,
        info_provider: Callable[[], dict],
        *,
        pin: bytes = b"3939",
        require_pin: bool = False,
        credentials: dict[bytes, bytes] | None = None,
        on_pair: Callable[[bytes, bytes], None] | None = None,
        callbacks: ReceiverCallbacks | None = None,
        bind: str = "0.0.0.0",
        local_ip: str = "127.0.0.1",
        peer_ip: str = "127.0.0.1",
        ptp: PtpClockService | None = None,
    ) -> None:
        self.identity = identity
        self.device_id = device_id
        self.info_provider = info_provider
        self.pin = pin
        self.require_pin = require_pin
        self.credentials = credentials if credentials is not None else {}
        self.on_pair = on_pair
        self.callbacks = callbacks or ReceiverCallbacks()
        self.bind = bind
        self.local_ip = local_ip
        self.peer_ip = peer_ip
        self.ptp = ptp
        self._clock_service: PtpClockService | NtpTimingServer | None = None

        self.secure: SecureChannel | None = None
        self.pairing_secret: bytes | None = None
        self._pair_setup = PairSetupServer(pin=pin, identity=identity, device_id=device_id.encode())
        self._pair_verify: PairVerifyServer | None = None
        self._fairplay = FairPlayContext()

        self._client_name = "iPhone"
        self._volume_db = 0.0
        self._metadata = TrackMetadata()
        self._raop_stream_cfg: AudioStreamConfig | None = None

        self._event_server: asyncio.Server | None = None
        self._remote: EventRemote | None = None
        self._classic = ClassicRemote(peer_ip, local_ip)
        self._enabled: frozenset[int] | None = None
        self._event_port = 0
        self._timing_server: NtpTimingServer | None = None
        self._timing_port = 0
        self._audio_servers: list[RealtimeAudioUdpServer | BufferedAudioTcpServer] = []
        self._active_stream_cfg: AudioStreamConfig | None = None
        self._stream_id: int | None = None
        self.last_packet_at = 0.0
        self.before_stream = None
        self.approved = False
        self._progress = (0.0, 0.0, 0.0)
        self._playing = True
        self.last_sequence = None
        self.udp_gaps = None
        self._bg_tasks: list[asyncio.Task] = []

    @property
    def has_audio(self) -> bool:
        return self._active_stream_cfg is not None

    def fingerprint(self):
        pair = self._pair_verify
        if not (self.require_pin and self.secure and pair and pair.completed and pair.verified_key):
            return None
        return hashlib.sha256(pair.verified_key).hexdigest()

    def progress(self):
        elapsed, duration, since = self._progress
        if self._playing and since:
            elapsed += max(0, time.monotonic() - since)
        return min(duration, elapsed), duration

    def _set_progress(self, elapsed, duration):
        with contextlib.suppress(ValueError, TypeError, OverflowError):
            elapsed, duration = float(elapsed), float(duration)
            if 0 <= elapsed <= duration and 0 < duration <= 86400:
                self._progress = (elapsed, duration, time.monotonic())

    def _set_playing(self, playing):
        if self._playing != playing:
            self._set_progress(*self.progress())
            self._playing = playing

    async def seek(self, position):
        _, duration = self.progress()
        if not self._remote or "seek" not in self.controls(False) or not 0 <= position <= duration:
            return False
        if await self._remote.send(COMMANDS["seek"], float(position)):
            self._set_progress(position, duration)
            return True
        return False

    def controls(self, paused: bool) -> dict[str, int]:
        if not self.has_audio:
            return {}
        if self._remote:
            enabled = self._enabled
            available = {k: v for k, v in COMMANDS.items() if enabled is None or v in enabled}
            if enabled is None or not self._progress[1]:
                available.pop("seek", None)
            if "toggle" not in available:
                action = "play" if paused else "pause"
                if action in available:
                    available["toggle"] = available[action]
            return available
        if self._classic.service and self._classic.token:
            return {k: COMMANDS[k] for k in ("toggle", "next", "previous")}
        return {}

    async def send_control(self, action: str, paused: bool) -> bool:
        command = self.controls(paused).get(action)
        if command is None or action == "seek":
            return False
        if self._remote:
            return await self._remote.send(command)
        task = asyncio.create_task(self._classic.send(action))
        self._bg_tasks.append(task)
        try:
            return await task
        finally:
            if task in self._bg_tasks:
                self._bg_tasks.remove(task)

    def _deliver(self, packet: AudioPacket, cfg: AudioStreamConfig) -> None:
        if self._active_stream_cfg is cfg:
            if cfg.stream_type == STREAM_TYPE_REALTIME:
                self._set_playing(True)
                if self.last_sequence is not None:
                    gap = (packet.sequence - self.last_sequence - 1) & 0xFFFF
                    if gap < 32768:
                        self.udp_gaps = (self.udp_gaps or 0) + gap
                self.last_sequence = packet.sequence
            self.last_packet_at = time.monotonic()
            self.callbacks.on_audio_packet(packet, cfg)

    async def handle(self, req: RtspRequest) -> RtspResponse:
        """Dispatch one incoming RTSP/HTTP request asynchronously."""
        method = req.method.upper()
        uri = req.uri.split("?", 1)[0]

        if req.protocol.startswith("HTTP/") and method == "GET" and uri in ("/", "/health"):
            log.info("Airdows connectivity check reached the receiver")
            return RtspResponse(
                200,
                "OK",
                {
                    "Content-Type": "text/plain; charset=utf-8",
                    "Cache-Control": "no-store",
                    "Connection": "close",
                },
                b"Airdows is reachable.\n\nOpen Control Center, hold Now Playing and tap AirPlay. "
                b"If the speaker is missing, this network may be filtering Bonjour discovery.",
            )
        if method == "OPTIONS":
            return RtspResponse(
                200,
                "OK",
                {
                    "Public": (
                        "ANNOUNCE, SETUP, RECORD, PAUSE, FLUSH, TEARDOWN, "
                        "OPTIONS, GET_PARAMETER, SET_PARAMETER, POST, GET, "
                        "FLUSHBUFFERED, SETRATEANCHORTIME, SETPEERS"
                    )
                },
            )
        if method == "GET" and uri == "/info":
            info = self.info_provider()
            level = self.callbacks.read_volume()
            if level is not None:
                info["initialVolume"] = level
                info["volumeControlType"] = 3
            return self._plist_response(info)
        if uri == "/pair-pin-start":
            if self.require_pin:
                self.callbacks.on_pin_requested(self.pin.decode("utf-8", errors="replace"))
            return RtspResponse(200, "OK")
        if self.secure is not None and uri in ("/pair-setup", "/pair-verify"):
            return RtspResponse(455, "Method Not Valid in This State")
        if uri == "/pair-setup":
            return self._handle_pair_setup(req)
        if uri == "/pair-verify":
            return self._handle_pair_verify(req)
        if self.require_pin and self.secure is None:
            return RtspResponse(403, "Forbidden")
        self._classic.observe(req.headers)
        if uri in ("/fp-setup", "/fp-setup2"):
            reply = self._fairplay.handle_fp_setup(req.body)
            return RtspResponse(200, "OK", {"Content-Type": "application/octet-stream"}, reply)
        if method == "ANNOUNCE":
            return self._handle_announce(req)
        if method == "SETUP":
            return await self._handle_setup(req)
        if method == "RECORD":
            self._set_playing(True)
            if self._active_stream_cfg and self._active_stream_cfg.stream_type == STREAM_TYPE_BUFFERED:
                self.callbacks.on_rate(True)
            return RtspResponse(200, "OK", {"Audio-Latency": "0"})
        if method in ("FLUSHBUFFERED", "SETRATEANCHORTIME"):
            body = plistlib.loads(req.body) if req.body else {}
            if not isinstance(body, dict):
                return RtspResponse(400, "Bad Request")
            if method == "SETRATEANCHORTIME":
                if self._active_stream_cfg:
                    playing = float(body.get("rate", 1)) > 0
                    clock = self._active_stream_cfg.clock
                    if clock:
                        clock.set_rate_anchor(body if playing else {})
                    self._set_playing(playing)
                    self.callbacks.on_rate(playing)
            else:
                until = int(body["flushUntilSeq"]) if "flushUntilSeq" in body else None
                start = int(body["flushFromSeq"]) if "flushFromSeq" in body else None
                for srv in self._audio_servers:
                    if isinstance(srv, BufferedAudioTcpServer):
                        srv.flush(until, start)
                if start is None:
                    self.callbacks.on_flush(until)
            return RtspResponse(200, "OK")
        if method == "FLUSH" or uri == "/flush":
            self.last_sequence = None
            return self._handle_flush(req)
        if method == "PAUSE":
            self._set_playing(False)
            self.callbacks.on_pause()
            return RtspResponse(200, "OK")
        if method == "TEARDOWN":
            if req.body:
                body = plistlib.loads(req.body)
                if isinstance(body, dict) and body.get("streams"):
                    for stream in body["streams"]:
                        if self.has_audio and stream.get("streamID", self._stream_id) == self._stream_id:
                            await self._stop_audio()
                    return RtspResponse(200, "OK")
            await self.close()
            return RtspResponse(200, "OK", {"Connection": "close"})
        if method == "GET_PARAMETER":
            return self._handle_get_parameter(req)
        if method == "SET_PARAMETER":
            return self._handle_set_parameter(req)
        if method in ("SETPEERS", "SETPEERSX"):
            return RtspResponse(200, "OK")
        if uri in ("/feedback", "/audioMode", "/command") or method == "POST":
            return self._handle_misc_post(uri, req)
        return RtspResponse(501, "Not Implemented")

    def _plist_response(self, obj: dict) -> RtspResponse:
        return RtspResponse(
            200,
            "OK",
            {"Content-Type": "application/x-apple-binary-plist"},
            plistlib.dumps(obj, fmt=plistlib.FMT_BINARY),
        )

    def _tlv_response(self, body: bytes) -> RtspResponse:
        return RtspResponse(
            200,
            "OK",
            {"Content-Type": "application/pairing+tlv8"},
            body,
        )

    def _enable_control_encryption(self) -> None:
        if self.pairing_secret is None:
            return
        read_key, write_key = control_channel_keys(self.pairing_secret)
        self.secure = SecureChannel(read_key=read_key, write_key=write_key)

    def _handle_pair_setup(self, req: RtspRequest) -> RtspResponse:
        try:
            reply = self._pair_setup.handle(req.body)
        except PairingError as exc:
            log.warning("pair-setup failed: %s", exc)
            return self._tlv_response(
                tlv_encode({Tag.STATE: b"\x02", Tag.ERROR: bytes((exc.tlv_error,))})
            )

        if self._pair_setup.controller_id and self._pair_setup.controller_ltpk:
            self.credentials[self._pair_setup.controller_id] = self._pair_setup.controller_ltpk
            if self.on_pair is not None:
                self.on_pair(self._pair_setup.controller_id, self._pair_setup.controller_ltpk)
        elif self._pair_setup.pairing_secret is not None:
            self.pairing_secret = self._pair_setup.pairing_secret
            self._enable_control_encryption()
        return self._tlv_response(reply)

    def _handle_pair_verify(self, req: RtspRequest) -> RtspResponse:
        decoded = tlv_decode(req.body)
        state = int.from_bytes(decoded.get(Tag.STATE, b""), "little")
        if state == 1 or self._pair_verify is None:
            self._pair_verify = PairVerifyServer(
                identity=self.identity,
                device_id=self.device_id.encode("utf-8"),
                peer_resolver=lambda cid: self.credentials.get(cid),
            )
        try:
            reply = self._pair_verify.handle(req.body)
        except PairingError as exc:
            log.warning("pair-verify failed: %s", exc)
            return self._tlv_response(
                tlv_encode({Tag.STATE: b"\x02", Tag.ERROR: bytes((exc.tlv_error,))})
            )
        if self._pair_verify.completed and self._pair_verify.shared_secret is not None:
            self.pairing_secret = self._pair_verify.shared_secret
            self._enable_control_encryption()
        return self._tlv_response(reply)

    def _handle_announce(self, req: RtspRequest) -> RtspResponse:
        """Parse supported legacy RAOP SDP codec and format parameters."""
        sdp = req.body.decode("utf-8", errors="replace")
        codec = AudioCodec.ALAC
        fmtp_ints: list[int] = []
        sample_rate = 44100
        bit_depth = 16
        channels = 2
        spf = 352
        for raw_line in sdp.splitlines():
            line = raw_line.strip()
            if line.startswith("a=rtpmap:"):
                pcm_format = re.search(r"\bL(16|24)/(\d+)(?:/(\d+))?", line, re.I)
                if pcm_format:
                    codec = AudioCodec.PCM
                    bit_depth = int(pcm_format.group(1))
                    sample_rate = int(pcm_format.group(2))
                    channels = int(pcm_format.group(3) or 1)
                elif "AppleLossless" in line:
                    codec = AudioCodec.ALAC
                elif "mpeg4-generic" in line or "MP4A" in line.upper():
                    codec = AudioCodec.AAC_LC
            elif line.startswith("a=fmtp:"):
                parts = line.split(" ", 1)
                if len(parts) == 2:
                    nums = [int(x) for x in parts[1].split() if x.isdigit()]
                    fmtp_ints = nums
                    if nums:
                        spf = nums[0]
                    if len(nums) >= 7:
                        channels = nums[6]
                    if len(nums) >= 11:
                        sample_rate = nums[10]
            elif line.startswith(("a=rsaaeskey:", "a=fpaeskey:", "a=aesiv:")):
                return RtspResponse(461, "Unsupported Transport")
            elif line.startswith("i="):
                self._client_name = display_string(line[2:]) or self._client_name
        if codec == AudioCodec.ALAC and len(fmtp_ints) >= 3:
            bit_depth = fmtp_ints[2]
        if (
            not 8000 <= sample_rate <= 192000
            or channels not in (1, 2)
            or bit_depth not in (16, 24)
            or not 1 <= spf <= 8192
        ):
            return RtspResponse(415, "Unsupported Media Type")
        self._raop_stream_cfg = AudioStreamConfig(
            codec=codec,
            sample_rate=sample_rate,
            bit_depth=bit_depth,
            channels=channels,
            samples_per_frame=spf,
            fmtp=fmtp_ints,
            stream_type=STREAM_TYPE_REALTIME,
        )
        return RtspResponse(200, "OK")

    async def _ensure_event_and_timing(self, timing_protocol: str | None) -> dict:
        if self._event_server is None:
            self._event_server = await asyncio.start_server(self._handle_event_conn, self.bind, 0)
            self._event_port = self._event_server.sockets[0].getsockname()[1]
        if self._timing_server is None:
            self._timing_server = NtpTimingServer(self.bind)
            self._timing_port = await self._timing_server.start()

        use_ptp = timing_protocol == "PTP" and self.ptp is not None
        self._clock_service = self.ptp if use_ptp else None
        return {
            "eventPort": self._event_port,
            "timingPort": 0 if use_ptp else self._timing_port,
            "timingPeerInfo": {
                "Addresses": [self.local_ip],
                "ID": self.device_id,
                "SupportsClockPortMatchingOverride": True,
            },
        }

    async def _handle_event_conn(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        if (
            self._event_server is None
            or not self._event_server.is_serving()
            or self._remote is not None
            or writer.get_extra_info("peername")[0] != self.peer_ip
        ):
            writer.close()
            return
        self._remote = EventRemote(writer, self.pairing_secret)
        try:
            await self._remote.read_replies(reader)
        finally:
            self._remote = None
            writer.close()
            with contextlib.suppress(Exception):
                await writer.wait_closed()

    async def _handle_setup(self, req: RtspRequest) -> RtspResponse:
        # Legacy RAOP text-header SETUP (Transport: RTP/AVP/UDP;...)
        if "transport" in req.headers and not req.body:
            return await self._handle_raop_setup(req)

        try:
            body = plistlib.loads(req.body) if req.body else {}
        except (ValueError, plistlib.InvalidFileException):
            return RtspResponse(400, "Bad Request")
        if not isinstance(body, dict):
            return RtspResponse(400, "Bad Request")

        if isinstance(body.get("name"), str):
            self._client_name = display_string(body["name"]) or self._client_name

        ekey = _data_field(body.get("ekey"))
        eiv = _data_field(body.get("eiv"), 16)
        streams = body.get("streams")
        if not streams:
            ports = await self._ensure_event_and_timing(body.get("timingProtocol"))
            peer_timing = int(body.get("timingPort", 0) or 0)
            if 0 < peer_timing <= 65535 and self._timing_server is not None and ports["timingPort"]:
                self._timing_server.start_peer_probe(self.peer_ip, peer_timing)
                self._clock_service = self._timing_server
            return self._plist_response(ports)

        if not isinstance(streams, list) or not all(isinstance(s, dict) for s in streams):
            return RtspResponse(400, "Bad Request")
        if sum(s.get("type", 96) in (96, 103) for s in streams) > 1:
            return RtspResponse(461, "Unsupported Transport")
        out_streams: list[dict] = []
        for idx, stream in enumerate(streams):
            stype = int(stream.get("type", STREAM_TYPE_REALTIME))
            if stype not in (STREAM_TYPE_REALTIME, STREAM_TYPE_BUFFERED):
                out_streams.append({"type": stype, "dataPort": 0})
                continue

            stream_id = int(stream.get("streamID", idx + 1))
            scid = int(stream.get("streamConnectionID", 0) or 0)
            audio_fmt = int(stream.get("audioFormat", 0) or 0)
            if audio_fmt and (audio_fmt.bit_count() != 1 or not 4 <= audio_fmt <= 1 << 32):
                return RtspResponse(415, "Unsupported Media Type")
            codec = _codec_from_audio_format(audio_fmt, stream.get("ct"))
            log.info(
                "Audio setup type=%d audioFormat=%#x ct=%s codec=%s",
                stype,
                audio_fmt,
                stream.get("ct"),
                codec.name,
            )
            sr, ch, depth = _format_defaults(audio_fmt)
            spf = 1024 if codec == AudioCodec.AAC_LC else 352
            cfg = AudioStreamConfig(
                codec=codec,
                sample_rate=int(stream.get("sr") or sr),
                channels=int(stream.get("ch") or ch),
                bit_depth=int(stream.get("ss") or depth),
                samples_per_frame=int(stream.get("spf") or spf),
                asc=_data_field(stream.get("asc")),
                stream_type=stype,
            )

            decryptor = AudioPacketDecryptor()
            shk = _data_field(stream.get("shk"), 32)
            s_ekey = _data_field(stream.get("ekey")) or ekey
            s_eiv = _data_field(stream.get("eiv"), 16) or eiv

            if shk:
                decryptor.update_cipher(StreamCipherMode.CHACHA20_POLY1305, shk)
            elif s_ekey and not (self._fairplay.last_phase1 and self._fairplay.last_phase2):
                return RtspResponse(461, "Unsupported Transport")

            if (
                not 8000 <= cfg.sample_rate <= 192000
                or cfg.channels not in (1, 2)
                or not 1 <= cfg.samples_per_frame <= 8192
                or cfg.bit_depth not in (16, 24)
            ):
                return RtspResponse(415, "Unsupported Media Type")
            await self._stop_audio()
            if self._clock_service:
                cfg.clock = PlaybackClock(cfg.sample_rate, self.peer_ip, self._clock_service)
            if stype == STREAM_TYPE_BUFFERED:
                srv: RealtimeAudioUdpServer | BufferedAudioTcpServer = BufferedAudioTcpServer(
                    decryptor,
                    lambda pkt, c=cfg: self._deliver(pkt, c),
                    bind=self.bind,
                    peer_ip=self.peer_ip,
                    buffer_full=self.callbacks.buffer_full,
                )
                data_port = await srv.start()
                stream_resp = {
                    "type": stype,
                    "streamID": stream_id,
                    "dataPort": data_port,
                    "audioBufferSize": 524288,
                }
            else:
                srv = RealtimeAudioUdpServer(
                    decryptor,
                    lambda pkt, c=cfg: self._deliver(pkt, c),
                    bind=self.bind,
                    peer_ip=self.peer_ip,
                    peer_control_port=int(stream.get("controlPort") or 0),
                    on_sync=cfg.clock.receive_sync if cfg.clock else None,
                    reorder_wait=cfg.reorder_wait,
                )
                data_port, ctrl_port = await srv.start()
                stream_resp = {
                    "type": stype,
                    "streamID": stream_id,
                    "dataPort": data_port,
                    "controlPort": ctrl_port,
                }

            if not shk and s_ekey and self._fairplay.last_phase1 and self._fairplay.last_phase2:
                srv.defer_until_key_ready()
                self._spawn_fairplay_decrypt(srv, s_ekey, s_eiv, scid)

            await self._begin_audio(srv, cfg, stream_id)
            out_streams.append(stream_resp)

        return self._plist_response({"streams": out_streams})

    def _spawn_fairplay_decrypt(
        self,
        srv: RealtimeAudioUdpServer | BufferedAudioTcpServer,
        ekey: bytes,
        eiv: bytes,
        scid: int,
    ) -> None:
        loop = asyncio.get_running_loop()

        async def _run() -> None:
            pair = await loop.run_in_executor(None, self._fairplay.derive_audio_aes_cbc, ekey, eiv, scid)
            if pair is not None:
                key, iv = pair
                srv.activate_key(StreamCipherMode.AES_128_CBC, key, iv)
            else:
                log.warning("Unsupported stream key. Stopping audio.")
                await srv.stop()

        self._bg_tasks.append(asyncio.create_task(_run()))

    async def _handle_raop_setup(self, req: RtspRequest) -> RtspResponse:
        await self._stop_audio()
        transport_ports = dict(re.findall(r"(control_port|timing_port)=(\d+)", req.headers["transport"]))
        if self._timing_server is None:
            self._timing_server = NtpTimingServer(self.bind)
            self._timing_port = await self._timing_server.start()
        peer_port = int(transport_ports.get("timing_port", "0"))
        if 0 < peer_port <= 65535:
            self._timing_server.start_peer_probe(self.peer_ip, peer_port)
        cfg = self._raop_stream_cfg or AudioStreamConfig(codec=AudioCodec.ALAC)
        if 0 < peer_port <= 65535:
            cfg.clock = PlaybackClock(cfg.sample_rate, self.peer_ip, self._timing_server)
        decryptor = AudioPacketDecryptor()
        srv = RealtimeAudioUdpServer(
            decryptor,
            lambda pkt, c=cfg: self._deliver(pkt, c),
            bind=self.bind,
            peer_ip=self.peer_ip,
            peer_control_port=int(transport_ports.get("control_port", "0")),
            on_sync=cfg.clock.receive_sync if cfg.clock else None,
            reorder_wait=cfg.reorder_wait,
        )
        data_port, ctrl_port = await srv.start()
        await self._begin_audio(srv, cfg, 1)
        transport = (
            f"RTP/AVP/UDP;unicast;mode=record;server_port={data_port};"
            f"control_port={ctrl_port};timing_port={self._timing_port}"
        )
        return RtspResponse(200, "OK", {"Transport": transport, "Session": "1"})

    def _handle_flush(self, req: RtspRequest) -> RtspResponse:
        seq: int | None = None
        rtp_info = req.headers.get("rtp-info", "")
        match = re.search(r"seq=(\d+)", rtp_info)
        if match:
            seq = int(match.group(1))
        for srv in self._audio_servers:
            srv.flush(seq)
        self.callbacks.on_flush(seq)
        return RtspResponse(200, "OK")

    def _handle_get_parameter(self, req: RtspRequest) -> RtspResponse:
        query = req.body.decode("utf-8", errors="replace")
        if "volume" in query:
            level = self.callbacks.read_volume()
            body = f"volume: {self._volume_db if level is None else level:.6f}\r\n".encode()
            return RtspResponse(200, "OK", {"Content-Type": "text/parameters"}, body)
        return RtspResponse(200, "OK", {"Content-Type": "text/parameters"}, b"")

    def _handle_set_parameter(self, req: RtspRequest) -> RtspResponse:
        ct = req.content_type.lower()
        if "text/parameters" in ct or req.body.startswith((b"volume:", b"progress:")):
            text = req.body.decode("utf-8", errors="replace")
            for line in text.splitlines():
                if line.lower().startswith("progress:") and self._active_stream_cfg:
                    with contextlib.suppress(ValueError, ZeroDivisionError):
                        start, current, end = map(int, line.split(":", 1)[1].split("/"))
                        rate = self._active_stream_cfg.sample_rate
                        self._set_progress(
                            ((current - start) & 0xFFFFFFFF) / rate, ((end - start) & 0xFFFFFFFF) / rate
                        )
                if line.lower().startswith("volume:"):
                    try:
                        volume = float(line.split(":", 1)[1].strip())
                        if not math.isfinite(volume):
                            continue
                        self._volume_db = min(0.0, max(-144.0, volume))
                        if self.has_audio:
                            self.callbacks.on_volume(self._volume_db)
                    except ValueError:
                        pass
            return RtspResponse(200, "OK")

        if "x-dmap-tagged" in ct:
            self._merge_metadata(parse_dmap_metadata(req.body))
            return RtspResponse(200, "OK")

        if ct.startswith("image/"):
            self._merge_metadata(
                TrackMetadata(artwork=req.body, artwork_mime=ct.split(";", 1)[0].strip())
            )
            return RtspResponse(200, "OK")

        return RtspResponse(200, "OK")

    def _merge_metadata(self, incoming: TrackMetadata) -> None:
        incoming.title = display_string(incoming.title)
        incoming.artist = display_string(incoming.artist)
        incoming.album = display_string(incoming.album)
        if incoming.artwork and len(incoming.artwork) > MAX_COVER_BYTES:
            incoming.artwork = b""
            incoming.artwork_mime = ""
        previous = self._metadata
        if incoming.title and previous.title and previous.title != incoming.title:
            previous = TrackMetadata()
            self._progress = (0.0, 0.0, 0.0)
        self._metadata = TrackMetadata(
            title=incoming.title or previous.title,
            artist=incoming.artist or previous.artist,
            album=incoming.album or previous.album,
            artwork=previous.artwork if incoming.artwork is None else incoming.artwork or None,
            artwork_mime=previous.artwork_mime if incoming.artwork is None else incoming.artwork_mime,
        )
        if self.has_audio:
            self.callbacks.on_metadata(self._metadata)

    def _handle_misc_post(self, uri: str, req: RtspRequest) -> RtspResponse:
        if uri == "/command" and req.body:
            with contextlib.suppress(Exception):
                cmd = plistlib.loads(req.body)
                params = cmd.get("params", {})
                if cmd.get("type") == "updateMRSupportedCommands":
                    self._enabled = supported_commands(params.get("mrSupportedCommandsFromSender"))
                elif cmd.get("type") in ("updateMRState", "updateMRNowPlayingInfo"):
                    info = params.get("params", params)
                    prefix = "kMRMediaRemoteNowPlayingInfo"

                    def label(key):
                        value = info.get(prefix + key)
                        return value[:1024].strip() if isinstance(value, str) else ""

                    art = info.get(prefix + "ArtworkData")
                    self._merge_metadata(
                        TrackMetadata(
                            title=label("Title"),
                            artist=label("Artist"),
                            album=label("Album"),
                            artwork=art if isinstance(art, bytes) else None,
                            artwork_mime=label("ArtworkMIMEType"),
                        )
                    )
                    if prefix + "ElapsedTime" in info or prefix + "Duration" in info:
                        at, total = self.progress()
                        self._set_progress(
                            info.get(prefix + "ElapsedTime", at), info.get(prefix + "Duration", total)
                        )
        return RtspResponse(200, "OK")

    async def _begin_audio(self, server, cfg: AudioStreamConfig, stream_id: int) -> None:
        self._audio_servers.append(server)
        if self.before_stream:
            await self.before_stream()
        self.last_packet_at = time.monotonic()
        self._active_stream_cfg = cfg
        self._stream_id = stream_id
        self._set_playing(True)
        self.last_sequence = None
        self.udp_gaps = 0 if cfg.stream_type == STREAM_TYPE_REALTIME else None
        try:
            self.callbacks.on_session_start(self._client_name, cfg)
            if self._metadata != TrackMetadata():
                self.callbacks.on_metadata(self._metadata)
            if self.callbacks.read_volume() is None:
                self.callbacks.on_volume(self._volume_db)
        except Exception:
            await self._stop_audio()
            raise

    async def _stop_audio(self) -> None:
        for task in self._bg_tasks:
            task.cancel()
        self._bg_tasks.clear()

        for srv in self._audio_servers:
            await srv.stop()
        self._audio_servers.clear()
        if self.has_audio:
            self._active_stream_cfg = None
            self._metadata = TrackMetadata()
            self._stream_id = None
            self._progress = (0.0, 0.0, 0.0)
            self.callbacks.on_session_end()

    async def close(self) -> None:
        """Stop all stream, event, timing servers and background tasks."""
        await self._stop_audio()
        if self._event_server is not None:
            self._event_server.close()
            if self._remote is not None:
                self._remote.writer.close()
            with contextlib.suppress(Exception):
                await asyncio.wait_for(self._event_server.wait_closed(), 1.5)
            self._event_server = None

        if self._timing_server is not None:
            await self._timing_server.stop()
            self._timing_server = None
