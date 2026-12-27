"""Offline recovery checks. Fake process pipes, hotplug events and a temporary APO config."""
import io
import json
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import chain
import server


class Process:
    """No native endpoint or helper is opened by these tests."""
    def __init__(self, *args, **kwargs):
        self.stdin = io.StringIO()
        self.code = None

    def poll(self):
        return self.code

    def wait(self, timeout):
        if self.stdin.getvalue().endswith("q\n"):
            self.code = 0
        if self.code is None:
            raise server.subprocess.TimeoutExpired("monitor", timeout)
        return self.code

    def kill(self):
        self.code = 1

    def report(self, monitor, **message):
        self.stdout = io.StringIO(json.dumps(message) + "\n")
        monitor._read(self)


class MonitorRecovery(unittest.TestCase):
    def setUp(self):
        self.now = 100
        self.outputs = [{"id": "headphones", "default": True}]
        self.m = server.Monitor({"output": "headphones", "volume": .25, "mode": "auto"})
        self.m.on = True
        self.launch = self.start(patch.object(server.subprocess, "Popen", side_effect=Process))
        self.start(patch.object(server.threading, "Thread"))
        self.start(patch.object(server.time, "monotonic", lambda: self.now))
        self.start(patch.object(server, "log"))
        self.start(patch.object(server, "MONITOR_EXE", Path(__file__)))
        self.start(patch.object(self.m, "list_outputs", return_value=self.outputs))

    def start(self, patcher):
        self.addCleanup(patcher.stop)
        return patcher.start()

    def test_hung_driver_on_open_expires_and_restarts_once(self):
        m = self.m
        m.sync("usb")
        old = m.proc
        self.now += m.START_TIMEOUT - .1
        m.sync("usb")
        self.assertIs(old, m.proc)
        self.now += .1
        m.sync("usb")
        self.assertEqual(old.poll(), 1)
        self.assertIsNone(m.proc)
        self.assertEqual(m.activity()["retryInMs"], 1000)
        self.assertIn("stopped responding", m.error)
        self.now += 1
        m.sync("usb")
        m.proc.report(m, latencyMs=9, peak=0)
        self.assertEqual(m.activity()["recoveries"], 1)
        self.assertEqual(self.launch.call_count, 2)
        self.assertIsNone(m.error)
        self.assertEqual(m.volume, .25)

    def test_silent_monitor_is_healthy_but_expired_status_is_reaped(self):
        m = self.m
        m.sync("usb")
        old = m.proc
        for _ in range(20):
            self.now += 1
            old.report(m, latencyMs=8.5, peak=0, underruns=0)
            m.sync("usb")
        self.assertIs(old, m.proc)
        self.now += m.STATUS_TIMEOUT
        old.report(m, latencyMs=float("nan"))
        m.sync("usb")
        self.assertIsNone(m.proc)
        self.now += 1
        m.sync("usb")
        self.assertIsNotNone(m.proc)
        self.assertIsNot(m.proc, old)
        old.report(m, error="stale device")
        old.report(m, latencyMs=123, peak=1)
        self.assertIsNone(m.error)
        self.assertIsNone(m.last_status_at)
        self.assertEqual(m.status, {})

    def test_brief_restarts_back_off_and_stable_stream_resets_budget(self):
        m = self.m
        m.sync("usb")
        for delay in (1, 2, 4, 8, 16, 30, 30):
            self.now += 1
            m.proc.report(m, latencyMs=10, underruns=0)
            m.proc.code = 1
            m.sync("usb")
            self.assertEqual(m.activity()["retryInMs"], delay * 1000)
            self.now += delay - .5
            m.sync("usb")
            self.assertIsNone(m.proc)
            self.now += .5
            m.sync("usb")
        for _ in range(m.STABLE_AFTER):
            self.now += 1
            m.proc.report(m, latencyMs=11, underruns=1)
            m.sync("usb")
        self.assertEqual(m.activity()["failures"], 0)
        self.assertEqual(m.activity()["recoveries"], 7)

    def test_output_removed_and_replugged_never_falls_back_to_speakers(self):
        m = self.m
        m.sync("usb")
        proc = m.proc
        self.outputs[:] = [{"id": "speakers", "default": True}]
        m.sync("usb")
        self.assertEqual(proc.poll(), 0)
        self.assertIsNone(m.proc)
        self.assertIn("paused", m.activity()["error"])
        self.now += 10
        self.outputs.append({"id": "headphones"})
        m.sync("usb")
        args = self.launch.call_args.args[0]
        self.assertEqual(args[args.index("--render") + 1], "headphones")
        self.assertIn("--exclusive", args)
        m.proc.report(m, latencyMs=20)
        self.assertEqual(m.recoveries, 1)

    def test_user_stop_cancels_launch_failure_and_future_retries(self):
        m = self.m
        self.launch.side_effect = OSError("unavailable")
        m.sync("usb")
        m.sync("usb")
        self.assertEqual(self.launch.call_count, 1)
        self.assertIn("unavailable", m.error)
        m.shutdown()
        self.now += 100
        m.sync("usb")
        self.assertEqual(self.launch.call_count, 1)
        self.assertFalse(m.activity()["on"])
        self.assertEqual(m.activity()["retryInMs"], 0)


class DeviceRecovery(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = Path(tmp.name)
        self.cfg = home / "apo"
        self.cfg.mkdir()
        self.mic = dict(id="usb", adapter="Focusrite", name="Mic", channels=2,
                        rate=48000, apo=True, apoKey="fake")
        self.devices = [self.mic]
        for p in [patch.object(server, "STATE_FILE", home / "settings.json"),
                  patch.object(server, "LOG_FILE", home / "recovery.log"),
                  patch.object(server, "apo_paths", return_value=(None, self.cfg)),
                  patch.object(server, "autostart_enabled", return_value=False),
                  patch.object(server, "key_mtime", return_value=None),
                  patch.object(server, "capture_devices", side_effect=lambda: list(self.devices)),
                  patch.object(server, "playback_devices", return_value=[]),
                  patch.object(server.Monitor, "list_outputs", return_value=[]),
                  patch.object(server, "RELOAD_GAP", 0)]:
            p.start()
            self.addCleanup(p.stop)
        server.STATE_FILE.write_text(json.dumps({"applied": {"mute": True, "gain": 5}}))
        self.e = server.MicControl()
        self.e.lib.files.clear()
        self.e.startup()

    def test_same_id_replug_without_registry_event_preserves_mute_and_no_rewrites(self):
        e = self.e
        e.monitor.on = True
        self.devices.clear()
        with patch.object(e.monitor, "sync") as sync, patch.object(server, "write_atomic") as write:
            e.poll_devices(e._last_scan + 1, True)
            sync.assert_called_once_with(None)
            self.assertFalse(e.mic_connected())
            self.devices.append(self.mic)
            e.poll_devices(e._last_scan + 2, False)
            self.assertTrue(e.mic_connected())
            sync.assert_called_with("usb")
            self.assertTrue(e.ping()["muted"])
            self.assertEqual(e.current["gain"], 5)
            write.assert_not_called()

    def test_detach_cancels_retries_and_does_not_restart_on_replug(self):
        e = self.e
        e.monitor.on, e.monitor.retry_at = True, server.time.monotonic() + 10
        e.handle("/api/detach", {})
        self.assertFalse(e.monitor.on)
        self.assertEqual(e.monitor.retry_at, 0)
        with patch.object(e, "hook") as hook, patch.object(e.monitor, "_start") as launch:
            self.devices.clear()
            e.refresh_devices()
            self.devices.append(dict(self.mic, id="usb2"))
            e.refresh_devices()
            e.heal()
            e.monitor.sync(e.device_id)
            hook.assert_not_called()
            launch.assert_not_called()
        self.assertTrue(e.detached and e.current["mute"])
        self.assertFalse(e.is_hooked())

    def test_multiple_crashes_when_settings_locked_guard_all_and_retry_one_save(self):
        e = self.e
        crash = server.time.time()
        with patch.object(e, "save", side_effect=OSError("locked")) as save, \
                patch.object(e, "write_mic", wraps=e.write_mic) as write:
            e.check_crashes([(crash, chain.GATE_DLL), (crash, chain.COMP_DLL)])
            save.assert_called_once()
            write.assert_called_once()
        self.assertTrue(e._pending_recovery_save)
        self.assertEqual(e.lib.disabled, {"reagate", "reacomp"})
        e.heal()
        self.assertFalse(e._pending_recovery_save)
        data = json.loads(server.STATE_FILE.read_text())
        self.assertEqual(set(data["crashGuard"]), {"reagate", "reacomp"})
        self.assertTrue(data["applied"]["mute"])

    def test_renumbered_microphone_save_retries_without_losing_preview(self):
        e = self.e
        e.current["gain"] = 7
        e.monitor.on = True
        self.devices[:] = [dict(self.mic, id="usb2")]
        with patch.object(e, "save", side_effect=OSError("locked")), patch.object(e.monitor, "sync") as sync:
            e.refresh_devices()
            sync.assert_called_once_with("usb2")
        e.heal()
        data = json.loads(server.STATE_FILE.read_text())
        self.assertEqual(data["device"], "usb2")
        self.assertTrue(data["applied"]["mute"])
        self.assertEqual(data["applied"]["gain"], 5)
        self.assertEqual(e.current["gain"], 7)

    def test_crash_log_timeout_retries_same_interval(self):
        e = self.e
        since = e.crash_checked
        with patch.object(server, "audio_crashes", side_effect=[None, [(since, chain.GATE_DLL)]]):
            self.assertEqual(e.find_crashes(), [])
            self.assertEqual(e.crash_checked, since)
            self.assertEqual(e.find_crashes(), [(since, chain.GATE_DLL)])

    def test_watchdog_holds_fault_across_busy_settings_lock(self):
        e = self.e
        fault = [(server.time.time(), chain.GATE_DLL)]
        ticks = 0

        def tick(_):
            nonlocal ticks
            ticks += 1
            if ticks > 2:
                e.quit_requested = True

        with patch.object(server, "app", e), patch.object(server, "server"), \
                patch.object(server, "use_tray", False), patch.object(server.time, "sleep", tick), \
                patch.object(server, "CRASH_CHECK_EVERY", 1), patch.object(e, "find_crashes", return_value=fault) as read, \
                patch.object(e, "lock") as lock, patch.object(server, "current_engine_version", return_value=e.engine_version):
            lock.acquire.side_effect = [False, True]
            server.watchdog()
            read.assert_called_once()
        self.assertIn("reagate", e.lib.disabled)


class DriverEvents(unittest.TestCase):
    def test_xml_events_in_utc_filter_other_apps_and_support_legacy_records(self):
        when = "2026-12-15T03:00:00.1234567Z"
        stamp = datetime.fromisoformat(when[:-2] + "+00:00").timestamp()
        def event(body):
            return ('<Event xmlns="http://schemas.microsoft.com/win/2004/08/events/event">'
                    f'<System><TimeCreated SystemTime="{when}"/></System><EventData>{body}</EventData></Event>')
        events = event('<Data Name="AppName">AuDiOdG.ExE</Data><Data Name="ModuleName">TDR Nova.dll</Data>')
        events += event("<Data>audiodg.exe</Data><Data>1</Data><Data>2</Data><Data>ReaGate.dll</Data>")
        events += event('<Data Name="AppName">other.exe</Data><Data Name="ModuleName">audiodg.exe</Data>')
        xml = SimpleNamespace(stdout=events.encode("utf-16"), returncode=0)
        with patch.object(server, "has_application_errors", return_value=True), \
                patch.object(server.subprocess, "run", return_value=xml):
            self.assertEqual(server.audio_crashes(stamp - 1), [(stamp, "TDR Nova.dll"), (stamp, "ReaGate.dll")])
            self.assertEqual(server.audio_crashes(stamp + 1), [])
            xml.stdout = ('<?xml version="1.0"?><Events>' + events + '</Events>').encode("utf-8")
            self.assertEqual(server.audio_crashes(stamp - 1), [(stamp, "TDR Nova.dll"), (stamp, "ReaGate.dll")])
            xml.stdout = b"<Event>"
            self.assertIsNone(server.audio_crashes(stamp - 1))


if __name__ == "__main__":
    unittest.main()
