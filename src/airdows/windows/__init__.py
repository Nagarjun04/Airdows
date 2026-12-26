"""Windows desktop integration (system tray, autostart, firewall)."""

from .autostart import is_autostart_enabled, set_autostart_enabled
from .firewall import build_firewall_ps_command, check_firewall_rules, request_firewall_setup

__all__ = [
    "build_firewall_ps_command",
    "check_firewall_rules",
    "is_autostart_enabled",
    "request_firewall_setup",
    "set_autostart_enabled",
]
