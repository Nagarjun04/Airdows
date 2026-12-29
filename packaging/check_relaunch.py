"""Exercise the installed tray app on a disposable Windows runner."""

import ctypes
import json
import os
import socket
import subprocess
import sys
import time
from ctypes import wintypes
from pathlib import Path
from tempfile import TemporaryDirectory

if os.environ.get("RUNNER_ENVIRONMENT") != "github-hosted":
    raise SystemExit("Only run this on an isolated GitHub-hosted Windows runner")

user = ctypes.WinDLL("user32")
user.FindWindowW.argtypes = (wintypes.LPCWSTR, wintypes.LPCWSTR)
user.FindWindowW.restype = wintypes.HWND
user.IsWindowVisible.argtypes = (wintypes.HWND,)
user.GetWindowLongW.argtypes = (wintypes.HWND, ctypes.c_int)
user.IsZoomed.argtypes = (wintypes.HWND,)
user.PostMessageW.argtypes = (wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)


def wait_until(predicate, message):
    deadline = time.monotonic() + 35
    while time.monotonic() < deadline:
        result = predicate()
        if result:
            return result
        time.sleep(0.1)
    raise AssertionError(message)


def panel():
    return user.FindWindowW("TkTopLevel", "Airdows")


def check_connection(conn, seq):
    conn.sendall(f"OPTIONS * RTSP/1.0\r\nCSeq: {seq}\r\n\r\n".encode())
    data = b""
    while b"\r\n\r\n" not in data:
        chunk = conn.recv(4096)
        assert chunk, "Reopening disconnected the AirPlay client"
        data += chunk
    assert data.startswith(b"RTSP/1.0 200") and f"CSeq: {seq}".encode() in data


def exercise(app, folder):
    config = Path(folder, "Airdows")
    config.mkdir()
    (config / "config.json").write_text(
        json.dumps({"port": 0, "bind_address": "127.0.0.1", "enable_ptp": False}), encoding="utf-8"
    )
    log = config / "airdows.log"
    env = dict(os.environ, APPDATA=folder)
    assert not panel()
    with subprocess.Popen([app, "--background"], env=env) as first:
        try:
            wait_until(
                lambda: log.exists() and "Airdows listening" in log.read_text("utf-8"),
                "Background receiver did not start",
            )
            persisted = json.loads((config / "config.json").read_text(encoding="utf-8"))
            assert persisted["identity_seed_hex"].startswith("dpapi-v1:")
            assert "pin_code" not in persisted and "credentials" not in persisted
            lines = log.read_text("utf-8").splitlines()
            port = next(
                int(line.rsplit("Airdows listening on port ", 1)[1])
                for line in lines
                if "Airdows listening on port " in line
            )
            with socket.create_connection(("127.0.0.1", port), timeout=5) as conn:
                check_connection(conn, 1)
                subprocess.run([app], check=True, env=env, timeout=35)
                hwnd = wait_until(lambda: panel() if user.IsWindowVisible(panel()) else None, "No panel")
                style = user.GetWindowLongW(hwnd, -16)
                assert style & 0x20000 and not style & 0x10000, "Expected minimize only"
                assert user.PostMessageW(hwnd, 0x112, 0xF030, 0)
                time.sleep(0.3)
                assert not user.IsZoomed(hwnd)
                check_connection(conn, 2)
                assert user.PostMessageW(hwnd, 0x0010, 0, 0)  # WM_CLOSE hides to tray
                wait_until(lambda: not user.IsWindowVisible(hwnd), "Panel stayed open")
                subprocess.run([app, "--background"], check=True, env=env, timeout=35)
                assert not user.IsWindowVisible(hwnd)
                subprocess.run([app], check=True, env=env, timeout=35)
                wait_until(lambda: user.IsWindowVisible(hwnd), "Original window did not return")
                assert panel() == hwnd and first.poll() is None
                assert not user.GetWindowLongW(hwnd, -16) & 0x10000
                check_connection(conn, 3)
                assert log.read_text("utf-8").count("Airdows listening on") == 1
                print(
                    "Verified background startup, hide, silent relaunch, same window and live connection"
                )
        finally:
            if first.poll() is None:
                # Only the disposable test app and its PyInstaller child.
                subprocess.run(["taskkill.exe", "/T", "/F", "/PID", str(first.pid)], check=True)
                first.wait(timeout=15)


with TemporaryDirectory() as tmp:
    exercise(sys.argv[1], tmp)
