"""Cryptographic primitives and pairing protocols for Airdows."""

from .fairplay import FairPlayContext
from .hap import PairingError, PairSetupServer, PairVerifyServer, SecureChannel
from .keys import control_channel_keys, hkdf_sha512
from .srp import SrpServer
from .tlv8 import Tag
from .tlv8 import decode as tlv_decode
from .tlv8 import decode_ordered as tlv_decode_ordered
from .tlv8 import encode as tlv_encode

__all__ = [
    "FairPlayContext",
    "PairSetupServer",
    "PairVerifyServer",
    "PairingError",
    "SecureChannel",
    "SrpServer",
    "Tag",
    "control_channel_keys",
    "hkdf_sha512",
    "tlv_decode",
    "tlv_decode_ordered",
    "tlv_encode",
]
