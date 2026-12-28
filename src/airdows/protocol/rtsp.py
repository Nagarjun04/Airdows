"""Incremental RTSP/HTTP-1.1 parser and DAAP/DMAP metadata parser."""

from __future__ import annotations

import re
import struct
from dataclasses import dataclass, field

MAX_COVER_BYTES = 5 * 1024 * 1024
_TOKEN = re.compile(r"[A-Za-z0-9!#$%&'*+.^_`|~-]+")


def display_string(value: str) -> str:
    """Bound sender labels and keep each on one line across Tk, the tray and Windows."""
    return " ".join(value[:1024].replace("\x00", "").split())[:512]


@dataclass
class RtspRequest:
    """Parsed RTSP/1.0 or HTTP/1.1 request message."""

    method: str
    uri: str
    protocol: str
    headers: dict[str, str]
    body: bytes

    @property
    def cseq(self) -> str | None:
        return self.headers.get("cseq")

    @property
    def content_type(self) -> str:
        return self.headers.get("content-type", "")


@dataclass
class RtspResponse:
    """RTSP/1.0 or HTTP/1.1 response serializer."""

    status: int = 200
    reason: str = "OK"
    headers: dict[str, str] = field(default_factory=dict)
    body: bytes = b""
    protocol: str = "RTSP/1.0"

    def encode(self, cseq: str | None = None) -> bytes:
        hdrs = dict(self.headers)
        if cseq is not None and "CSeq" not in hdrs:
            hdrs["CSeq"] = cseq
        hdrs.setdefault("Content-Length", str(len(self.body)))
        hdrs.setdefault("Server", "AirTunes/366.0")
        lines = [f"{self.protocol} {self.status} {self.reason}"]
        lines.extend(f"{k}: {v}" for k, v in hdrs.items())
        return ("\r\n".join(lines) + "\r\n\r\n").encode("utf-8") + self.body


class RtspMessageParser:
    """Stateful incremental parser yielding complete :class:`RtspRequest` objects."""

    def __init__(self) -> None:
        self._buf = bytearray()

    def feed(self, data: bytes) -> list[RtspRequest]:
        self._buf.extend(data)
        requests: list[RtspRequest] = []
        while True:
            req = self._pop_one()
            if req is None:
                return requests
            requests.append(req)

    def _pop_one(self) -> RtspRequest | None:
        sep = self._buf.find(b"\r\n\r\n")
        if sep > 32768 or (sep < 0 and len(self._buf) > 32768):
            raise ValueError("Request headers too large")
        if sep == -1:
            return None
        header_block = bytes(self._buf[:sep]).decode("utf-8", errors="replace")
        lines = header_block.split("\r\n")
        parts = lines[0].split(" ", 2)
        if len(parts) != 3 or parts[2] not in ("RTSP/1.0", "HTTP/1.1", "HTTP/1.0"):
            raise ValueError("Invalid request line")
        method, uri, protocol = parts
        if not _TOKEN.fullmatch(method) or not uri or any(ord(c) < 32 for c in uri):
            raise ValueError("Invalid request target")
        headers: dict[str, str] = {}
        for line in lines[1:]:
            key, sep_char, value = line.partition(":")
            if (
                not sep_char
                or not _TOKEN.fullmatch(key)
                or any(ord(c) < 32 and c != "\t" for c in value)
            ):
                raise ValueError("Invalid request header")
            key = key.lower()
            if key == "transfer-encoding" or (key in ("content-length", "cseq") and key in headers):
                raise ValueError("Unsupported or ambiguous framing")
            headers[key] = value.strip(" \t")

        length = headers.get("content-length", "0")
        if not re.fullmatch(r"[0-9]{1,10}", length):
            raise ValueError("Invalid request size")
        content_len = int(length)
        if not 0 <= content_len <= 8 * 1024 * 1024:
            raise ValueError("Invalid request size")
        body_start = sep + 4
        if len(self._buf) < body_start + content_len:
            return None
        body = bytes(self._buf[body_start : body_start + content_len])
        del self._buf[: body_start + content_len]
        return RtspRequest(method=method, uri=uri, protocol=protocol, headers=headers, body=body)


@dataclass
class TrackMetadata:
    """Now-playing track metadata and artwork."""

    title: str = ""
    artist: str = ""
    album: str = ""
    artwork: bytes | None = None
    artwork_mime: str = ""


_CONTAINER_TAGS = {b"mlit", b"mlcl", b"mdcl", b"adbs", b"aply", b"agal", b"mcon"}
_TEXT_FIELD_MAP = {
    b"minm": "title",
    b"asar": "artist",
    b"asal": "album",
}


def parse_dmap_metadata(data: bytes) -> TrackMetadata:
    """Extract track title, artist, and album from an Apple DMAP/DAAP tag tree."""
    found: dict[str, str] = {}

    def _walk(buf: bytes, depth: int = 0) -> None:
        idx = 0
        limit = len(buf)
        while idx + 8 <= limit:
            tag = buf[idx : idx + 4]
            length = struct.unpack_from(">I", buf, idx + 4)[0]
            idx += 8
            if idx + length > limit:
                break
            value = buf[idx : idx + length]
            idx += length
            if tag in _CONTAINER_TAGS and depth < 16:
                _walk(value, depth + 1)
            elif tag in _TEXT_FIELD_MAP:
                found[_TEXT_FIELD_MAP[tag]] = value[:1024].decode("utf-8", errors="replace").strip()

    _walk(data)
    return TrackMetadata(
        title=found.get("title", ""),
        artist=found.get("artist", ""),
        album=found.get("album", ""),
    )
