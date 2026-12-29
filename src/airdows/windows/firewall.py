"""Opt-in Windows Firewall access for local, trusted networks."""

from __future__ import annotations

import base64
import subprocess
import sys

from .powershell import powershell, run_script


def build_firewall_ps_command(port: int = 7000, python_exe: str | None = None) -> str:
    """Scope both static and dynamically allocated ports to this executable."""
    if not isinstance(port, int) or not 1 <= port <= 65535:
        raise ValueError("Invalid control port")
    exe = python_exe or (sys.executable if getattr(sys, "frozen", False) else sys._base_executable)
    exe = exe.replace("'", "''")
    # The network stack allocates separate high ports for event, timing and audio.
    return f"""$ErrorActionPreference = 'Stop'
$program = '{exe}'
foreach ($protocol in 'TCP','UDP') {{
    $name = "Airdows-$protocol"
    $ports = if ($protocol -eq 'TCP') {{ '{port}','49152-65535' }} else {{ '319','320','5353','49152-65535' }}
    if (Get-NetFirewallRule -Name $name -ErrorAction SilentlyContinue) {{
        Remove-NetFirewallRule -Name $name
    }}
    New-NetFirewallRule -Name $name -DisplayName "Airdows $protocol" -Group 'Airdows' -Direction Inbound -Profile Private -RemoteAddress LocalSubnet -Action Allow -Program $program -Protocol $protocol -LocalPort $ports | Out-Null
}}"""


def is_public_network(address: str) -> bool | None:
    """Check the active adapter without changing its profile."""
    import ipaddress

    if sys.platform != "win32" or address == "127.0.0.1":
        return None
    try:
        result = run_script(
            f"$idx = (Get-NetIPAddress -IPAddress '{ipaddress.IPv4Address(address)}').InterfaceIndex\n"
            "(Get-NetConnectionProfile -InterfaceIndex $idx).NetworkCategory.ToString()",
            12,
        )
        category = result.stdout.strip()
        if category in ("Public", "Private", "DomainAuthenticated"):
            return category == "Public"
    except (OSError, ValueError, subprocess.TimeoutExpired):
        pass
    return None


def check_firewall_rules() -> bool:
    if sys.platform != "win32":
        return False
    try:
        exe = sys.executable if getattr(sys, "frozen", False) else sys._base_executable
        # A rule left by a portable copy can have the right name and still
        # point at the wrong executable. Report uncertainty rather than success.
        result = run_script(
            "$program = '"
            + exe.replace("'", "''")
            + "'\n"
            + r"""
$ErrorActionPreference = 'Stop'
foreach ($protocol in 'TCP','UDP') {
    $rule = Get-NetFirewallRule -Name "Airdows-$protocol" -PolicyStore ActiveStore
    if ($rule.Enabled -ne 'True' -or $rule.Profile -ne 'Private' -or
        $rule.Direction -ne 'Inbound' -or $rule.Action -ne 'Allow') { exit 1 }
    if (($rule | Get-NetFirewallApplicationFilter).Program -ne $program) { exit 1 }
    if (($rule | Get-NetFirewallPortFilter).Protocol -ne $protocol) { exit 1 }
    $scope = @(( $rule | Get-NetFirewallAddressFilter ).RemoteAddress)
    if ($scope.Count -ne 1 -or $scope[0] -ne 'LocalSubnet') { exit 1 }
}
'matched'
""",
            12,
        )
        return result.returncode == 0 and result.stdout.strip() == "matched"
    except (OSError, subprocess.TimeoutExpired):
        return False


def request_firewall_setup(port: int = 7000, python_exe: str | None = None) -> bool:
    """Prompt for elevation only after a user clicks Allow. Wait for the result."""
    if sys.platform != "win32":
        return False
    script = build_firewall_ps_command(port, python_exe)
    encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    try:
        result = run_script(
            "$ErrorActionPreference = 'Stop'\n"
            f"$p = Start-Process -FilePath '{powershell()}' -WindowStyle Hidden -Verb RunAs "
            f"-ArgumentList '-NoProfile -NonInteractive -EncodedCommand {encoded}' -Wait -PassThru\n"
            "exit $p.ExitCode",
            120,
        )
        return result.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False
