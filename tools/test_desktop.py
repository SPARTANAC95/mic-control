"""Window launch routing. No real desktop windows, microphone or settings."""
from contextlib import ExitStack
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import server


class DesktopLaunch(unittest.TestCase):
    def setUp(self):
        stack = self.enterContext(ExitStack())
        self.launch = stack.enter_context(patch.object(server.subprocess, "Popen"))
        self.message = stack.enter_context(patch.object(server, "signal_desktop", return_value=False))
        self.browser = stack.enter_context(patch.object(server.webbrowser, "open"))
        stack.enter_context(patch.object(server.os.path, "exists", return_value=False))
        stack.enter_context(patch.object(server, "DESKTOP_EXE", Mock(is_file=Mock(return_value=True))))
        stack.enter_context(patch.object(server, "DATA_DIR", server.APP_DIR))
        stack.enter_context(patch.object(server, "PORT", 47820))
        stack.enter_context(patch.object(sys, "argv", ["server.py"]))

    def test_native_attaches_to_existing_service(self):
        server.open_window()
        self.launch.assert_called_once_with([str(server.DESKTOP_EXE), "--attached"], cwd=server.APP_DIR)
        self.browser.assert_not_called()

    def test_reopen_signals_existing_desktop(self):
        self.message.return_value = True
        server.open_window()
        self.message.assert_called_once_with("Show")
        self.launch.assert_not_called()
        self.browser.assert_not_called()

    def test_fallback_browser_and_player(self):
        with patch.object(sys, "argv", ["server.py", "--browser"]):
            server.open_window()
        self.browser.assert_called_once_with(server.URL)
        server.open_window("player")
        self.browser.assert_called_with(server.URL + "player")
        self.launch.assert_not_called()
        self.message.assert_not_called()

    def test_test_servers_do_not_launch_or_signal_the_real_application(self):
        with patch.object(server, "PORT", 47827):
            server.open_window()
        with patch.object(server, "DATA_DIR", Path("test-home")):
            server.open_window()
        self.launch.assert_not_called()
        self.message.assert_not_called()

    def test_desktop_launch_failure_keeps_browser_available(self):
        self.launch.side_effect = OSError("failed")
        with patch.object(server, "log"):
            server.open_window()
        self.browser.assert_called_once_with(server.URL)


if __name__ == "__main__":
    unittest.main()
