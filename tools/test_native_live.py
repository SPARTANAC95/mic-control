"""Offline integration. Hardware routes use a fake process. Native tests never open devices."""
import json
from pathlib import Path
import struct
import sys
import time
import threading
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_engine_performance import isolated, server
import live_engine as live


class EngineTests(unittest.TestCase):
    def setUp(self):
        self.e, self.devices, self.outputs = self.enterContext(isolated())
        self.e.live.available = True
        self.api = self.e.handle
        self.launch = self.enterContext(patch.object(live, "Worker"))
        self.proc = self.launch.return_value
        self.proc.serial = 1
        self.proc.status = {"serial": 1, "muted": False}
        self.proc.done.is_set.return_value = False
        self.proc.desired = (1, {}, False)
        self.proc.started = time.monotonic()
        self.proc.failure.return_value = None
        self.proc.fault = None
        for settings in [self.e.applied, self.e.current]:
            settings["limiter"]["on"] = False
        self.outputs.append(dict(self.outputs[0], id="cable", name="CABLE Input", adapter="VB-Audio Virtual Cable"))

    def change(self, **params):
        return self.api("/api/live", params)["live"]

    def start(self):
        self.api("/api/detach", {})
        self.assertTrue(self.change(start=True)["active"])
        self.assertEqual(self.launch.call_args.args[:3], ("usb", "cable", "in1"))

    def edit(self, **values):
        return self.api("/api/preview", {"settings": dict(self.e.current, **values)})

    def test_invalid_controls_and_drafts_cannot_start(self):
        for body in ({}, {"start": 1}, {"foo": True}, {"protected": True, "start": True}, {"start": True}):
            with self.assertRaises(ValueError):
                self.change(**body)
        self.api("/api/detach", {})
        self.edit(gain=4)
        with self.assertRaises(ValueError):
            self.change(start=True)
        self.launch.assert_not_called()

    def test_never_fall_back_to_speakers_or_unknown_input(self):
        self.api("/api/detach", {})
        self.outputs[-1]["rate"] = 44100
        with self.assertRaisesRegex(ValueError, "48 kHz"):
            self.change(start=True)
        self.outputs[-1]["rate"] = 48000
        self.outputs.append(dict(self.outputs[-1], id="ambiguous"))
        with self.assertRaises(ValueError):
            self.change(start=True)
        self.outputs.pop()
        self.devices[0]["adapter"] = "VB-Audio Virtual Cable"
        with self.assertRaises(ValueError):
            self.change(start=True)
        self.launch.assert_not_called()

    def test_partial_apo_connection_stops_processing(self):
        self.start()
        (self.e.config_dir / "config.txt").write_text('Include: "MicControl/mic.txt"\n')
        self.e.live.tick(self.e)
        self.proc.stop.assert_called_once()
        self.assertFalse(self.e.live.active)
        with self.assertRaises(ValueError):
            self.change(start=True)

    def test_protected_draft_survives_mute_timer_and_apply_failure(self):
        self.change(protected=True)
        before = self.e.mic_file.read_bytes()
        self.edit(gain=7)
        self.e._flush()
        self.assertEqual(self.e.mic_file.read_bytes(), before)
        for mute in (True, False):
            self.api("/api/mixer", {"micMute": mute})
            self.assertEqual(self.e.applied["mute"], mute)
            self.assertEqual(self.e.applied["gain"], 0)
        with patch.object(self.e, "save", side_effect=OSError("full")), self.assertRaises(OSError):
            self.api("/api/apply", {})
        self.assertEqual(self.e.mic_file.read_bytes(), before)
        self.assertEqual(self.e.current["gain"], 7)
        self.api("/api/apply", {})
        self.assertIn("Preamp: 7.0 dB", self.e.mic_file.read_text())

    def test_session_does_not_persist_and_no_apo_rewrites(self):
        self.change(smartGate=True)
        self.change(protected=True)
        self.start()
        original = self.e.mic_file.read_bytes()
        self.edit(gain=8)
        self.api("/api/mixer", {"micMute": "toggle"})
        cfg, mute = self.proc.update.call_args.args
        self.assertTrue(mute)
        self.assertEqual(cfg["gain"], 1)
        self.api("/api/apply", {})
        self.assertGreater(self.proc.update.call_args.args[0]["gain"], 2)
        self.assertEqual(self.e.mic_file.read_bytes(), original)
        saved = json.loads(server.STATE_FILE.read_bytes())["live"]
        self.assertEqual(saved, {"protected": True, "smartGate": True})
        self.assertFalse(live.Engine(saved).active)
        self.api("/api/quit", {})
        self.proc.stop.assert_called_once()
        self.assertFalse(self.e.live.active)

    def test_guard_live_route_and_stop_even_with_pending_draft(self):
        self.start()
        for path, body in [("mixer", {"guitarMute": True}), ("monitor", {"on": True}),
                           ("hook", {}), ("device", {"id": "unknown"}), ("restart", {}),
                           ("bypass", {"on": True}), ("restore", {"data": {}})]:
            with self.assertRaises(ValueError):
                self.api("/api/" + path, body)
        with self.assertRaises(ValueError):
            self.edit(route="in2")
        self.edit(gain=4)
        self.assertFalse(self.change(start=False)["active"])
        self.assertEqual(self.e.current["gain"], 4)
        self.e.live.tick(self.e)
        self.launch.assert_called_once()

    def test_soundboard_does_not_double_send_or_bypass_mute(self):
        board = Mock(lock=threading.RLock(), route_input="usb")
        self.enterContext(patch.object(server, "board", board))
        self.api("/api/detach", {})
        with self.assertRaisesRegex(ValueError, "Soundboard"):
            self.change(start=True)
        board.route_input = None
        self.change(start=True)
        with self.assertRaisesRegex(ValueError, "Rust Live"):
            server.soundboard_action("route", {"on": True, "mic": True})
        server.soundboard_action("route", {"on": True, "mic": False})
        board.handle.assert_called_once()

    def test_usb_gap_recovers_same_device_and_keeps_mute(self):
        self.start()
        mic = self.devices.pop()
        self.e.refresh_devices()
        self.assertTrue(self.e.live.active)
        self.assertIsNone(self.e.live.worker)
        self.proc.stop.assert_called_once()
        self.api("/api/mixer", {"micMute": True})
        self.devices.append(mic)
        self.e.refresh_devices()
        self.e.live.tick(self.e)
        self.assertEqual(self.e.live.recoveries, 1)
        self.assertEqual(self.launch.call_args.args[:3], ("usb", "cable", "in1"))
        self.assertTrue(self.launch.call_args.args[-1])

    def test_expired_gap_and_reassigned_id_never_resume(self):
        self.start()
        mic = self.devices.pop()
        self.e.refresh_devices()
        self.e.live.missing_since -= 16
        self.devices.append(mic)
        self.e.refresh_devices()
        self.e.live.tick(self.e)
        self.assertFalse(self.e.live.active)
        self.launch.assert_called_once()
        self.change(start=True)
        self.devices[0]["id"] = "replacement"
        self.e.refresh_devices()
        self.assertFalse(self.e.live.active)

    def test_worker_failure_has_a_retry_limit(self):
        self.start()
        self.proc.failure.return_value = "stalled"
        for _ in range(3):
            self.e.live.tick(self.e)
            self.e.live.retry_at = 0
            self.e.live.tick(self.e)
        self.assertEqual(self.launch.call_count, 3)
        self.assertFalse(self.e.live.active)
        self.assertIn("stalled", self.e.live.error)

    def test_disabled_effect_is_not_inserted_by_gate_switch(self):
        self.e.lib.disabled.add("reagate")
        settings = dict(self.e.current, gate={"on": True})
        with self.assertRaises(ValueError):
            live.graph(settings, self.e.lib)
        self.assertEqual(live.graph(settings, self.e.lib, True)["stages"][-1]["kind"], "gate")


@unittest.skipUnless(live.EXE.is_file(), "Rust Live is optional")
class NativeProcessTests(unittest.TestCase):
    def test_render_exact_length_no_device_and_bad_floats(self):
        src = struct.pack("<f", 0.125) * 19421 + struct.pack("<f", 0.25)
        self.assertEqual(live.preview(src, {"enabled": False}, [])[0], src)
        with self.assertRaises(ValueError):
            live.preview(src + struct.pack("<f", float("nan")), {"enabled": False}, [])

    def test_synthetic_worker_reports_latest_mute_and_update(self):
        worker = live.Worker("fake", "fake", "in1", {"gain": 1., "stages": []}, False, simulate=True)
        self.addCleanup(worker.stop)

        def wait_for(predicate):
            until = time.monotonic() + 5
            while not predicate():
                self.assertIsNone(worker.failure(time.monotonic()))
                self.assertLess(time.monotonic(), until, worker.status)
                time.sleep(.03)
        wait_for(lambda: worker.serial == 1)
        for i in range(30):
            worker.update({"gain": 1.1 + i / 100, "stages": []}, True)
        wait_for(lambda: worker.serial == 31 and worker.status.get("muted"))
        worker.update(worker.desired[1], False)
        wait_for(lambda: not worker.status.get("muted"))
        self.assertEqual(worker.status["dspInvalid"], 0)
        self.assertEqual(worker.status["latencyMs"], live.LATENCY)
        worker.update({"gain": 300., "stages": []}, True)
        wait_for(lambda: worker.status.get("rejected") == 32 and worker.status.get("muted"))
        self.assertEqual(worker.serial, 31)
        worker.update({"gain": 1., "stages": []}, False)
        wait_for(lambda: worker.serial == 33)
        self.assertNotIn("rejected", worker.status)
        worker.stop()
        self.assertEqual(worker.proc.returncode, 0)


if __name__ == "__main__":
    unittest.main()
