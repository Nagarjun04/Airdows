"""Relaunch, sign-in preference and window handoff checks."""

import subprocess
import sys
import uuid
from unittest.mock import Mock, patch

import pytest

from airdows.__main__ import main
from airdows.config import AirdowsConfig
from airdows.windows.instance import TrayInstance
from airdows.windows.tray import AirdowsTrayApp

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows named events")


def test_relaunch_from_separate_process_queues_show_before_ui_and_releases_on_exit():
    name = "Local\\Airdows.test." + uuid.uuid4().hex
    code = """
import sys
from airdows.windows.instance import TrayInstance
with TrayInstance(sys.argv[1]) as instance:
    assert not instance.primary
    instance.request_show()
"""
    with TrayInstance(name) as primary:
        assert primary.primary
        assert not primary.take_show_request()
        subprocess.run([sys.executable, "-c", code, name], check=True, timeout=15)
        assert primary.take_show_request()
        assert not primary.take_show_request()
    with TrayInstance(name) as fresh:
        assert fresh.primary
        assert not fresh.take_show_request()


def test_duplicate_skips_settings_audio_and_background_show():
    name = "Local\\Airdows.test." + uuid.uuid4().hex
    with (
        TrayInstance(name) as primary,
        patch("airdows.windows.instance.TrayInstance", side_effect=lambda: TrayInstance(name)),
        patch("airdows.__main__._run") as run,
    ):
        main(["--background"])
        assert not primary.take_show_request()
        main(["--name", "Should not overwrite settings"])
        run.assert_not_called()
        assert primary.take_show_request()
        main(["--list-devices"])
        run.assert_called_once()


def test_tick_restores_existing_window_once_without_restarting_engine():
    instance = Mock()
    instance.take_show_request.side_effect = [True, False]
    app = AirdowsTrayApp(AirdowsConfig(), instance=instance)
    app._panel = Mock()
    try:
        engine = app.engine
        app._tick()
        app._tick()
        app._panel.show.assert_called_once()
        assert app.engine is engine
    finally:
        app._loop.close()


def test_sign_in_checkbox_and_menu_use_same_setting():
    app = AirdowsTrayApp(AirdowsConfig())
    app._panel = Mock()
    try:
        with (
            patch("airdows.windows.tray.set_autostart_enabled") as save,
            patch("airdows.windows.tray.is_autostart_enabled", return_value=True),
        ):
            app.set_autostart(True)
            save.assert_called_once_with(True)
            app._toggle_autostart()
            save.assert_called_with(False)
            save.return_value = False
            app.set_autostart(True)
            app._panel.error.assert_called_once()
            assert app._panel.refresh.call_count == 3
    finally:
        app._loop.close()
