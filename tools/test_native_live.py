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
        self.proc.desired = (1, {}, False, 0)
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

    def headphones(self):
        self.outputs.append(dict(self.outputs[0], id="phones", name="HEADPHONES", adapter="Game-Audeze Maxwell"))
        self.e.monitor.output = "{0.0.0.00000000}.phones"
        self.e.monitor.outputs = [dict(id=self.e.monitor.output, default=True)]
        self.e.monitor.outputs_at = time.monotonic()
        self.proc.last = time.monotonic()

    def test_preview_never_sends_to_cable_and_follows_edits(self):
        self.headphones()
        self.api("/api/detach", {})
        with patch.object(self.e.monitor, "_start") as raw:
            m = self.api("/api/monitor", {"on": True, "source": "preview"})["monitor"]
            self.assertTrue(m["on"])
            self.assertEqual(m["source"], "preview")
            self.assertFalse(self.e.live.active)
            self.assertEqual(self.launch.call_args.args[:3], ("usb", "phones", "in1"))
            self.assertEqual(self.launch.call_args.kwargs["listen_volume"], 1.)
            self.e.monitor.sync("usb")
            self.proc.status.update(cableFrames=480, latencyMs=39.375, transferMs=27., assemblyMs=1.)
            self.assertTrue(self.e.ping()["monitor"]["running"])
            self.api("/api/monitor", {"volume": 0.55})
            self.assertEqual(self.proc.listen_volume, 0.55)
            self.edit(gain=3.)
            self.assertAlmostEqual(self.proc.update.call_args.args[0]["gain"], 10**(3/20))
            self.api("/api/mixer", {"micMute":True})
            self.assertTrue(self.proc.update.call_args.args[1])
            self.api("/api/monitor", {"on":False})
            self.proc.stop.assert_called_once()
            raw.assert_not_called()
            self.assertFalse(self.e.monitor.on)

    def test_preview_refuses_missing_virtual_or_default_output_and_stale_source(self):
        self.headphones()
        self.api("/api/detach", {})
        for source in ["mic", None, "cable", "other"]:
            with self.assertRaises(ValueError):
                self.api("/api/monitor", {"on":True, "source":source})
        for output in ["default", "{0.0.0.00000000}.cable", "{0.0.0.00000000}.device-0", "missing"]:
            self.e.monitor.output = output
            with self.assertRaisesRegex(ValueError, "headphones"):
                self.api("/api/monitor", {"on":True,"source":"preview"})
        self.launch.assert_not_called()
        self.assertFalse(self.e.monitor.on)

    def test_private_listening_stops_on_device_change_without_fallback(self):
        self.headphones()
        self.api("/api/detach", {})
        self.api("/api/monitor", {"on":True, "source":"preview"})
        with self.assertRaises(ValueError):
            self.change(start=True)
        with self.assertRaises(ValueError):
            self.api("/api/monitor", {"output":"default"})
        self.outputs.pop()
        self.e.refresh_devices()
        self.e.sync_listening()
        self.e.monitor.sync("usb")
        self.proc.stop.assert_called_once()
        self.assertFalse(self.e.monitor.on)
        self.assertIn("headphones", self.e.monitor.activity()["error"])
        self.assertEqual(self.launch.call_count, 1)

    def test_preview_worker_failure_keeps_raw_input_closed(self):
        self.headphones()
        self.api("/api/detach", {})
        self.api("/api/monitor", {"on":True, "source":"preview"})
        self.proc.failure.return_value = "Disconnected headphones"
        with patch.object(self.e.monitor, "_start") as raw:
            self.e.sync_listening()
            self.e.monitor.sync("usb")
            self.assertFalse(self.e.monitor.on)
            self.assertEqual(self.e.ping()["monitor"]["error"],"Disconnected headphones")
            raw.assert_not_called()

    def test_live_monitor_reads_cable_return_and_stops_with_sender(self):
        self.headphones()
        self.devices.append(dict(self.devices[0], id="return", name="CABLE Output", adapter="VB-Audio Virtual Cable"))
        self.start()
        self.proc.status.update(cableFrames=480, events=[])
        self.proc.pulse = live.Pulse()
        self.proc.pulse.update({}, self.proc.status, time.monotonic())
        with patch.object(server, "MONITOR_EXE", server.Path(__file__)), patch.object(self.e.monitor, "_start") as start:
            result = self.api("/api/monitor", {"on":True, "source":"cable"})
            self.assertTrue(result["monitor"]["on"])
            self.assertTrue(self.e.live.check_route(self.e))
            self.e.monitor.sync("usb")
            self.assertTrue(all(c.args[0][0]=="{0.0.1.00000000}.return" for c in start.call_args_list))
            self.assertTrue(start.called)
            self.change(start=False)
            self.assertFalse(self.e.monitor.on)
            self.assertFalse(self.e.live.active)

    def test_device_loss_before_notification_and_unplug_during_backoff(self):
        self.start()
        mic = self.devices.pop()
        self.proc.failure.return_value = "Audio client invalidated"
        # The client fails before Windows sends a device list event.
        self.e.live.tick(self.e)
        self.assertEqual(self.e.live.failures, 0)
        self.assertIsNone(self.e.live.worker)
        self.assertIn(self.e.ping()["live"]["reconnectSec"], range(1, 16))
        self.devices.append(mic)
        self.e.refresh_devices()
        self.e.live.tick(self.e)
        self.assertEqual(self.launch.call_count, 2)
        self.e.live.tick(self.e)
        self.outputs[-1]["id"] = "new-cable"
        self.e.live.retry_at = 0
        self.e.live.tick(self.e)
        self.assertFalse(self.e.live.active)
        self.assertEqual(self.launch.call_count, 2)

    def test_game_check_in_tray_spans_reconnect_and_stops_with_engine(self):
        def command(action):
            return self.api("/api/live/game", {"action": action})
        with self.assertRaises(ValueError):
            command("begin")
        self.start()
        self.proc.last = time.monotonic()
        self.assertTrue(command("begin")["active"])
        with self.assertRaises(ValueError):
            command("begin")
        with self.assertRaises(ValueError):
            command("setDevice")
        self.proc.observe({"blocks": 50, "underruns": 7}, {
            "blocks": 70, "underruns": 8, "recentCpuPct": 35.1, "transferMs": 22., "assemblyMs": 1.,
            "latencyMs": 32., "cableFrames": 9600, "signalPackets": 7, "reason": "PRIVATE"})
        mic = self.devices.pop()
        self.e.refresh_devices()
        self.devices.append(mic)
        self.e.refresh_devices()
        self.e.live.tick(self.e)
        self.proc.observe({}, {"blocks": 25, "recentCpuPct": 8., "dropouts": 1, "cableFrames": 12000})
        result = self.change(start=False)["game"]
        self.assertFalse(result["active"])
        self.assertEqual((result["blocks"], result["underruns"], result["interruptions"]), (45, 1, 1))
        self.assertEqual((result["peakCpuPct"], result["maxPathMs"], result["cableFrames"]), (35.1, 55., 21600))
        self.assertEqual(result["dropouts"], 1)
        self.assertNotIn("PRIVATE", json.dumps(result))
        self.assertEqual(command("finish"), result)
        self.assertNotIn("game", json.loads(server.STATE_FILE.read_bytes()))
        self.assertNotIn("blocks", self.change(start=True)["game"])

    def test_game_check_can_finish_without_changing_audio(self):
        self.start()
        self.proc.last = time.monotonic()
        self.api("/api/live/game", {"action": "begin"})
        self.proc.observe({}, {"blocks": 42})
        report = self.api("/api/live/game", {"action": "finish"})
        self.proc.observe({"blocks": 42}, {"blocks": 300})
        self.assertEqual(report["blocks"], 42)
        self.assertEqual(report, self.e.ping()["live"]["game"])
        self.proc.stop.assert_not_called()
        self.assertTrue(self.e.live.active)

    def test_long_check_stays_offline_and_can_be_cancelled(self):
        with patch.object(live.subprocess, "Popen") as launch, patch.object(live.threading, "Thread"):
            report = self.api("/api/live/check", {"test": "soak"})
            self.assertEqual(report["kind"], "soak")
            self.assertTrue(report["busy"])
            self.assertEqual(launch.call_args.args[0][1:], ["--soak", "1800"])
            with self.assertRaises(ValueError):
                self.api("/api/live/check", {"test": "soak", "seconds": 9000})
            launch.return_value.poll.return_value = None
            self.api("/api/live/check", {"test": "cancel"})
            launch.return_value.kill.assert_called_once()
            self.assertTrue(self.e.live.checks.public()["cancelled"])

    def test_extended_check_is_bounded_and_cancelable(self):
        with patch.object(live.subprocess, "Popen") as launch, patch.object(live.threading, "Thread"):
            self.assertTrue(self.api("/api/live/check", {"test": "extended"})["busy"])
            self.assertEqual(launch.call_args.args[0][1:], ["--bench", "60"])
            launch.return_value.poll.return_value = None
            self.api("/api/live/check", {"test": "cancel"})
            launch.return_value.kill.assert_called_once()
            self.assertFalse(self.e.live.checks.busy)

    def test_adaptive_is_separate_from_presets_and_keeps_standard_gate_preference(self):
        original = json.dumps([self.e.applied, self.e.current], sort_keys=True)
        self.assertNotIn("adaptive", self.e.live.settings())
        for smart in (False, True):
            self.change(smartGate=smart)
            self.assertTrue(self.change(adaptive=True)["adaptive"])
            saved = json.loads(server.STATE_FILE.read_bytes())["live"]
            restored = live.Engine(saved)
            self.assertTrue(restored.adaptive)
            self.assertFalse(restored.active)
            with self.assertRaisesRegex(ValueError, "Smart gate"):
                self.change(smartGate=not smart)
            self.assertEqual(self.change(adaptive=False)["smartGate"], smart)
            self.assertFalse(self.e.live.adaptive)
        self.assertEqual(original, json.dumps([self.e.applied, self.e.current], sort_keys=True))
        self.launch.assert_not_called()

    def test_adaptive_honors_switches_and_total_bypass(self):
        s = dict(self.e.applied, gate={"on": True}, comp={"on": False}, denoise={"on": False})
        self.e.lib.disabled.update(["rnnoise", "reagate", "kotelnikov"])
        stages = live.graph(s, self.e.lib, adaptive=True)["stages"]
        self.assertEqual(stages[0]["kind"], "repair")
        self.assertIn({"kind": "cleanup", "params": None}, stages)
        self.assertIn("gate", [stage["kind"] for stage in stages])
        self.assertNotIn("leveler", [stage["kind"] for stage in stages])
        self.assertFalse(live.graph(dict(s, enabled=False), self.e.lib, adaptive=True)["stages"])
        with self.assertRaisesRegex(ValueError, "Noise suppression"):
            live.graph(dict(s, denoise={"on": True}), self.e.lib, adaptive=True)

    def test_adaptive_protection_and_live_switch_back_to_standard(self):
        self.change(protected=True)
        self.start()
        with self.assertRaisesRegex(ValueError, "protected"):
            self.change(adaptive=True)
        self.change(protected=False)
        self.change(adaptive=True)
        self.assertEqual(self.proc.update.call_args.args[0]["stages"][0]["kind"], "repair")
        self.change(adaptive=False)
        self.assertEqual(self.proc.update.call_args.args[0], live.graph(self.e.applied, self.e.lib))

    def test_adaptive_does_not_stick_after_failed_validation_or_save(self):
        self.e.live.available = False
        with self.assertRaisesRegex(ValueError, "requires Rust Live"):
            self.change(adaptive=True)
        self.e.live.available = True
        with patch.object(self.e, "save", side_effect=OSError("disk full")), self.assertRaises(OSError):
            self.change(adaptive=True)
        self.assertFalse(self.e.live.adaptive)

    def test_distance_is_optional_persistent_and_confined_to_adaptive_compression(self):
        with self.assertRaises(ValueError):
            self.change(distance=True)
        self.change(adaptive=True)
        self.assertTrue(self.change(distance=True)["distance"])
        self.assertTrue(live.Engine(json.loads(server.STATE_FILE.read_bytes())["live"]).distance)
        def stages(adaptive, comp):
            voice = dict(self.e.applied, comp={"on": comp})
            with patch.object(self.e.lib, "usable", return_value=True):
                return [s["kind"] for s in live.graph(voice, self.e.lib, adaptive=adaptive, distance=True)["stages"]]
        self.assertNotIn("distance", stages(False, True))
        self.assertNotIn("distance", stages(True, False))
        active = stages(True, True)
        self.assertLess(active.index("distance"), active.index("leveler"))
        self.change(protected=True)
        self.start()
        with self.assertRaisesRegex(ValueError, "protected"):
            self.change(distance=False)

    def test_resume_refreshes_route_before_trusting_fresh_worker(self):
        self.start()
        self.e.live.last_tick -= 20
        self.outputs[-1]["id"] = "swapped"
        self.e.live.tick(self.e)
        self.assertFalse(self.e.live.active)
        self.launch.assert_called_once()

    def test_clock_gap_recovers_with_mute_on_the_same_endpoints(self):
        self.start()
        self.api("/api/mixer", {"micMute": True})
        self.e.live.last_tick -= 30
        self.proc.failure.return_value = "Audio clock stalled. Reopening the selected devices."
        self.e.live.tick(self.e)
        self.assertEqual(self.e.live.past["events"][0]["counts"], {"clockLost": 1})
        self.assertIsNone(self.e.live.worker)
        self.e.live.retry_at = 0
        self.e.live.tick(self.e)
        self.assertEqual(self.launch.call_args.args[:3], ("usb", "cable", "in1"))
        self.assertTrue(self.launch.call_args.args[-1])

    def test_focus_is_optional_and_cannot_enable_processing_on_its_own(self):
        with self.assertRaisesRegex(ValueError, "Adaptive"):
            self.change(focus=True)
        self.change(adaptive=True)
        with self.assertRaisesRegex(ValueError, "noise suppression"):
            self.change(focus=True)
        self.assertNotIn("focus", self.e.live.settings())
        for s in (self.e.current, self.e.applied):
            s["denoise"].update(on=True, model="rnnoise")
        with patch.object(self.e.lib, "usable", return_value=True):
            self.assertTrue(self.change(focus=True)["focus"])
            self.assertTrue(live.Engine(json.loads(server.STATE_FILE.read_bytes())["live"]).focus)
            self.assertFalse(self.e.live.active)
            normal = live.graph(self.e.current, self.e.lib)
            self.assertEqual(normal, live.graph(self.e.current, self.e.lib, focus=True))
            cfg = live.graph(self.e.current, self.e.lib, adaptive=True, focus=True)
            self.assertTrue(any(x.get("focus") and x["params"] for x in cfg["stages"]))
            self.assertFalse(live.graph(dict(self.e.current, enabled=False), self.e.lib,
                                        adaptive=True, focus=True)["stages"])
            off = live.graph(dict(self.e.current, denoise={"on": False}), self.e.lib, adaptive=True, focus=True)
            self.assertFalse(any(x.get("focus") for x in off["stages"]))
            self.change(protected=True)
            self.start()
            with self.assertRaisesRegex(ValueError, "protected"):
                self.change(focus=False)
        self.e.lib.disabled.add("rnnoise")
        with self.assertRaisesRegex(ValueError, "Noise suppression"):
            live.graph(self.e.current, self.e.lib, adaptive=True, focus=True)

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
        self.e.features["soundboard"] = True
        self.enterContext(patch.object(server, "app", self.e))
        board = Mock(lock=threading.RLock(), route_input="usb")
        self.enterContext(patch.object(server, "board", board))
        with self.assertRaisesRegex(ValueError, "Disconnect chat"):
            self.api("/api/detach", {})
        self.assertFalse(self.e.detached)
        board.route_input = None
        self.api("/api/detach", {})
        with self.assertRaisesRegex(ValueError, "Reconnect"):
            server.soundboard_action("route", {"on": True, "mic": True})
        board.route_input = "usb"  # defensive check even for a legacy sender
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

    def test_status_waits_for_matching_mute_even_if_switch_looks_correct(self):
        self.start()
        self.proc.desired = (1, {}, False, 2)
        self.assertTrue(self.e.ping()["live"]["mutePending"])
        self.proc.status["muteRevision"] = 2
        self.assertFalse(self.e.ping()["live"]["pending"])

    def test_recovery_waits_for_cable_delivery_and_retries_transient_open_failure(self):
        self.start()
        live_session = self.e.live
        mic = self.devices.pop()
        self.e.refresh_devices()
        since = live_session.missing_since
        self.devices.append(mic)
        live_session.tick(self.e)  # cached scan may not have observed the return yet
        self.e.refresh_devices()
        live_session.tick(self.e)
        self.assertEqual(self.launch.call_count, 2)
        self.assertEqual(live_session.missing_since, since)
        self.proc.serial, self.proc.status = 0, {}
        self.proc.fault = "The selected microphone is unavailable."
        self.proc.failure.return_value = self.proc.fault
        live_session.tick(self.e)
        self.assertTrue(live_session.active)
        self.assertIsNone(live_session.worker)
        self.assertEqual(live_session.failures, 1)
        self.api("/api/mixer", {"micMute": True})
        live_session.retry_at = 0
        live_session.tick(self.e)
        self.assertEqual(self.launch.call_count, 3)
        self.assertEqual(self.launch.call_args.args[:3], ("usb", "cable", "in1"))
        self.assertTrue(self.launch.call_args.args[-1])
        self.proc.fault = self.proc.failure.return_value = None
        self.proc.serial, self.proc.status = 1, {"serial": 1, "muted": True, "cableFrames": 0}
        live_session.tick(self.e)
        self.assertEqual(live_session.missing_since, since)
        self.proc.status["cableFrames"] = 4800
        live_session.tick(self.e)
        self.assertIsNone(live_session.missing_since)

    def test_flapping_device_cannot_reset_recovery_deadline(self):
        self.start()
        live_session = self.e.live
        for i in range(2):
            cable = self.outputs.pop()
            self.e.refresh_devices()
            self.outputs.append(cable)
            self.e.refresh_devices()
            if i == 0:
                live_session.missing_since -= 10
                deadline = live_session.missing_since
            live_session.tick(self.e)
            self.assertEqual(live_session.missing_since, deadline)
        live_session.missing_since -= 6
        live_session.tick(self.e)
        self.assertFalse(live_session.active)
        self.assertEqual(self.launch.call_count, 3)

    def test_rejected_draft_never_becomes_the_recovery_graph(self):
        self.start()
        self.proc.desired = (2, {}, False, 0)
        self.proc.status.update(rejected=2, reason="The selected effect failed.")
        self.assertIn("Keeping the previous sound", self.e.live.rejection())
        self.proc.failure.return_value = "Audio clock stalled."
        self.e.live.tick(self.e)
        self.assertFalse(self.e.live.active)
        self.assertIn("rejected edit", self.e.live.error)
        self.e.live.tick(self.e)
        self.launch.assert_called_once()

    def test_pending_mute_and_pending_graph_cannot_start_an_unreliable_check(self):
        self.start()
        self.proc.last = time.monotonic()
        for desired in [(1, {}, True, 1), (2, {}, False, 0)]:
            self.proc.desired = desired
            with self.assertRaisesRegex(ValueError, "Wait for Rust Live"):
                self.api("/api/live/game", {"action": "begin"})
        self.assertFalse(self.e.live.game.public()["active"])

    def test_reopen_never_retries_a_bad_profile_or_initial_device_error(self):
        self.start()
        self.proc.serial, self.proc.status = 0, {}
        self.proc.fault = "CABLE Input is unavailable."
        self.proc.failure.return_value = self.proc.fault
        self.e.live.tick(self.e)
        self.assertFalse(self.e.live.active)
        self.launch.assert_called_once()
        self.change(start=True)
        mic = self.devices.pop()
        self.e.refresh_devices()
        self.devices.append(mic)
        self.e.refresh_devices()
        self.e.live.tick(self.e)
        self.proc.fault = "Could not load the selected plugin."
        self.proc.failure.return_value = self.proc.fault
        self.e.live.tick(self.e)
        self.assertFalse(self.e.live.active)
        self.assertEqual(self.launch.call_count, 3)

    def test_unconfirmed_mute_stops_without_reopening_the_mic(self):
        self.start()
        self.api("/api/mixer", {"micMute": True})
        self.proc.failure.return_value = live.MUTE_FAILURE
        self.e.live.tick(self.e)
        self.assertFalse(self.e.live.active)
        self.assertEqual(self.e.live.error, live.MUTE_FAILURE)
        self.e.live.tick(self.e)
        self.launch.assert_called_once()

    def test_stop_timeout_keeps_ownership_and_can_only_finish_shutdown(self):
        self.start()
        self.proc.stop.side_effect = [live.subprocess.TimeoutExpired("test", 1), None]
        report = self.change(start=False)
        self.assertFalse(report["running"])
        self.assertIn("No automatic restart", report["error"])
        self.assertIs(self.e.live.worker, self.proc)
        self.e.live.tick(self.e)
        self.e.live.tick(self.e)
        self.assertEqual(self.proc.stop.call_count, 2)
        self.assertFalse(self.e.live.active)
        self.assertIsNone(self.e.live.worker)
        self.launch.assert_called_once()

    def test_device_loss_while_worker_shutdown_is_blocked_does_not_start_a_second_sender(self):
        self.start()
        self.proc.stop.side_effect = [OSError("process is exiting"), None]
        mic = self.devices.pop()
        self.e.refresh_devices()
        self.devices.append(mic)
        self.e.refresh_devices()
        self.e.live.tick(self.e)
        self.assertFalse(self.e.live.active)
        self.launch.assert_called_once()

    def test_only_exact_cable_name_and_numeric_driver_prefix_are_accepted(self):
        target = self.outputs[-1]
        ambiguous = dict(target, adapter="Other VB-Audio Virtual Cable")
        self.assertIsNone(live.cable_target([ambiguous]))
        self.assertTrue(live.cable(ambiguous))
        for prefix in ("", "2- ", "12-"):
            cable = dict(target, adapter=prefix + "VB-Audio Virtual Cable")
            self.assertIs(live.cable_target([cable]), cable)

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

    def test_metrics_survive_worker_restart_and_stop_without_recording(self):
        self.start()
        self.proc.status.update(blocks=640, elapsedSec=6.4, dropouts=4, repeats=2, maxMs=3.0)
        self.proc.failure.return_value = "stalled"
        self.e.live.tick(self.e)
        self.e.live.retry_at = 0
        self.e.live.tick(self.e)
        self.proc.status = dict(serial=1, blocks=150, elapsedSec=1.5, dropouts=1, maxMs=2.0)
        t = self.e.ping()["live"]["status"]
        self.assertEqual((t["blocks"], t["dropouts"], t["repeats"], t["maxMs"]), (790, 5, 2, 3.0))
        self.assertEqual(t["events"][0]["counts"], {"workerLost": 1})
        self.assertEqual(t, self.change(start=False)["lastSession"])
        self.assertNotIn("lastSession", json.loads(server.STATE_FILE.read_bytes()))
        self.change(start=True)
        self.assertEqual(self.e.ping()["live"]["status"]["blocks"], 150)

    def test_checks_reject_received_settings_devices_and_live_sessions(self):
        with patch.object(live.subprocess, "Popen") as launch:
            for request in ({}, {"test": "bad"}, {"test": "load", "path": "x"}):
                with self.assertRaises(ValueError):
                    self.api("/api/live/check", request)
            self.start()
            with self.assertRaises(ValueError):
                self.api("/api/live/check", {"test": "load"})
            launch.assert_not_called()

    def test_timing_check_uses_only_configured_endpoints(self):
        with patch.object(live.subprocess, "Popen") as launch, patch.object(live.threading, "Thread"):
            for extra in [{"source": "other"}, {"target": "other"}]:
                with self.assertRaises(ValueError):
                    self.api("/api/live/check", {"test": "devices", **extra})
            self.outputs[-1]["rate"] = 44100
            with self.assertRaises(ValueError):
                self.api("/api/live/check", {"test": "devices"})
            launch.assert_not_called()
            self.outputs[-1]["rate"] = 48000
            self.assertTrue(self.api("/api/live/check", {"test": "devices"})["busy"])
            self.assertEqual(launch.call_args.args[0][1:], ["--check-io", "8", "usb", "cable"])
            self.api("/api/live/check", {"test": "cancel"})

    def test_checks_cancel_does_not_publish_late_or_duplicate_results(self):
        with patch.object(live.subprocess, "Popen") as launch, patch.object(live.threading, "Thread") as thread:
            mock = launch.return_value
            mock.poll.return_value = None
            mock.returncode = 0
            mock.communicate.return_value = (b'{"baseline": {}}', b"")
            response = self.api("/api/live/check", {"test": "load"})
            self.assertTrue(response["busy"])
            self.assertEqual(launch.call_args.args[0][-2:], ["--bench", "8"])
            with self.assertRaises(ValueError):
                self.api("/api/live/check", {"test":"load"})
            with self.assertRaises(ValueError):
                self.change(start=True)
            self.api("/api/live/check", {"test":"cancel"})
            mock.kill.assert_called_once()
            thread.call_args.kwargs["target"]()
            self.assertTrue(self.e.ping()["live"]["check"]["cancelled"])
            self.assertNotIn("result", self.e.ping()["live"]["check"])

    def test_live_check_timeout_stops_only_the_test_worker(self):
        with patch.object(live.subprocess, "Popen") as launch, patch.object(live.threading, "Thread") as thread:
            mock=launch.return_value
            mock.communicate.side_effect=[live.subprocess.TimeoutExpired("test",45), (b"", b"")]
            self.api("/api/live/check", {"test": "load"})
            thread.call_args.kwargs["target"]()
            mock.kill.assert_called_once()
            response = self.e.ping()["live"]["check"]
            self.assertFalse(response["busy"])
            self.assertIn("timed out",response["error"])
            self.launch.assert_not_called()

    def test_disabled_effect_is_not_inserted_by_gate_switch(self):
        self.e.lib.disabled.add("reagate")
        settings = dict(self.e.current, gate={"on": True})
        with self.assertRaises(ValueError):
            live.graph(settings, self.e.lib)
        self.assertEqual(live.graph(settings, self.e.lib, True)["stages"][-1]["kind"], "gate")


class HistoryTests(unittest.TestCase):
    def test_different_warnings_merge_expire_and_survive_recovery_without_old_signal(self):
        p = live.Pulse()
        old = {}
        for i, (mic, clipped) in enumerate(((2, 0), (2, 1), (3, 2))):
            new = dict(micGlitches=mic, clippedFrames=clipped, cableFrames=(i+1)*480,
                       signalPackets=i+1, recentCpuPct=14)
            new["events"] = live.recent_events(old, new)
            p.update(old, new, i)
            old = new
        self.assertEqual(p.public(old, 2., 0, False)["link"], "signal")
        restored = live.Pulse(p)
        restored.interruption("clockLost", 2.2)
        new = {"cableFrames": 0, "events": []}
        restored.update({}, new, 2.3)
        state = restored.public(new, 2.3, 0, False)
        self.assertEqual(state["link"], "waiting")
        self.assertEqual(state["alert"], {"micGlitches": 3, "clippedFrames": 2, "clockLost": 1})
        self.assertEqual(state["trend"][-1], (0, None, 14, 2))
        self.assertEqual(restored.public(new, 9., 0, False)["alert"],
                         {"micGlitches": 1, "clippedFrames": 1, "clockLost": 1})
        self.assertEqual(restored.public(new, 11., 0, False)["alert"], {})

    def test_mean_processing_and_cpu_are_weighted_by_actual_session_totals(self):
        earlier = dict(blocks=100, elapsedSec=1., meanMs=.1, audioCpuPct=10, peakCpuPct=45)
        now = dict(blocks=300, elapsedSec=3., meanMs=.5, audioCpuPct=30, peakCpuPct=35)
        combined = live.accumulate(earlier, now)
        self.assertAlmostEqual(combined["meanMs"], .4)
        self.assertEqual(combined["audioCpuPct"], 25)
        self.assertEqual(combined["peakCpuPct"], 45)
        self.assertEqual((earlier["blocks"], now["blocks"]), (100, 300))

    def test_fresh_heartbeats_do_not_mask_stalled_delivery_or_mistake_quiet_for_a_gap(self):
        worker = live.Worker.__new__(live.Worker)
        worker.proc, worker.done = Mock(), threading.Event()
        worker.proc.poll.return_value = None
        worker.simulate, worker.mute_due, worker.serial = False, None, 1
        worker.listen_volume = None
        worker.desired = (1, {}, False, 0)
        worker.pulse = live.Pulse()
        worker.status = {}
        for i in range(20):
            worker.last = i * .25
            report = dict(cableFrames=480*(i+1), events=[], muted=False)
            worker.pulse.update(worker.status, report, worker.last)
            worker.status = report
            self.assertIsNone(worker.failure(worker.last))
        worker.last += 2.1
        worker.pulse.update(report, report, worker.last)
        self.assertIn("Audio clock stalled", worker.failure(worker.last))
        worker.desired, worker.status = (1, {}, True, 1), dict(report, muted=True, muteRevision=1)
        self.assertIsNone(worker.failure(worker.last))
        # A replacement worker started muted has no prior toggle or revision.
        worker.desired, worker.status = (1, {}, True, 0), dict(report, muted=False, muteRevision=0)
        self.assertEqual(worker.failure(worker.last), live.MUTE_FAILURE)
        self.assertEqual(worker.failure(worker.last + 4.), live.MUTE_FAILURE)

    def test_health_bins_preserve_peaks_expire_and_hide_stale_data(self):
        p = live.Pulse()
        old = {}
        for i in range(160):
            new = dict(blocks=i*25, lowPadding=int(i>=157), underruns=int(i>=158),
                       latencyMs=32, transferMs=20, assemblyMs=5, recentCpuPct=23 if i%2==0 else 10,
                       device="PRIVATE")
            new["events"] = live.recent_events(old, new)
            p.update(old, new, i*.25)
            old = new
        series = p.public(old, 39.75, .1, False)["trend"]
        self.assertEqual(len(series), 60)
        self.assertEqual(series[-2:], [(1, 57, 23, 1), (0, 57, 23, 2)])
        self.assertNotIn("PRIVATE", json.dumps(series))
        self.assertFalse(p.public(old, 40.9, 1.15, False)["trend"])
        self.assertFalse(p.public(old, 71, 0, False)["trend"])


    def test_pulse_distinguishes_silence_stale_reports_and_confirmed_signal(self):
        p = live.Pulse()
        report = {}
        def send(now, **data):
            nonlocal report
            new = {**report, **data}
            new["events"] = live.recent_events(report, new)
            p.update(report, new, now)
            report = new
            return p.public(report, now, 0, False)["link"]
        self.assertEqual(send(0, muteRevision=0, cableFrames=0), "waiting")
        self.assertEqual(send(.25, cableFrames=500), "quiet")
        self.assertEqual(send(.5, cableFrames=1000, signalPackets=2, crackles=1), "signal")
        self.assertEqual(p.public(report, .6, .1, True)["link"], "switching")
        self.assertEqual(p.public(report, 2, 1.5, False)["link"], "stale")
        self.assertEqual(send(.75, muteRevision=1, muted=True), "muted")
        self.assertEqual(send(1, muteRevision=2, muted=False, cableFrames=2000), "quiet")
        self.assertEqual(send(1.25, signalPackets=3, cableFrames=2500), "signal")
        self.assertEqual(send(2.25, cableFrames=3500), "quiet")
        self.assertEqual(send(2.5, rebuffering=True), "buffering")
        self.assertEqual(p.public(report, 3, .5, False)["alert"], {"crackles": 1})
        self.assertEqual(p.public(report, 10, .5, False)["alert"], {})
        self.assertIsNone(live.path_delay({}))
        self.assertEqual(live.path_delay(dict(transferMs=30, queueMs=12, latencyMs=32, assemblyMs=5)), 67)
        with self.assertRaises(ValueError):
            send(11, cableFrames=-3)

    def test_counter_deltas_are_bounded_and_never_include_private_fields(self):
        report = {}
        for i in range(1, 100):
            new = {"blocks": i * 25, "repeats": 2 * i, "late": 100, "micGlitches": i,
                   "device": "PRIVATE", "peak": 0.01, "reason": "PRIVATE"}
            new["events"] = live.recent_events(report, new)
            report = new
        history = report["events"]
        self.assertEqual(len(history), live.HISTORY_LIMIT)
        self.assertEqual(history[0]["counts"], {"repeats": 2, "micGlitches": 1})
        self.assertNotIn("PRIVATE", json.dumps(history))
        self.assertEqual(history, live.recent_events(report, report))
        self.assertFalse(live.recent_events({}, {"late": 5}))
        with self.assertRaises(ValueError):
            live.recent_events({}, {"micGlitches": -1})


@unittest.skipUnless(live.EXE.is_file(), "Rust Live is optional")
class NativeProcessTests(unittest.TestCase):
    def test_render_exact_length_no_device_and_bad_floats(self):
        src = struct.pack("<f", 0.125) * 19421 + struct.pack("<f", 0.25)
        self.assertEqual(live.preview(src, {"enabled": False}, [])[0], src)
        with self.assertRaises(ValueError):
            live.preview(src + struct.pack("<f", float("nan")), {"enabled": False}, [])

    def test_ended_report_keeps_a_rejected_request_for_the_recovery_guard(self):
        worker = live.Worker("fake", "fake", "in1", {"gain": 1., "stages": []}, False, simulate=True)
        self.addCleanup(worker.stop)
        end = time.monotonic() + 5
        while worker.serial != 1:
            self.assertIsNone(worker.failure(time.monotonic()))
            self.assertLess(time.monotonic(), end)
            time.sleep(.03)
        worker.update({"gain": 300., "stages": []}, False)
        while worker.status.get("rejected") != 2:
            self.assertIsNone(worker.failure(time.monotonic()))
            self.assertLess(time.monotonic(), end)
            time.sleep(.03)
        worker.stop()
        self.assertTrue(worker.status["ended"])
        self.assertEqual(worker.status["rejected"], 2)

    def test_toggle_bursts_acknowledge_the_latest_mute(self):
        worker = live.Worker("fake", "fake", "in1", {"gain": 1., "stages": []}, False, simulate=True)
        self.addCleanup(worker.stop)
        for count in (40, 41, 42):
            while worker.desired[3] < count:
                worker.update(worker.desired[1], not worker.desired[2])
            end = time.monotonic() + 3
            while live.mute_pending(worker.desired, worker.status):
                self.assertLess(time.monotonic(), end, worker.status)
                time.sleep(.01)
            self.assertEqual(worker.status["muteRevision"], count)
            self.assertIsNone(worker.failure(time.monotonic() + 1.6))

    def test_synthetic_listen_volume_and_stop_are_independent_of_cable(self):
        worker = live.Worker("fake", "fake", "in1", {"gain": 1., "stages": []}, False,
                             simulate=True, listen_volume=.25)
        self.addCleanup(worker.stop)
        self.assertEqual(worker.proc.args[1], "--simulate-listen")
        until = time.monotonic() + 5
        for volume, muted in [(0.,True),(.75,False)]:
            worker.listen_volume = volume
            worker.update(worker.desired[1], muted)
            while not worker.serial or live.mute_pending(worker.desired,worker.status):
                self.assertIsNone(worker.failure(time.monotonic()))
                self.assertLess(time.monotonic(), until, worker.status)
                time.sleep(.02)
        self.assertEqual(worker.serial, 1)
        worker.stop()
        self.assertEqual(worker.proc.returncode, 0)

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
        self.assertEqual(worker.status["assemblyMs"], 0)
        self.assertGreater(worker.status["blocks"], 0)
        self.assertGreaterEqual(worker.status["maxMs"], worker.status["meanMs"])
        worker.update({"gain": 300., "stages": []}, True)
        wait_for(lambda: worker.status.get("rejected") == 32 and worker.status.get("muted"))
        self.assertEqual(worker.serial, 31)
        worker.update({"gain": 1., "stages": []}, False)
        wait_for(lambda: worker.serial == 33)
        self.assertNotIn("rejected", worker.status)
        worker.stop()
        self.assertEqual(worker.proc.returncode, 0)
        self.assertTrue(worker.status["ended"])
        self.assertEqual(worker.status["muteRevision"], 4)


if __name__ == "__main__":
    unittest.main()
