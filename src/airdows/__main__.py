"""CLI and Windows tray entry points for Airdows."""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import logging
import sys
from logging.handlers import RotatingFileHandler


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="airdows",
        description="Minimal, seamless AirPlay audio receiver for Windows",
    )
    parser.add_argument("--name", help="AirPlay speaker name shown on iPhone")
    parser.add_argument("--port", type=int, help="Control port (default: 7000)")
    parser.add_argument("--device", help="Output audio device name substring")
    parser.add_argument("--latency-ms", type=int, help="Sync offset in milliseconds")
    parser.add_argument("--no-tray", action="store_true", help="Run in headless console mode")
    parser.add_argument("--background", action="store_true", help="Start hidden in the Windows tray")
    parser.add_argument(
        "--list-devices", action="store_true", help="List available WASAPI output devices"
    )
    parser.add_argument(
        "--print-firewall", action="store_true", help="Print PowerShell firewall commands"
    )
    parser.add_argument("-v", "--verbose", action="store_true", help="Enable debug logging")
    return parser


def main(argv: list[str] | None = None, *, force_cli: bool = False) -> None:
    parser = _build_parser()
    args = parser.parse_args(argv)

    tray = not (
        args.no_tray or force_cli or args.list_devices or args.print_firewall or sys.platform != "win32"
    )
    if not tray:
        _run(parser, args)
        return

    # Check before importing the audio backend, writing settings or binding sockets.
    from .windows.instance import TrayInstance

    with TrayInstance() as instance:
        if not instance.primary:
            if not args.background:
                instance.request_show()
            return
        _run(parser, args, instance)


def _run(parser, args, instance=None) -> None:
    from .config import AirdowsConfig, default_config_dir

    handlers = []
    if sys.stderr is not None:
        handlers.append(logging.StreamHandler())
    if instance is not None:
        folder = default_config_dir()
        folder.mkdir(parents=True, exist_ok=True)
        handlers.append(
            RotatingFileHandler(folder / "airdows.log", maxBytes=512000, backupCount=1, encoding="utf-8")
        )
    logging.basicConfig(
        handlers=handlers,
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )

    if args.list_devices:
        from .audio import list_wasapi_output_devices

        for dev in list_wasapi_output_devices():
            tag = " (default)" if dev.is_default else ""
            print(f"[{dev.index}] {dev.name} - {dev.hostapi} @ {dev.default_samplerate}Hz{tag}")
        return

    try:
        config = AirdowsConfig.load()
    except (ValueError, OSError):
        _settings_error(parser, instance, default_config_dir())
        return
    if args.name:
        config.speaker_name = args.name
    if args.port is not None:
        if not 1 <= args.port <= 65535:
            parser.error("--port must be between 1 and 65535")
        config.port = args.port
    if args.device:
        config.output_device = args.device
    if args.latency_ms is not None:
        if not 0 <= args.latency_ms <= 1500:
            parser.error("--latency-ms must be between 0 and 1500")
        config.latency_offset_ms = args.latency_ms

    if args.print_firewall:
        from .windows.firewall import build_firewall_ps_command

        print(build_firewall_ps_command(port=config.port))
        return

    try:
        config.save()
    except (OSError, ValueError):
        _settings_error(parser, instance, default_config_dir())
        return
    if instance is None:
        from .app import AirdowsEngine

        engine = AirdowsEngine(config)
        with contextlib.suppress(KeyboardInterrupt):
            asyncio.run(engine.serve_forever())
        return

    from .windows.tray import AirdowsTrayApp

    AirdowsTrayApp(config, instance=instance).run(background=args.background)


def _settings_error(parser, instance, folder):
    message = (
        "Airdows could not open or save your protected settings. Receiving is off. "
        "Sign in with the original Windows account and check file permissions.\n\n"
        f"Settings file: {folder / 'config.json'}"
    )
    if instance is None:
        parser.error(message)
    else:
        import ctypes

        ctypes.windll.user32.MessageBoxW(None, message, "Airdows", 16)


def cli_main() -> None:
    main(force_cli=True)


if __name__ == "__main__":
    main()
