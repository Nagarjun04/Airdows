"""Tests for HAP TLV8 encoding and decoding."""

import pytest

from airdows.crypto.tlv8 import Tag, decode, decode_ordered, encode


def test_tlv8_roundtrip_short_and_fragmented() -> None:
    large_key = bytes(range(256)) + bytes(range(128))  # 384 bytes -> 2 fragments
    encoded = encode(
        {
            Tag.STATE: b"\x02",
            Tag.PUBLIC_KEY: large_key,
            Tag.SALT: b"0123456789abcdef",
        }
    )
    decoded = decode(encoded)
    assert decoded[Tag.STATE] == b"\x02"
    assert decoded[Tag.PUBLIC_KEY] == large_key
    assert decoded[Tag.SALT] == b"0123456789abcdef"


def test_tlv8_separator_preserves_adjacent_same_tags() -> None:
    encoded = encode(
        [
            (Tag.IDENTIFIER, b"first"),
            (Tag.SEPARATOR, b""),
            (Tag.IDENTIFIER, b"second"),
        ]
    )
    ordered = decode_ordered(encoded)
    assert ordered == [
        (Tag.IDENTIFIER, b"first"),
        (Tag.SEPARATOR, b""),
        (Tag.IDENTIFIER, b"second"),
    ]


def test_tlv8_truncated_raises() -> None:
    with pytest.raises(ValueError):
        decode(b"\x01\x05abc")
    with pytest.raises(ValueError):
        decode(b"\x01")
