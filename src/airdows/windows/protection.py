"""Current-user Windows Data Protection API for private receiver settings."""

import base64
import ctypes as ct
import json


class _Blob(ct.Structure):
    _fields_ = [("size", ct.c_uint32), ("data", ct.c_void_p)]


def _convert(value: bytes, *, encrypt: bool) -> bytes:
    # Current user only. No interactive prompt, including during sign-in.
    api = ct.WinDLL("crypt32.dll", use_last_error=True)
    operation = api.CryptProtectData if encrypt else api.CryptUnprotectData
    operation.argtypes = (
        ct.POINTER(_Blob),
        ct.c_void_p,
        ct.POINTER(_Blob),
        ct.c_void_p,
        ct.c_void_p,
        ct.c_uint32,
        ct.POINTER(_Blob),
    )
    operation.restype = ct.c_int
    raw = ct.create_string_buffer(value)
    source = _Blob(len(value), ct.addressof(raw))
    result = _Blob()
    try:
        if not operation(ct.byref(source), None, None, None, None, 1, ct.byref(result)):
            raise ct.WinError(ct.get_last_error())
        return ct.string_at(result.data, result.size)
    finally:
        ct.memset(raw, 0, len(value))
        if result.data:
            ct.memset(result.data, 0, result.size)
            ct.windll.kernel32.LocalFree(ct.c_void_p(result.data))


def protect(data: dict) -> str:
    payload = json.dumps(data, allow_nan=False).encode("utf-8")
    return base64.b64encode(_convert(payload, encrypt=True)).decode("ascii")


def unprotect(token: str) -> dict:
    payload = _convert(base64.b64decode(token, validate=True), encrypt=False)
    result = json.loads(payload)
    if not isinstance(result, dict):
        raise ValueError("Invalid private settings")
    return result
