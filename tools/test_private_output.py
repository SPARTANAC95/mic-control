"""Only synthetic playback endpoints. Nothing is captured or sent to a real device."""
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_engine_performance import isolated, server


class LocalPlayback(unittest.TestCase):
    def setUp(self):
        self.app, _, self.endpoints = self.enterContext(isolated())
        self.monitor = self.app.monitor
        self.outputs = self.monitor.outputs
        self.headset = self.outputs[0]
        self.cable = dict(id="chat", name="CABLE Input (VB-Audio Virtual Cable)")
        self.outputs.append(self.cable)
        self.enterContext(patch.object(server, "MONITOR_EXE", Path(__file__)))
        self.enterContext(patch.object(self.monitor, "list_outputs", side_effect=lambda: self.monitor.outputs))
        self.start = self.enterContext(patch.object(self.monitor, "_start"))
        self.process = self.enterContext(patch.object(server.subprocess, "Popen", side_effect=AssertionError))
        self.start_command = {"on": True, "source": "mic"}

    def test_chat_cables_are_blocked_but_regular_speakers_and_headsets_are_usable(self):
        for name in ("CABLE Input", "CABLE-A Input", "CABLE In 16ch", "My speakers (VB-CABLE)",
                     "VB-Audio Virtual Cable", "Line 1 (Virtual Audio Cable)", "Headphones (Loopback)",
                     "Voicemeeter AUX Input", "Stereo Mix", "AudioRelay"):
            with self.subTest(name=name):
                self.cable["name"] = name
                self.monitor.output = self.cable["id"]
                self.assertIsNone(self.monitor.target("usb"))
                self.assertTrue(self.monitor.public()["outputs"][-1]["relay"])
        for name in ("Headphones (Game-Audeze Maxwell)", "Speakers", "SteelSeries Sonar - Gaming",
                     "Headset (Virtual Surround)", "Speakers (USB cable)"):
            with self.subTest(name=name):
                self.headset["name"] = name
                self.monitor.output = self.headset["id"]
                self.assertEqual(self.monitor.target("usb")[1], self.headset["id"])

    def test_a_renamed_relay_is_still_identified_by_its_driver(self):
        self.endpoints.append(dict(self.endpoints[0], id="{abc}", name="Local",
                                   adapter="2- VB-Audio Virtual Cable"))
        self.app.refresh_devices()
        self.cable.update(id="{0.0.0.00000000}.{ABC}", name="Local")
        self.monitor.output = self.cable["id"]
        self.assertIsNone(self.monitor.target("usb"))
        self.assertTrue(self.monitor.public()["outputs"][-1]["relay"])
        with self.assertRaisesRegex(ValueError, "headphones"):
            self.app.handle("/api/monitor", self.start_command)
        self.start.assert_not_called()

    def test_refusal_preserves_the_saved_route_and_other_ongoing_work(self):
        with patch.object(self.app, "save") as save, patch.object(self.app, "release_measurement") as end:
            for request in ({"output": "chat"}, dict(self.start_command, output="chat")):
                with self.assertRaisesRegex(ValueError, "headphones"):
                    self.app.handle("/api/monitor", request)
            self.assertFalse(self.monitor.on)
            self.assertEqual(self.monitor.output, "default")
            self.headset["default"] = False
            self.cable["default"] = True
            with self.assertRaisesRegex(ValueError, "loopback"):
                self.app.handle("/api/monitor", self.start_command)
            self.start.assert_not_called()
            end.assert_not_called()
            save.assert_not_called()

    def test_default_is_pinned_and_never_passed_to_the_helper_unresolved(self):
        self.assertEqual(self.monitor.target("usb")[1:], (self.headset["id"], False))
        self.headset["default"] = False
        self.monitor.on = True
        self.monitor.sync("usb")
        self.assertIn("paused", self.monitor.error)
        self.start.assert_not_called()
        self.cable["default"] = True
        self.monitor.on = False
        self.app.handle("/api/monitor", dict(self.start_command, output=self.headset["id"]))
        self.assertEqual(self.start.call_args.args[0][1], self.headset["id"])

    def test_an_old_start_cannot_activate_another_local_output(self):
        start = dict(self.start_command, expectedSink=self.headset["id"])
        self.headset["default"] = False
        self.outputs[1]["default"] = True
        with self.assertRaisesRegex(ValueError, "output changed"):
            self.app.handle("/api/monitor", start)
        self.start.assert_not_called()
        self.assertFalse(self.monitor.on)

    def test_switching_windows_default_to_chat_stops_and_does_not_resume(self):
        m = self.monitor
        m.on = True
        m.running_for = m.target("usb")
        m.proc = proc = Mock()
        proc.poll.side_effect = [None, 0]
        self.headset["default"], self.cable["default"] = False, True
        m.sync("usb")
        self.assertFalse(m.on)
        self.assertIsNone(m.proc)
        self.assertIn("headphones", m.activity()["error"])
        proc.stdin.write.assert_called_once_with("q\n")
        self.headset["default"], self.cable["default"] = True, False
        m.sync("usb")
        self.start.assert_not_called()


if __name__ == "__main__":
    unittest.main()
