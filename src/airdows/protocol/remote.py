"""Send player commands only to the owner of the current audio stream."""

from __future__ import annotations

import asyncio
import contextlib
import plistlib
import re

from cryptography.exceptions import InvalidTag
from zeroconf.asyncio import AsyncServiceInfo, AsyncZeroconf

from ..crypto import SecureChannel
from ..crypto.keys import event_channel_keys

COMMANDS = {"play": 0, "pause": 1, "toggle": 2, "next": 4, "previous": 5, "seek": 45}
_CLASSIC = {"toggle": "playpause", "next": "nextitem", "previous": "previtem"}


def supported_commands(items: object) -> frozenset[int] | None:
    """Some senders serialize each individual command description as a bplist."""
    if not isinstance(items, list):
        return None
    enabled = set()
    known = False
    for item in items[:128]:
        if isinstance(item, bytes) and len(item) < 65536:
            try:
                item = plistlib.loads(item)
            except (ValueError, TypeError, OverflowError, plistlib.InvalidFileException):
                continue
        if isinstance(item, dict):
            number = item.get("kCommandInfoCommandKey")
            if isinstance(number, int) and number in COMMANDS.values():
                known = True
                if item.get("kCommandInfoEnabledKey", True):
                    enabled.add(number)
    return frozenset(enabled) if known or not items else None


class EventRemote:
    """AirPlay 2 audio session's reverse RTSP connection, with independent framing."""

    def __init__(self, writer: asyncio.StreamWriter, secret: bytes | None) -> None:
        self.writer = writer
        self.channel = SecureChannel(*event_channel_keys(secret)) if secret else None
        self.sequence = 0
        self.pending: asyncio.Future[bool] | None = None

    async def send(self, command: int, position: float | None = None) -> bool:
        if self.writer.is_closing() or self.pending is not None:
            return False
        self.sequence += 1
        message_body = {"type": "sendMediaRemoteCommand", "modernMediaRemoteCommand": command}
        if position is not None:
            message_body["modernMediaRemoteCommandOptions"] = {
                "kMRMediaRemoteOptionPlaybackPosition": position
            }
        body = plistlib.dumps(
            message_body,
            fmt=plistlib.FMT_BINARY,
        )
        message = (
            f"POST /command RTSP/1.0\r\nCSeq: {self.sequence}\r\n"
            "Content-Type: application/x-apple-binary-plist\r\n"
            f"Content-Length: {len(body)}\r\n\r\n"
        ).encode() + body
        self.pending = asyncio.get_running_loop().create_future()
        try:
            async with asyncio.timeout(3):
                self.writer.write(self.channel.encrypt(message) if self.channel else message)
                await self.writer.drain()
                return await self.pending
        except OSError:
            return False
        finally:
            self.pending = None

    async def read_replies(self, reader: asyncio.StreamReader) -> None:
        buf = bytearray()
        try:
            while chunk := await reader.read(4096):
                buf.extend(b"".join(self.channel.feed(chunk)) if self.channel else chunk)
                if len(buf) > 131072:
                    break
                while (end := buf.find(b"\r\n\r\n")) >= 0:
                    lines = bytes(buf[:end]).split(b"\r\n")
                    headers = {}
                    for line in lines[1:]:
                        name, _, value = line.partition(b":")
                        headers[name.lower()] = value.strip()
                    length = int(headers.get(b"content-length", b"0"))
                    if not 0 <= length <= 65536:
                        return
                    if len(buf) < end + 4 + length:
                        break
                    del buf[: end + 4 + length]
                    if b"cseq" in headers and int(headers[b"cseq"]) != self.sequence:
                        continue
                    if self.pending and not self.pending.done():
                        self.pending.set_result(
                            bool(re.match(rb"(?:RTSP|HTTP)/1\.\d 2\d\d\b", lines[0]))
                        )
        except (OSError, InvalidTag, ValueError):
            pass
        finally:
            if self.pending and not self.pending.done():
                self.pending.set_result(False)


class ClassicRemote:
    """Use only a DACP service advertised by the actual RAOP peer."""

    def __init__(self, peer: str, local: str) -> None:
        self.peer = peer
        self.local = local
        self.service = ""
        self.token = ""
        self.port: int | None = None

    def observe(self, headers: dict[str, str]) -> None:
        service = headers.get("dacp-id", "")
        token = headers.get("active-remote", "")
        if re.fullmatch(r"[0-9a-fA-F]{1,16}", service) and service != self.service:
            if self.service:
                self.token = ""
            self.service = service
            self.port = None
        if re.fullmatch(r"[0-9]{1,10}", token):
            self.token = token

    async def resolve(self) -> int | None:
        kind = "_dacp._tcp.local."
        info = AsyncServiceInfo(kind, f"iTunes_Ctrl_{self.service}.{kind}")
        zc = AsyncZeroconf(interfaces=[self.local])
        try:
            if await info.async_request(zc.zeroconf, 1700) and self.peer in info.parsed_addresses():
                return info.port
        finally:
            await zc.async_close()
        return None

    async def send(self, command: str) -> bool:
        if not self.service or not self.token or command not in _CLASSIC:
            return False
        async with asyncio.timeout(4):
            if not self.port:
                self.port = await self.resolve()
            if not self.port:
                return False
            reader, writer = await asyncio.open_connection(self.peer, self.port, limit=8192)
            try:
                writer.write(
                    (
                        f"GET /ctrl-int/1/{_CLASSIC[command]} HTTP/1.1\r\n"
                        f"Host: {self.peer}:{self.port}\r\nActive-Remote: {self.token}\r\n"
                        "Connection: close\r\n\r\n"
                    ).encode()
                )
                await writer.drain()
                return bool(re.match(rb"HTTP/1\.\d 2\d\d\b", await reader.readline()))
            finally:
                writer.close()
                with contextlib.suppress(OSError):
                    await writer.wait_closed()
