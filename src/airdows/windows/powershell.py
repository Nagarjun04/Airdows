"""Shared, hidden Windows PowerShell runner."""

import os
import subprocess
from pathlib import Path


def powershell() -> str:
    return str(Path(os.environ["SYSTEMROOT"]) / "System32/WindowsPowerShell/v1.0/powershell.exe")


def run_script(script: str, timeout: int) -> subprocess.CompletedProcess:
    return subprocess.run(
        [powershell(), "-NoProfile", "-NonInteractive", "-Command", script],
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        creationflags=subprocess.CREATE_NO_WINDOW,
        check=False,
    )
