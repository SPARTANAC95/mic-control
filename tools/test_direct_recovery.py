"""Temporary endpoint and service fixtures. No live audio or installed settings."""
import ctypes
import io
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_engine_performance import isolated, server


class DirectRecovery(unittest.TestCase):
    def setUp(self):
        self.app, self.inputs, _ = self.enterContext(isolated())
        self.app.write_sound()
        self.now = self.app._last_scan
        self.enterContext(patch.object(server.time, "monotonic", side_effect=lambda: self.now))
        self.service = self.enterContext(patch.object(server, "audio_service_pid", return_value=300))
        self.assertEqual(self.app.snapshot()["directHealth"]["status"], "healthy")
        self.poll(1)

    def poll(self, seconds, changed=False, resumed=False):
        self.now += seconds
        self.app.poll_devices(self.now, changed, resumed=resumed)
        return self.app.ping()["directHealth"]

    def test_same_microphone_service_restart_preserves_mute_and_rechecks_config(self):
        a = self.app
        a.handle("/api/mixer", {"micMute": True})
        original = a.mic_file.read_bytes()
        a.monitor.on = True
        with patch.object(a.monitor, "sync") as sync, patch.object(a.monitor, "reset_direct") as reset:
            self.service.return_value = 0
            before = self.poll(5)
            self.assertEqual((before["status"], before["interruptions"]), ("recovering", 1))
            sync.assert_called_with(None)
            self.assertFalse(a.ping()["micConnected"])
            self.assertTrue(a.ping()["muted"])
            self.assertEqual(before, self.poll(2))
            a.mic_file.write_text("corrupt")
            self.service.return_value = 301
            after = self.poll(1)
            self.assertEqual(after, a.snapshot()["directHealth"])
            self.assertEqual((after["status"], after["interruptions"], after["recoveries"]), ("healthy", 1, 1))
            self.assertEqual(after["lastRecoveryMs"], 3000)
            self.assertEqual(original, a.mic_file.read_bytes())
            self.assertTrue(a.ping()["muted"] and a.ping()["micConnected"])
            sync.assert_called_with("usb")
            reset.assert_called_once()
            self.assertFalse(a.live.active)

    def test_late_usb_after_service_restart_is_one_outage(self):
        a = self.app
        self.service.return_value = 0
        self.assertEqual(self.poll(5)["interruptions"], 1)
        selected = self.inputs.pop()
        self.service.return_value = 302
        waiting = self.poll(1)
        self.assertEqual((waiting["status"], waiting["recoveries"]), ("disconnected", 0))
        self.inputs.append(selected)
        ready = self.poll(2)
        self.assertEqual((ready["status"], ready["interruptions"], ready["recoveries"]), ("healthy", 1, 1))
        self.assertEqual(ready, a.snapshot()["directHealth"])

    def test_a_watchdog_gap_does_not_kill_a_still_reporting_helper(self):
        a = self.app
        a.monitor.on = True
        with patch.object(a.monitor, "activity", return_value={"fresh": True}), \
                patch.object(a.monitor, "sync"), patch.object(a.monitor, "reset_direct") as reset:
            self.poll(11, resumed=True)
            reset.assert_not_called()

    def test_missed_service_stop_detects_changed_pid_without_reloading_clean_apo(self):
        a = self.app
        self.service.return_value = 301
        with patch.object(server, "write_atomic") as write, patch.object(a.monitor, "_start") as launch:
            state = self.poll(5)
            self.assertEqual((state["interruptions"], state["recoveries"]), (1, 1))
            self.assertEqual(state, self.poll(5))
            write.assert_not_called()
            launch.assert_not_called()

    def test_deliberate_detach_does_not_reconnect_or_count_on_wake(self):
        a = self.app
        previous = a.handle("/api/detach", {})["directHealth"]
        self.assertEqual(previous["status"], "detached")
        self.service.return_value = 302
        with patch.object(a, "hook") as hook, patch.object(a.monitor, "_start") as launch:
            self.assertEqual(previous, self.poll(11, resumed=True))
            a.heal()
            self.assertFalse(a.is_hooked())
            hook.assert_not_called()
            launch.assert_not_called()

    def test_unplug_does_not_take_over_matching_twin_and_replug_counts_once(self):
        a = self.app
        self.inputs.append(dict(self.inputs[0], id="twin"))
        self.poll(1, changed=True)
        selected = self.inputs.pop(0)
        lost = self.poll(1, changed=True)
        self.assertEqual(a.device_id, "usb")
        self.assertEqual(lost["status"], "disconnected")
        self.assertEqual(lost, self.poll(2))
        self.inputs.append(selected)
        state = self.poll(2)
        self.assertEqual(a.device_id, "usb")
        self.assertEqual((state["status"], state["interruptions"], state["recoveries"]), ("healthy", 1, 1))
        self.assertEqual(state["lastRecoveryMs"], 4000)

    def test_format_refresh_and_apo_removal_pause_an_existing_monitor(self):
        a = self.app
        a.monitor.on = True
        with patch.object(a.monitor, "sync") as sync, patch.object(a.monitor, "reset_direct") as reset:
            self.inputs[0]["channels"] = 1
            self.poll(1, True)
            reset.assert_called_once()
            sync.assert_called_once_with("usb")
            self.inputs[0]["apo"] = False
            self.assertEqual(self.poll(1, True)["status"], "setup")
            sync.assert_called_with(None)
            self.inputs[0]["apo"] = True
            self.assertEqual(self.poll(1, True)["recoveries"], 1)
            sync.assert_called_with("usb")

    def test_wake_restores_a_temporary_voice_bypass_and_rechecks_devices(self):
        a = self.app
        before = a.mic_file.read_bytes()
        a.handle("/api/voice/begin", {"deviceId": "usb", "duration": 22})
        self.assertTrue(a.bypass)
        with patch.object(a, "refresh_devices", wraps=a.refresh_devices) as refresh:
            self.poll(11, resumed=True)
            refresh.assert_called_once()
        self.assertIsNone(a.voice_hold)
        self.assertFalse(a.bypass)
        self.assertEqual(before, a.mic_file.read_bytes())
        self.assertEqual(a.ping()["directHealth"]["interruptions"], 0)
        a.handle("/api/bypass", {"on": True})  # manual bypass stays intentional
        self.poll(60, resumed=True)
        self.assertTrue(a.bypass)

    def test_unplug_drops_auto_level_bypass_immediately(self):
        a = self.app
        a.handle("/api/bypass", {"autoLevel": True, "on": True})
        self.inputs.clear()
        self.poll(1, True)
        self.assertIsNone(a.level_hold)
        self.assertFalse(a.bypass)

    def test_heal_counts_external_damage_once_and_stops_reloading_clean_files(self):
        a = self.app
        original = a.mic_file.read_bytes()
        a.mic_file.write_text("not the saved mix")
        a.heal()
        state = a.ping()["directHealth"]
        self.assertEqual((state["status"], state["recoveries"], state["interruptions"]), ("healthy", 1, 1))
        self.assertEqual(original, a.mic_file.read_bytes())
        with patch.object(a, "plugins_ok", return_value=False), patch.object(a, "install_plugins"), \
                patch.object(server, "write_atomic") as write:
            a.heal()
            a.heal()
            write.assert_not_called()
        self.assertEqual(a.ping()["directHealth"], state)

    def test_ping_does_not_probe_and_cannot_mutate_health(self):
        self.service.reset_mock()
        for _ in range(20):
            self.app.ping()["directHealth"]["interruptions"] = 999
        self.assertEqual(self.app.ping()["directHealth"]["interruptions"], 0)
        self.service.assert_not_called()

    def test_monitor_requires_fresh_connection_before_start(self):
        a = self.app
        a.mic_file.write_text("truncated")
        with patch.object(a.monitor, "_start") as start:
            with self.assertRaisesRegex(ValueError, "Equalizer APO"):
                a.handle("/api/monitor", {"on": True, "source": "mic"})
            self.assertFalse(a.monitor.on)
            start.assert_not_called()


class MonitorFeedback(unittest.TestCase):
    def test_frozen_meter_retires_before_the_next_watchdog_tick(self):
        m = server.Monitor({})
        m.on, m.started_at, m.proc = True, 10., Mock()
        m.proc.poll.return_value = None
        with patch.object(server.time, "monotonic", return_value=11.) as now:
            first = m.activity()
            self.assertFalse(first["fresh"] or first["running"])
            self.assertTrue(first["pending"])
            self.assertIsNone(first["ageMs"])
            m.proc.stdout = io.StringIO('{"peak":0.15,"latencyMs":12}\n')
            m._read(m.proc)
            now.return_value += .125
            active = m.activity()
            self.assertTrue(active["running"] and active["fresh"])
            self.assertEqual(active["ageMs"], 125)
            now.return_value += m.STATUS_TIMEOUT
            expired = m.activity()
            self.assertFalse(expired["running"] or expired["fresh"])
            self.assertEqual(expired["status"], {})

    def test_read_only_audio_service_probe_closes_handles_on_all_paths(self):
        dll = Mock()
        dll.OpenSCManagerW.return_value = 11
        dll.OpenServiceW.return_value = 17

        def read(handle, kind, state, size, needed):
            self.assertEqual((handle.value, kind, size), (17, 0, 36))
            state[1], state[7] = 4, 1234
            return 1

        with patch.object(server, "STATE_FILE", server.APP_DIR / "unused"), \
                patch.object(server, "APO_CONFIG_OVERRIDE", None), patch.object(server, "PORT", 47820), \
                patch.object(ctypes, "WinDLL", return_value=dll):
            dll.QueryServiceStatusEx.side_effect = read
            self.assertEqual(server.audio_service_pid(), 1234)
            self.assertEqual(dll.OpenServiceW.call_args.args[1:], ("Audiosrv", 4))
            dll.QueryServiceStatusEx.side_effect = OSError("unavailable")
            self.assertIsNone(server.audio_service_pid())
            self.assertEqual([c.args[0].value for c in dll.CloseServiceHandle.call_args_list], [17, 11, 17, 11])


if __name__ == "__main__":
    unittest.main()
