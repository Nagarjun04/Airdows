"""HAP TLV8 encoder and decoder (supports multi-fragment values > 255 bytes)."""

from __future__ import annotations

from collections.abc import Iterable
from enum import IntEnum

MAX_FRAGMENT = 255


class Tag(IntEnum):
    """HomeKit Accessory Protocol TLV8 item types (HAP spec Table 5-6)."""

    METHOD = 0x00
    IDENTIFIER = 0x01
    SALT = 0x02
    PUBLIC_KEY = 0x03
    PROOF = 0x04
    ENCRYPTED_DATA = 0x05
    STATE = 0x06
    ERROR = 0x07
    RETRY_DELAY = 0x08
    CERTIFICATE = 0x09
    SIGNATURE = 0x0A
    PERMISSIONS = 0x0B
    FRAGMENT_DATA = 0x0C
    FLAGS = 0x13
    SEPARATOR = 0xFF


def encode(items: Iterable[tuple[int, bytes]] | dict[int, bytes]) -> bytes:
    """Encode TLV8 entries, fragmenting values larger than 255 bytes."""
    pairs = items.items() if isinstance(items, dict) else items
    out = bytearray()
    for tag, raw in pairs:
        value = bytes(raw)
        if not value:
            out.extend((tag & 0xFF, 0))
            continue
        for offset in range(0, len(value), MAX_FRAGMENT):
            chunk = value[offset : offset + MAX_FRAGMENT]
            out.extend((tag & 0xFF, len(chunk)))
            out.extend(chunk)
    return bytes(out)


def _iter_items(data: bytes):
    idx = 0
    total = len(data)
    while idx < total:
        if idx + 2 > total:
            raise ValueError("Truncated TLV8 item header")
        tag = data[idx]
        length = data[idx + 1]
        idx += 2
        if idx + length > total:
            raise ValueError("Truncated TLV8 item value")
        yield tag, data[idx : idx + length]
        idx += length


def decode(data: bytes) -> dict[int, bytes]:
    """Decode TLV8 bytes into a dict, concatenating contiguous fragmented tags."""
    result: dict[int, bytes] = {}
    prev_tag: int | None = None
    for tag, value in _iter_items(data):
        if tag == Tag.SEPARATOR and not value:
            prev_tag = None
            continue
        if tag == prev_tag:
            result[tag] += value
        else:
            result[tag] = value
        prev_tag = tag
    return result


def decode_ordered(data: bytes) -> list[tuple[int, bytes]]:
    """Decode TLV8 bytes preserving order and merging adjacent identical tags."""
    items: list[tuple[int, bytes]] = []
    for tag, value in _iter_items(data):
        if items and items[-1][0] == tag and value:
            items[-1] = (tag, items[-1][1] + value)
        else:
            items.append((tag, value))
    return items
