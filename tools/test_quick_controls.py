"""Regression tests for simultaneous Studio, desktop and notification-area controls."""
import json
from pathlib import Path
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_engine_performance import isolated, server
import mic_watch

A, B = "a" * 32, "b" * 32
RESULT = dict(speech=-27, peak=-11, noise=-65, gain=5, deviceId="usb")


class DamagedHistory(unittest.TestCase):
    def test_corrupt_point_does_not_empty_valid_history_or_poison_the_graph(self):
        point = dict(t=1_700_000_000, speech=-32, room=-68, gain=19, device="usb", source="live", channels=2)
        event = dict(t=point["t"], device="usb", text="Sample rate changed")
        damaged = [dict(point, **bad) for bad in (
            dict(t=1e90), dict(t=True), dict(gain=3e200), dict(room=7e150), dict(room=False),
            dict(speech=-2e200), dict(channels=1e50), dict(source="unknown"), dict(device=[]))]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "voice-history.json"
            path.write_text(json.dumps(dict(points=[point, *damaged], events=[event, 0, dict(event, t=1e90), {"t": -2}])))
            history = mic_watch.History(path)
            self.assertEqual(history.points, [point])
            self.assertEqual(len(history.events), 1)
            self.assertEqual(history.public("usb", -22)["events"], [dict(t=event["t"], text=event["text"])])


class Levels(unittest.TestCase):
    def setUp(self):
        self.e, self.inputs, _ = self.enterContext(isolated())
        self.e.snapshot()
        self.h = self.e.handle

    def start(self, token=A, **overrides):
        body = dict(on=True, autoLevel=True, levelToken=token, deviceId="usb")
        return self.h("/api/bypass", dict(body, **overrides))

    def end(self, token=A):
        return self.h("/api/bypass", dict(on=False, autoLevelEnd=True, levelToken=token))

    def report(self, token=A, **overrides):
        return self.h("/api/level", dict(RESULT, levelToken=token, **overrides))

    def test_manual_bypass_is_restored_and_result_single_use(self):
        self.h("/api/bypass", dict(on=True))
        revision = self.e.revision()
        start = self.start()
        self.assertTrue(start["levelMeasuring"])
        self.assertNotEqual(start["revision"], revision)
        for state in (start, self.e.ping(), self.e.export()):
            self.assertNotIn(A, json.dumps(state))
        with self.assertRaises(ValueError):
            self.report()
        end = self.end()
        self.assertTrue(end["levelRestored"] and end["bypass"])
        self.assertFalse(end["levelMeasuring"])
        self.assertEqual(self.report()["level"]["gain"], 5)
        self.assertEqual(self.e.current["gain"], 0)
        with self.assertRaises(ValueError):
            self.report()

    def test_second_window_and_late_cleanup_do_not_cancel_another_take(self):
        self.start()
        with self.assertRaisesRegex(ValueError, "already"):
            self.start(B)
        self.assertFalse(self.end(B)["levelRestored"])
        self.assertFalse(self.h("/api/bypass", dict(on=False, autoLevelEnd=True))["levelRestored"])
        self.assertEqual(self.e.level_hold.token, A)
        self.assertTrue(self.end()["levelRestored"])
        self.start("c" * 32)
        self.assertFalse(self.end()["levelRestored"])
        self.assertTrue(self.e.bypass)
        self.assertTrue(self.end("c" * 32)["levelRestored"])
        with self.assertRaises(ValueError):
            self.report(A)
        self.assertIsNotNone(self.report("c" * 32)["level"])

    def test_cancel_before_request_or_delayed_duplicate_is_harmless(self):
        self.assertFalse(self.end()["levelRestored"])
        with self.assertRaises(ValueError):
            self.start()
        self.start(B)
        self.end(B)
        with self.assertRaises(ValueError):
            self.start(B)
        self.assertFalse(self.e.bypass)

    def test_reject_wrong_device_invalid_session_and_muted_input(self):
        for token in (None, [], "bad", "β" * 32, "a" * 97, 12):
            with self.subTest(token=token), self.assertRaises(ValueError):
                self.start(token)
        with self.assertRaises(ValueError):
            self.start(deviceId="old")
        self.h("/api/mixer", dict(micMute=True))
        with self.assertRaises(ValueError):
            self.start()
        self.assertFalse(self.e.bypass)

    def test_mute_during_capture_restores_the_chain_and_stays_muted(self):
        self.start()
        self.h("/api/mixer", dict(micMute=True))
        self.assertTrue(self.e.ping()["muted"])
        self.assertIsNone(self.e.level_hold)
        self.assertFalse(self.end()["levelRestored"])
        self.assertFalse(self.e.bypass)
        self.assertTrue(self.e.current["mute"])
        with self.assertRaises(ValueError):
            self.report()

    def test_stale_autolevel_cannot_remain_active_after_a_new_action(self):
        for path, body in (("/api/boost", dict(gain=7)), ("/api/quit", {}),
                           ("/api/restart", {}), ("/api/bypass", dict(on=False)),
                           ("/api/device", dict(id="usb"))):
            with self.subTest(path=path), isolated() as (e, _, _):
                e.snapshot()
                e.handle("/api/bypass", dict(on=True, autoLevel=True, levelToken=A, deviceId="usb"))
                e.handle(path, body)
                self.assertIsNone(e.level_hold)
                self.assertFalse(e.bypass)
                reply = e.handle("/api/bypass", dict(on=False, autoLevelEnd=True, levelToken=A))
                self.assertFalse(reply["levelRestored"])

    def test_level_end_after_device_change_cannot_attach_result(self):
        self.start()
        self.inputs[0]["channels"] = 1
        self.assertFalse(self.end()["levelRestored"])
        self.assertFalse(self.e.bypass)
        with self.assertRaises(ValueError):
            self.report()

    def test_disappearing_device_or_changed_mix_at_review(self):
        self.start()
        self.assertTrue(self.end()["levelRestored"])
        with self.assertRaises(ValueError):
            self.report(deviceId="other")
        self.h("/api/boost", dict(gain=12))
        with self.assertRaises(ValueError):
            self.report()
        self.start(B)
        self.end(B)
        self.inputs.clear()
        with self.assertRaises(ValueError):
            self.report(B)
        self.assertIsNone(self.e.level)

    def test_abandoned_measurement_and_stale_reviews_expire(self):
        with patch.object(server.time, "monotonic", return_value=100) as clock:
            self.start()
            clock.return_value += 22
            self.assertFalse(self.end()["levelRestored"])
            self.assertFalse(self.e.bypass)
            self.start(B)
            self.end(B)
            clock.return_value += 601
            with self.assertRaises(ValueError):
                self.report(B)
            self.e.check_hold()
        self.assertIsNone(self.e.level_result)

    def test_end_releases_bypass_when_device_enumeration_fails(self):
        self.start()
        with patch.object(self.e, "refresh_devices", side_effect=OSError("fixture")), self.assertRaises(OSError):
            self.end()
        self.assertFalse(self.e.bypass)
        self.assertIsNone(self.e.level_hold)
        with self.assertRaises(ValueError):
            self.report()

    def test_failure_to_save_measurement_can_be_retried(self):
        self.start()
        self.end()
        with patch.object(self.e, "save", side_effect=OSError("disk")), self.assertRaises(OSError):
            self.report()
        self.assertIsNone(self.e.level)
        self.assertEqual(self.report()["level"]["speech"], -27)


class QuickControls(unittest.TestCase):
    def setUp(self):
        self.e, self.inputs, _ = self.enterContext(isolated())
        self.e.snapshot()
        self.h = self.e.handle

    def test_tray_can_confirm_mute_without_copying_live_analytics_or_opening_files(self):
        live = self.e.live
        pulse = server.live_engine.Pulse()
        worker = SimpleNamespace(serial=1, desired=(1, {}, True, 0), last=time.monotonic(), pulse=pulse,
                                 status={"muted": True, "muteRevision": 0}, done=threading.Event())
        with patch.object(live, "request", ("test",)), patch.object(live, "worker", worker), \
                patch.object(self.e, "code_watch", SimpleNamespace(desktop_ready=True, page="fake")), \
                patch.object(server, "desktop_available", side_effect=AssertionError), \
                patch.object(live.game, "public", side_effect=AssertionError):
            report = self.e.ping(client="tray")
            self.assertTrue(report["miniAvailable"])
            self.assertEqual(report["live"]["pulse"], {"link": "muted"})
            self.assertEqual(report["live"]["status"], {"muted": True})
            worker.last -= 10
            self.assertEqual(self.e.ping(client="tray")["live"]["pulse"]["link"], "stale")
            worker.last = time.monotonic()
            worker.desired = (1, {}, False, 1)
            report = self.e.ping(client="tray")["live"]
            self.assertTrue(report["mutePending"])
            self.assertEqual(report["pulse"]["link"], "switching")
        self.assertNotIn("game", self.e.ping(client="tray")["live"])
        self.assertIn("game", self.e.ping()["live"])

    def test_gain_hundredths_reach_both_the_tray_and_the_active_preamp(self):
        for gain, text in [(6.25, '6.25'), (-2.04, '-2.04'), (19, '19.0'), (0, '0.0')]:
            with self.subTest(gain=gain):
                result = self.h("/api/boost", dict(gain=gain, deviceId="usb"))
                self.assertEqual(result["applied"]["gain"], gain)
                self.assertEqual(self.e.ping(client="tray")["inputGain"], gain)
                self.assertIn(f"Preamp: {text} dB", self.e.mic_file.read_text())

    def test_delay_report_reads_mix_without_writes_or_device_access(self):
        before = self.e.revision(), self.e.mic_file.read_bytes()
        with patch.object(self.e, "refresh_devices", side_effect=AssertionError), \
                patch.object(self.e, "save", side_effect=AssertionError):
            direct = self.e.processing_delay()
        self.assertEqual(direct["mode"], "direct")
        self.assertEqual(direct["rate"], 48000)
        self.assertNotIn("guitar", direct)
        self.assertEqual(before, (self.e.revision(), self.e.mic_file.read_bytes()))
        self.h("/api/bypass", dict(on=True))
        self.assertEqual(self.e.processing_delay(), {"mode": "bypass"})
        self.e.detached = True
        self.assertEqual(self.e.processing_delay(), {"mode": "offline"})

    def test_protected_preview_and_details_report_the_audible_delay(self):
        self.e.live.protected = True
        with patch.object(server.chain, "chain_latency_ms", side_effect=lambda s, *_: s["gain"]), \
                patch.object(server.chain, "guitar_latency_ms", side_effect=lambda s, *_: s["gain"] * 2):
            gain = self.e.applied["gain"]
            draft = dict(self.e.current, gain=6 if gain != 6 else 7)
            for result in (self.h("/api/preview", dict(settings=draft)), self.e.snapshot()):
                self.assertEqual(result["latency"], gain)
                self.assertEqual(result["guitarLatency"], gain * 2)
            self.assertNotEqual(self.e.current["gain"], gain)
            tray = self.e.ping(client="tray")
            self.assertTrue(tray["preview"] and tray["protectedDraft"])
            self.assertEqual(tray["inputGain"], gain)
            self.e.applied["enabled"] = False
            self.assertTrue(self.e.ping(client="tray")["effectsOff"])
            self.e.applied["enabled"] = True
            self.e.live.protected = False
            tray = self.e.ping(client="tray")
            self.assertFalse(tray["protectedDraft"])
            self.assertEqual(tray["inputGain"], draft["gain"])
            self.e.live.protected = True
        self.e.applied["route"] = "guitar"
        self.e.applied["guitar"]["mute"] = False
        self.e.device()["channels"] = None
        self.assertNotIn("guitar", self.e.processing_delay())

    def test_temporary_take_cannot_be_discarded_by_stale_quit(self):
        with patch.object(server, "desktop_event", return_value=True) as saved:
            for client in ("fromTray", "fromDesktop"):
                for path in ("/api/quit", "/api/disconnect-and-quit"):
                    with self.subTest(client=client, path=path), self.assertRaisesRegex(ValueError, "recording"):
                        self.h(path, {client:True, "expectedRevision":self.e.revision()})
                    saved.assert_called_with("Take", read_only=True)
            self.assertFalse(self.e.quit_requested)
            self.assertTrue(self.h("/api/quit", dict(fromTray=True, discardTake=True))["ok"])

    def test_guarded_gain_undo_cannot_target_a_different_mic_or_mix(self):
        body = dict(gain=19, expectedRevision=self.e.revision(), deviceId="usb")
        result = self.h("/api/boost", body)
        self.assertEqual(result["applied"]["gain"], 19)
        self.assertEqual(self.e.ping(client="tray")["inputGain"], 19)
        with self.assertRaisesRegex(ValueError, "Settings changed"):
            self.h("/api/boost", dict(body, gain=7))
        with self.assertRaisesRegex(ValueError, "microphone changed"):
            self.h("/api/boost", dict(gain=2, deviceId="other"))
        self.assertEqual(self.e.current["gain"], 19)
        self.h("/api/boost", dict(gain=0, expectedRevision=result["revision"], deviceId="usb"))
        self.assertEqual(self.e.applied["gain"], 0)

    def test_delayed_menu_cannot_unmute_but_explicit_mute_wins(self):
        previous = self.e.revision()
        self.h("/api/boost", dict(gain=8))
        self.h("/api/mixer", dict(micMute=True, expectedRevision=previous))
        with self.assertRaises(ValueError):
            self.h("/api/mixer", dict(micMute=False, expectedRevision=previous))
        self.assertTrue(self.e.current["mute"])
        self.assertTrue(self.e.applied["mute"])
        with self.assertRaisesRegex(ValueError, "changed"):
            self.h("/api/mixer", dict(micMute="toggle", expectedRevision=previous))
        with self.assertRaisesRegex(ValueError, "route changed"):
            self.h("/api/mixer", dict(micMute=False, deviceId="usb", expectedCable=True))
        self.h("/api/mixer", dict(micMute=False, expectedRevision=self.e.revision()))
        self.assertFalse(self.e.ping()["muted"])

    def test_offline_and_recovering_shortcuts_cannot_queue_an_unmute(self):
        self.h("/api/mixer", dict(micMute=True))
        for status, connected in [("recovering", True), ("disconnected", True), ("healthy", False)]:
            with patch.dict(self.e._direct, status=status), patch.object(self.e, "mic_connected", return_value=connected):
                command = dict(micMute=False, expectedCable=False, deviceId="usb")
                for body in [command, dict(micMute=False, expectedRevision=self.e.revision())]:
                    with self.assertRaisesRegex(ValueError, "reconnect"):
                        self.h("/api/mixer", body)
                self.assertTrue(self.e.applied["mute"] and self.e.current["mute"])
                self.h("/api/mixer", dict(micMute=True, expectedRevision="stale"))
        self.assertTrue(self.e.applied["mute"])

    def test_new_input_or_unconfirmed_cable_must_not_take_a_delayed_unmute(self):
        self.h("/api/mixer", dict(micMute=True))
        with self.assertRaisesRegex(ValueError, "microphone changed"):
            self.h("/api/mixer", dict(micMute=False, deviceId="another"))
        with patch.object(self.e.live, "request", ("test",)), patch.object(self.e.live, "public") as report:
            good = dict(running=True, mutePending=False, reconnectSec=None, pulse={"link":"muted"}, status={"muted":True})
            for change in (dict(running=False), dict(mutePending=True), dict(reconnectSec=5), dict(pulse={"link":"stale"}),
                           dict(status={"muted":False})):
                report.return_value = dict(good, **change)
                with self.subTest(change=change), self.assertRaisesRegex(ValueError, "confirm mute"):
                    self.h("/api/mixer", dict(micMute=False, expectedRevision=self.e.revision()))
                self.assertTrue(self.e.applied["mute"])
                self.assertTrue(self.e.current["mute"])

    def test_connection_commands_never_target_a_different_input(self):
        for path in ("/api/hook", "/api/detach"):
            for body in (dict(deviceId="other"), dict(expectedRevision="stale")):
                with self.subTest(path=path, body=body), self.assertRaisesRegex(ValueError, "changed"):
                    self.h(path, body)

    def test_reviewing_backup_is_read_only_and_replacements_require_consent(self):
        self.h("/api/mixer", dict(micMute=True))
        self.h("/api/presets/save", dict(name="Mine", settings={"gain": 3}))
        self.h("/api/presets/save", dict(name="Old", kind="guitar", settings={"guitar": {"bass": 1}}))
        data = {"applied": {"mute": False, "gain": 9}, "presets": {"Mine": {"gain": 7}, "New": {"gain": 2}},
                "guitarPresets": {"Old": {"bass": 4}}, "app": "Mic Control"}
        original = self.e.current, self.e.applied, self.e.mic_file.read_bytes(), self.e.revision()
        plan = self.h("/api/restore/inspect", {"data": data})
        self.assertEqual(original, (self.e.current, self.e.applied, self.e.mic_file.read_bytes(), self.e.revision()))
        self.assertEqual(plan["replacements"], ["Mic · Mine", "Guitar · Old"])
        self.assertEqual(plan["additions"], ["Mic · New"])
        self.assertEqual(plan["mix"]["gain"], 9)
        with self.assertRaisesRegex(ValueError, "Review"):
            self.h("/api/restore", dict(data=data, replacePresets=True))
        self.assertEqual(self.h("/api/restore", dict(data=data, expectedRevision=plan["revision"],
                                                    previewSound=False))["restored"], 1)
        self.assertEqual(self.e.current, original[0])
        self.assertEqual(self.e.presets["Mine"]["gain"], 3)
        self.assertEqual(self.e.presets["New"]["gain"], 2)
        self.assertEqual(self.e.guitar_presets["Old"]["bass"], 1)
        with self.assertRaisesRegex(ValueError, "changed"):
            self.h("/api/restore", dict(data=data, expectedRevision=plan["revision"], replacePresets=True))
        fresh = self.h("/api/restore/inspect", {"data": data})
        self.assertEqual(fresh["identical"], 1)
        r = self.h("/api/restore", dict(data=data, expectedRevision=fresh["revision"], replacePresets=True))
        self.assertEqual(r["restored"], 2)
        self.assertEqual(self.e.current["gain"], 9)
        self.assertTrue(self.e.current["mute"])
        self.assertEqual(self.e.applied, original[1])
        self.assertEqual(self.e.guitar_presets["Old"]["bass"], 4)
        self.assertEqual(self.e.presets["Mine"]["gain"], 7)

    def test_ambiguous_or_stale_backup_fails_without_side_effects(self):
        before = self.e.revision(), self.e.mic_file.read_bytes()
        data = {"app": "Mic Control", "presets": {" Test": {"gain": 3}, "Test": {"gain": 5}}}
        for path in ("/api/restore/inspect", "/api/restore"):
            for req in (dict(data=data), dict(data={"applied": {"gain": 6}}, expectedDeviceId="other"),
                        dict(data={"applied": {"gain": 6}}, expectedSettings=dict(self.e.current, gain=-7))):
                with self.subTest(path=path, req=req), self.assertRaises(ValueError):
                    self.h(path, req)
        self.assertEqual(before, (self.e.revision(), self.e.mic_file.read_bytes()))

    def test_concurrent_preset_edit_is_not_destroyed_by_a_stale_list(self):
        for kind in ("mic", "guitar"):
            name = "My preset"
            store = "presets" if kind == "mic" else "guitarPresets"
            req = dict(name=name, kind=kind, settings={"gain": 2, "guitar": {"bass": 2}})
            self.h("/api/presets/save", req)
            previous = getattr(self.e, "guitar_presets" if kind == "guitar" else "presets")[name]
            after = self.h("/api/presets/save", dict(req, settings={"gain": 5, "guitar": {"bass": 5}}))
            for op in ("save", "delete", "rename"):
                with self.subTest(kind=kind, op=op), self.assertRaisesRegex(ValueError, "changed in another window"):
                    self.h("/api/presets/" + op, dict(req, expectedPreset=previous, to="Replacement"))
                self.assertEqual(self.e.snapshot()[store], after[store])

    def test_guarded_studio_writes_are_atomic_and_allow_lost_reply_retries(self):
        original = self.e.current
        preview = dict(original, gain=8.25)
        request = dict(expectedSettings=original, settings=preview)
        self.h("/api/preview", request)
        self.h("/api/preview", request)
        self.h("/api/mixer", dict(micMute=True))
        self.h("/api/preview", dict(request, expectedSettings=preview, settings=dict(preview, gain=6)))
        self.assertTrue(self.e.current["mute"])
        before = self.e.revision(), self.e.mic_file.read_bytes()
        for op in ("preview", "apply", "revert"):
            with self.subTest(op=op), self.assertRaisesRegex(server.MixChanged, "changed in another window"):
                self.h("/api/" + op, request)
            self.assertEqual(before, (self.e.revision(), self.e.mic_file.read_bytes()))
        self.h("/api/revert", dict(expectedSettings=dict(preview, gain=6)))
        self.assertTrue(self.e.current["mute"])
        self.assertEqual(self.e.current["gain"], original["gain"])

    def test_identical_mix_on_another_device_cannot_take_a_stale_studio_action(self):
        before = self.e.revision(), self.e.mic_file.read_bytes()
        for op in ("preview", "apply", "revert"):
            for stale in ("previous mic", None):
                with self.subTest(op=op, stale=stale), self.assertRaisesRegex(server.MixChanged, "microphone changed"):
                    self.h("/api/" + op, dict(settings=self.e.current, expectedSettings=self.e.current,
                                              expectedDeviceId=stale))
                self.assertEqual(before, (self.e.revision(), self.e.mic_file.read_bytes()))
        self.h("/api/preview", dict(settings=dict(self.e.current, gain=8.5), expectedDeviceId="usb"))
        self.assertEqual(self.e.current["gain"], 8.5)

    def test_switch_stamp_refuses_stale_unmute_but_not_gain_edits_or_explicit_mute(self):
        stamp = self.h("/api/mixer", dict(micMute=True))["switchId"]
        preview = self.h("/api/preview", dict(settings=dict(self.e.current, gain=7)))
        self.assertEqual(preview["switchId"], stamp)
        self.h("/api/mixer", dict(micMute=False, expectedSwitchId=stamp))
        remuted = self.h("/api/mixer", dict(micMute=True, expectedSwitchId=stamp))
        self.assertNotEqual(remuted["switchId"], stamp)
        self.assertEqual(self.e.ping(client="studio")["switchId"], remuted["switchId"])
        for switch in (dict(micMute=False), dict(guitarMute=False), dict(guitarOn=True), dict(guitarOn=False)):
            with self.subTest(switch=switch), self.assertRaisesRegex(ValueError, "switches changed"):
                self.h("/api/mixer", dict(switch, expectedSwitchId=stamp))
        self.assertTrue(self.e.current["mute"])
        self.assertEqual(self.e.current["gain"], 7)

    def test_switching_away_from_a_muted_input_needs_a_fresh_explicit_decision(self):
        self.inputs.append(dict(self.inputs[0], id="second", name="Headset"))
        before = self.e.snapshot()
        stale = dict(id="second", expectedDeviceId="usb", expectedSwitchId=before["switchId"])
        muted = self.h("/api/mixer", dict(micMute=True))
        protected = self.e.mic_file.read_bytes(), server.STATE_FILE.read_bytes()
        request = dict(stale, expectedSwitchId=muted["switchId"])
        for data in (stale, dict(stale, releaseMute=True), dict(id="second"),
                     dict(id="second", releaseMute=True), request, dict(request, releaseMute=1),
                     dict(request, expectedDeviceId="other", releaseMute=True)):
            with self.subTest(data=data), self.assertRaises(ValueError):
                self.h("/api/device", data)
            self.assertEqual(self.e.device_id, "usb")
            self.assertEqual((self.e.mic_file.read_bytes(), server.STATE_FILE.read_bytes()), protected)
        changed = self.h("/api/device", dict(request, releaseMute=True))
        self.assertEqual(changed["deviceId"], "second")
        self.assertTrue(changed["current"]["mute"] and changed["applied"]["mute"])
        self.assertNotEqual(changed["switchId"], muted["switchId"])
        self.assertIn("Headset", self.e.mic_file.read_text())

    def test_microphone_switch_rechecks_replug_and_edited_mix_after_enumeration(self):
        old = self.e.snapshot()
        req = dict(id="other", expectedDeviceId="usb", expectedSettings=old["current"],
                   expectedSwitchId=old["switchId"])
        self.inputs.append(dict(self.inputs[0], id="other", name="Other"))
        self.h("/api/preview", dict(settings=dict(old["current"], gain=9)))
        with self.assertRaisesRegex(server.MixChanged, "mix changed"):
            self.h("/api/device", req)
        self.assertEqual(self.e.device_id, "usb")
        self.inputs[0]["id"] = "reinstalled"
        with self.assertRaisesRegex(server.MixChanged, "microphone changed"):
            self.h("/api/device", req)
        self.assertEqual(self.e.device_id, "reinstalled")
        self.assertNotEqual(self.e.snapshot()["switchId"], old["switchId"])

    def test_switch_while_guitar_muted_protects_the_previous_channel(self):
        self.inputs.append(dict(self.inputs[0], id="other", name="Other"))
        muted = self.h("/api/mixer", dict(guitarOn=True, guitarMute=True))
        with self.assertRaisesRegex(ValueError, "previous input"):
            self.h("/api/device", dict(id="other", expectedDeviceId="usb", expectedSwitchId=muted["switchId"]))
        self.assertEqual(self.e.device_id, "usb")
        self.assertTrue(self.e.current["guitar"]["mute"])

    def test_disabling_inactive_guitar_preserves_input_two(self):
        old = self.h("/api/mixer", dict(guitarOn=True))
        self.h("/api/mixer", dict(guitarOn=False))
        self.h("/api/preview", dict(settings=dict(self.e.current, route="in2")))
        self.h("/api/apply", {})
        with self.assertRaisesRegex(ValueError, "switches changed"):
            self.h("/api/mixer", dict(guitarOn=False, expectedSwitchId=old["switchId"]))
        after = self.h("/api/mixer", dict(guitarOn=False))
        self.assertEqual(after["applied"]["route"], "in2")
        self.assertEqual(after["current"]["route"], "in2")

    def test_two_simultaneous_studio_previews_cannot_both_replace_the_same_mix(self):
        start = threading.Barrier(2, timeout=3)
        baseline = self.e.current
        winners, rejected = [], []
        def edit(gain):
            start.wait()
            try:
                self.h("/api/preview", dict(expectedSettings=baseline, settings=dict(baseline, gain=gain)))
                winners.append(gain)
            except ValueError as error:
                rejected.append(str(error))
        workers = [threading.Thread(target=edit, args=(val,)) for val in (9.25, 11.5)]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join(6)
        self.assertEqual(winners, [self.e.current["gain"]])
        self.assertEqual(len(rejected), 1)
        self.assertIn("changed in another window", rejected[0])

    def test_other_windows_cannot_overwrite_preview_from_open_menu(self):
        menu = self.e.ping(client="tray")
        self.assertTrue(menu["presetReady"])
        self.h("/api/preview", dict(settings=dict(self.e.current, gain=4)))
        self.assertFalse(self.e.ping(client="tray")["presetReady"])
        for path in ("/api/presets/use", "/api/monitor", "/api/sound"):
            with self.subTest(action=path), self.assertRaisesRegex(ValueError, "Settings changed"):
                self.h(path, dict(menu["voicePresets"][0], on=True, expectedRevision=menu["revision"]))
        self.assertEqual(self.e.current["gain"], 4)

    def test_tray_routes_voice_check_without_triggering_a_recording(self):
        seen = threading.Event()
        with patch.object(server, "open_window", side_effect=lambda page: seen.set() if page == "voice-check" else None):
            self.assertTrue(self.h("/api/open-window", {"page": "voice-check"})["ok"])
            self.assertTrue(seen.wait(2))
        with self.assertRaises(ValueError):
            self.h("/api/open-window", {"page": "unexpected"})
        self.assertFalse(self.e.voice_hold)

    def test_voice_check_existing_and_cold_native_host(self):
        with (patch.object(server, "DATA_DIR", server.APP_DIR), patch.object(server, "PORT", 47820),
              patch.object(server.sys, "argv", ["server.py"]), patch.object(server, "signal_desktop") as signal,
              patch.object(server.subprocess, "Popen") as spawn, patch.object(server, "DESKTOP_EXE", Path(sys.executable))):
            signal.return_value = True
            server.open_window("voice-check")
            signal.assert_called_once_with("Check")
            spawn.assert_not_called()
            signal.return_value = False
            server.open_window("voice-check")
            self.assertEqual(spawn.call_args.args[0][1:], ["--attached", "--check-voice"])
            server.open_window("mini")
            signal.assert_called_with("Mini")
            self.assertEqual(spawn.call_args.args[0][1:], ["--attached", "--mini"])
            signal.return_value = True
            server.open_window("mini")
            self.assertEqual(spawn.call_count, 2)

    def test_stale_tray_quit_cannot_disconnect_or_discard_a_new_preview(self):
        stale = dict(fromTray=True, expectedRevision=self.e.revision(), discardPreview=True)
        self.h("/api/preview", dict(settings=dict(self.e.current, gain=3)))
        self.assertTrue(self.e.ping(client="tray")["preview"])
        with patch.object(self.e.live, "stop") as stop:
            for path in ("/api/quit", "/api/disconnect-and-quit"):
                with self.assertRaisesRegex(ValueError, "changed"):
                    self.h(path, stale)
                with self.assertRaisesRegex(ValueError, "unsaved"):
                    self.h(path, dict(fromTray=True, expectedRevision=self.e.revision()))
            stop.assert_not_called()
        self.assertFalse(self.e.quit_requested)
        self.assertTrue(self.h("/api/quit", dict(stale, expectedRevision=self.e.revision()))["ok"])

    def test_stalled_icon_restores_immediately_without_restarting_audio(self):
        icon = server.TrayIcon()
        original = self.e.mic_file.read_bytes()
        now = server.time.monotonic()
        icon.proc = Mock()
        icon.proc.poll.return_value = 86
        icon.started_at = now - 45
        with (patch.object(server, "TRAY_EXE", Path(sys.executable)), patch.object(server.subprocess, "Popen") as spawn,
              patch.object(server.ctypes.windll.user32, "GetSystemMetrics", return_value=0)):
            spawn.return_value.poll.return_value = None
            icon.keep()
            icon.keep()
            self.assertTrue(icon.alive())
            spawn.assert_called_once()
            self.assertEqual(original, self.e.mic_file.read_bytes())
            # A second immediate failure must back off.
            icon.proc.poll.return_value = 86
            icon.keep()
            self.assertFalse(icon.alive())
            self.assertGreater(icon.retry_at, now)
            spawn.assert_called_once()


if __name__ == "__main__":
    unittest.main()
