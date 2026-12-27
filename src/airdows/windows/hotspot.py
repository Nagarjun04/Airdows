"""Recognize the usual iPhone Personal Hotspot route without reading the Wi-Fi name."""

from __future__ import annotations

import ctypes
import logging
import socket
import sys
from ipaddress import IPv4Address, IPv4Network

import ifaddr

log = logging.getLogger("airdows.windows.hotspot")
_HOTSPOT = IPv4Network("172.20.10.0/28")
_GATEWAY = _HOTSPOT[1]
_IF_TYPE_IEEE80211 = 71


class _ForwardRow(ctypes.Structure):
    """Windows MIB_IPFORWARDROW, with unused fields grouped as DWORDs."""

    _fields_ = [
        ("destination_mask_policy", ctypes.c_uint32 * 3),
        ("next_hop", ctypes.c_ubyte * 4),
        ("interface_index", ctypes.c_uint32),
        ("route_details", ctypes.c_uint32 * 9),
    ]


def _wifi_gateway(address: str) -> tuple[int, str] | None:
    """Look up the route in the local Windows IP table. No probe is sent."""
    api = ctypes.WinDLL("iphlpapi", winmode=0x800)
    route = api.GetBestRoute
    route.argtypes = (ctypes.c_uint32, ctypes.c_uint32, ctypes.POINTER(_ForwardRow))
    route.restype = ctypes.c_uint32
    row = _ForwardRow()
    destination = int.from_bytes(socket.inet_aton("8.8.8.8"), "little")
    source = int.from_bytes(socket.inet_aton(address), "little")
    if route(destination, source, ctypes.byref(row)):
        return None

    convert = api.ConvertInterfaceIndexToLuid
    convert.argtypes = (ctypes.c_uint32, ctypes.POINTER(ctypes.c_uint64))
    convert.restype = ctypes.c_uint32
    luid = ctypes.c_uint64()
    if convert(row.interface_index, ctypes.byref(luid)):
        return None
    # The most significant 16 bits of NET_LUID contain the interface type.
    if luid.value >> 48 != _IF_TYPE_IEEE80211:
        return None
    return row.interface_index, socket.inet_ntoa(bytes(row.next_hop))


def is_iphone_hotspot(address: str) -> bool:
    """Match a routed Wi-Fi client on the /28, excluding lookalike LANs and VPNs."""
    if sys.platform != "win32":
        return False
    try:
        if not _GATEWAY < IPv4Address(address) < _HOTSPOT.broadcast_address:
            return False
        route = _wifi_gateway(address)
        if not route or route[1] != str(_GATEWAY):
            return False
        return any(
            ip.ip == address and ip.network_prefix == _HOTSPOT.prefixlen
            for adapter in ifaddr.get_adapters()
            if adapter.index == route[0]
            for ip in adapter.ips
        )
    except (AttributeError, OSError, ValueError):
        log.debug("Could not identify the Wi-Fi route", exc_info=True)
        return False
