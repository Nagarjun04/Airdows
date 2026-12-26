"""Use the installed Apple Bonjour service on Windows when it is available."""

import ctypes
import os
import socket
from pathlib import Path

import ifaddr
from zeroconf import ServiceInfo


class BonjourRegistration:
    """Keep the DNS-SD references alive for exactly the lifetime of the receiver."""

    def __init__(self, address: str, services: list[ServiceInfo]):
        interface = next(
            (a.index for a in ifaddr.get_adapters() if any(ip.ip == address for ip in a.ips)), None
        )
        if not interface:
            raise OSError("No interface found for Bonjour")
        # Load only the system library. Never search the working directory.
        path = Path(os.environ["SYSTEMROOT"]) / "System32" / "dnssd.dll"
        lib = ctypes.WinDLL(str(path), winmode=0x800)
        register = lib.DNSServiceRegister
        register.restype = ctypes.c_int32
        register.argtypes = [
            ctypes.POINTER(ctypes.c_void_p),
            ctypes.c_uint32,
            ctypes.c_uint32,
            ctypes.c_char_p,
            ctypes.c_char_p,
            ctypes.c_char_p,
            ctypes.c_char_p,
            ctypes.c_uint16,
            ctypes.c_uint16,
            ctypes.c_char_p,
            ctypes.c_void_p,
            ctypes.c_void_p,
        ]
        self._release = lib.DNSServiceRefDeallocate
        self._release.argtypes = [ctypes.c_void_p]
        self._release.restype = None
        self._refs = []
        try:
            for service in services:
                ref = ctypes.c_void_p()
                name = service.name.removesuffix("." + service.type)
                kind = service.type.removesuffix(".local.")
                # Bonjour publishes the host address for the selected interface.
                result = register(
                    ctypes.byref(ref),
                    0,
                    interface,
                    name.encode(),
                    kind.encode(),
                    b"local.",
                    None,
                    socket.htons(service.port),
                    len(service.text),
                    service.text,
                    None,
                    None,
                )
                if result:
                    raise OSError(f"DNSServiceRegister returned {result}")
                self._refs.append(ref)
        except BaseException:
            self.close()
            raise

    def close(self):
        while self._refs:
            self._release(self._refs.pop())
