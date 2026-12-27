"""Offline controller tests. No hardware streams, installed settings or system APO files."""
from contextlib import closing, contextmanager
import copy
import ctypes
import http.client
import json
from pathlib import Path
import socket
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_engine_performance import isolated, Probe, server
import chain
import mic_watch


class Editing(unittest.TestCase):
    def setUp(self):
        self.e, self.inputs, _ = self.enterContext(isolated())
        self.e.snapshot()

    def test_apply_does_not_commit_another_windows_preview(self):
        a = self.e
        original = copy.deepcopy(a.applied)
        first = dict(a.current, gain=3)
        second = dict(a.current, gain=7)
        a.handle("/api/preview", {"settings": first})
        a.handle("/api/preview", {"settings": second})
        with patch.object(a, "write_mic") as write, patch.object(a, "save") as save:
            for bad in (first, None, [], 1):
                with self.assertRaises(ValueError):
                    a.handle("/api/apply", {"expectedSettings": bad})
            write.assert_not_called()
            save.assert_not_called()
        self.assertEqual(a.current, second)
        self.assertEqual(a.applied, original)
        a.handle("/api/apply", {"expectedSettings": second})
        self.assertEqual(a.applied, second)

    def test_cached_preset_matches_follow_edits_deletions_and_failed_saves(self):
        a = self.e
        a.handle("/api/presets/save", {"name":"Test", "settings":a.current})
        self.assertEqual(a.ping()["voicePreset"], "Test")
        with patch.object(a, "active_preset", side_effect=AssertionError("idle rescan")):
            first = a.ping()
            first["voicePresets"].clear()
            self.assertTrue(a.ping()["voicePresets"])
            self.assertEqual(a.ping()["voicePreset"], "Test")
        a.handle("/api/preview", {"settings":dict(a.current, bass={"gain":5})})
        self.assertNotEqual(a.ping()["voicePreset"], "Test")
        a.handle("/api/revert", {})
        self.assertEqual(a.ping()["voicePreset"], "Test")
        with patch.object(a, "save", side_effect=OSError("disk full")), self.assertRaises(OSError):
            a.handle("/api/presets/delete", {"name":"Test"})
        self.assertEqual(a.ping()["voicePreset"], "Test")
        a.handle("/api/presets/delete", {"name":"Test"})
        self.assertNotEqual(a.ping()["voicePreset"], "Test")

    def test_apply_handles_normalization_and_tray_mute(self):
        a = self.e
        edit = dict(a.current, gain=9.12345)
        a.handle("/api/preview", {"settings": edit})
        a.handle("/api/mixer", {"micMute": True, "guitarOn": True, "guitarMute": True})
        a.handle("/api/apply", {"expectedSettings": edit})
        self.assertEqual(a.applied["gain"], 9.12)
        self.assertEqual(a.mixer_switches(), (True, True, True))
        a.handle("/api/preview", {"settings": dict(a.current, gain=5)})
        a.handle("/api/apply", {})  # clients from a previous release
        self.assertEqual(a.applied["gain"], 5)

    def test_only_render_final_slider_value_and_never_delay_mute(self):
        a = self.e
        last = a.mic_file.read_bytes()
        with patch.object(server, "RELOAD_GAP", 60), patch.object(chain, "render", wraps=chain.render) as render:
            a.last_write = time.monotonic()
            for i in range(50):
                a.handle("/api/preview", {"settings": dict(a.current, gain=i / 5)})
            render.assert_not_called()
            self.assertEqual(a.mic_file.read_bytes(), last)
            self.assertIsNotNone(a.flush_timer)
            a.handle("/api/mixer", {"micMute": True})
            self.assertEqual(render.call_count, 1)
            self.assertIsNone(a.flush_timer)
            self.assertEqual(a.current["gain"], 9.8)
            self.assertTrue(a.ping()["muted"])
            self.assertIn("Copy: L=0.0", a.mic_file.read_text())

    def test_expired_slider_timer_cannot_consume_a_newer_one(self):
        a = self.e
        stale = threading.Timer(1, lambda: None)
        active = threading.Timer(2, lambda: None)
        a.flush_timer = active
        try:
            with patch.object(threading, "current_thread", return_value=stale), patch.object(a, "write_mic") as write:
                a._flush()
            write.assert_not_called()
            self.assertIs(a.flush_timer, active)
        finally:
            a.flush_timer = None

    def test_identity_and_role_changes_invalidate_voice_information(self):
        a = self.e
        a.mic_watch._level.speech.extend([(1, -30.)] * 500)
        self.assertIsNotNone(a.ping()["voice"])
        self.inputs.append(dict(self.inputs[0], id="other", name="Other"))
        a.handle("/api/device", {"id": "other"})
        self.assertIsNone(a.ping()["voice"])
        a.mic_watch._level.speech.extend([(1, -30.)] * 500)
        self.inputs.pop()
        a.refresh_devices()
        self.assertIsNone(a.ping()["voice"])
        self.assertIsNone(a.mic_watch.read()[0])

    def test_muted_mic_never_polls_or_saves_old_history(self):
        a = self.e
        a.handle("/api/mixer", {"micMute": True})
        with patch.object(a.mic_watch, "heard", side_effect=AssertionError), \
                patch.object(a.mic_watch, "read", side_effect=AssertionError):
            self.assertIsNone(a.watched_mic())
            self.assertIsNone(a.ping()["voice"])
            a.note_voice()
        self.assertFalse(a.voice_history.points)

    def test_new_auto_level_clears_dismissal_on_disk_and_rolls_back_on_failure(self):
        a = self.e
        level = {"speech": -35, "noise": -73, "peak": -21, "gain": 10, "when": "2026-12-20 15:00"}
        a.save_changes(quiet_ok=12)
        a.input_change = {"from": "2", "to": "1"}
        with patch.object(a, "save", side_effect=OSError), self.assertRaises(OSError):
            a.handle("/api/level", level)
        self.assertEqual(a.quiet_ok, 12)
        self.assertIsNotNone(a.input_change)
        a.handle("/api/level", level)
        self.assertIsNone(a.quiet_ok)
        self.assertIsNone(a.input_change)
        self.assertIsNone(server.MicControl().quiet_ok)

    def test_dismissed_format_notice_refreshes_other_windows(self):
        a = self.e
        self.inputs[0]["rate"] = 44100
        a.refresh_devices()
        old = a.ping()["revision"]
        new = a.handle("/api/notice/clear", {})
        self.assertIsNone(new["inputChange"])
        self.assertNotEqual(old, new["revision"])


class Handover(unittest.TestCase):
    def setUp(self):
        self.e, _, _ = self.enterContext(isolated())
        self.e.features.update(soundboard=True, sound=True)
        self.board = server.soundboard.Soundboard(server.APP_DIR, server.STATE_FILE.parent)
        self.enterContext(patch.object(server, "board", self.board))
        self.enterContext(patch.object(server, "players", None))
        self.addCleanup(self.board.close)

    def test_disconnect_never_removes_mute_under_a_live_chat_mic(self):
        a = self.e
        a.handle("/api/mixer", {"micMute": True})
        original = a.mic_file.read_bytes()
        self.board.route_input = "usb"
        for route in ("/api/detach", "/api/disconnect-and-quit"):
            with self.assertRaisesRegex(ValueError, "Disconnect chat"):
                a.handle(route, {})
            self.assertFalse(a.detached or a.quit_requested)
            self.assertTrue(a.is_hooked())
            self.assertEqual(a.mic_file.read_bytes(), original)
        # A confirmed dead worker cannot hold the microphone hostage.
        self.board.proc = Mock()
        self.board.proc.poll.return_value = 1
        self.board.mic_fx_id = "clip"
        a.handle("/api/detach", {})
        self.assertIsNone(self.board.route_input)
        self.assertIsNone(self.board.mic_fx_id)
        self.assertTrue(a.detached)
        with self.assertRaisesRegex(ValueError, "Reconnect"):
            server.soundboard_action("route", {"on": True, "mic": True})
        with patch.object(self.board, "handle") as handle:
            server.soundboard_action("route", {"on": True, "mic": False})
            handle.assert_called_once()

    def test_busy_board_never_queues_mute_behind_a_decoder(self):
        ready, done = threading.Event(), threading.Event()

        def decoding():
            with self.board.lock:
                ready.set()
                done.wait(5)

        worker = threading.Thread(target=decoding)
        worker.start()
        try:
            self.assertTrue(ready.wait(2))
            with self.assertRaisesRegex(ValueError, "busy"):
                self.e.handle("/api/live", {"start": True})
            self.assertFalse(self.e.ready_to_restart(True))
            # The feature switch may briefly wait for a normal status poll, but
            # while it waits the settings lock must still be available for mute.
            pending, finished = threading.Event(), threading.Event()
            original = server.board_guard

            @contextmanager
            def waiting(*args, **kwargs):
                pending.set()
                with original(*args, **kwargs) as held:
                    yield held

            def disable():
                self.e.handle("/api/feature", {"feature":"soundboard", "on":False})
                finished.set()

            with patch.object(server, "board_guard", waiting):
                toggle = threading.Thread(target=disable)
                toggle.start()
                self.assertTrue(pending.wait(1))
                self.assertTrue(self.e.lock.acquire(timeout=.4))
                self.e.lock.release()
                self.e.handle("/api/mixer", {"micMute": True})
                self.assertTrue(self.e.ping()["muted"])
                self.assertFalse(finished.is_set())
                done.set()
                toggle.join(3)
                self.assertTrue(finished.is_set())
                self.assertFalse(self.e.features["soundboard"])
        finally:
            done.set()
            worker.join(2)

    def test_restart_checks_recording_chat_preview_and_player_twice(self):
        a = self.e
        self.assertTrue(a.ready_to_restart(True))
        for field, value in (("record_id", "take"), ("chat_active", True), ("route_input", "usb")):
            with patch.object(self.board, field, value):
                self.assertFalse(a.ready_to_restart(True, retire=True))
                with self.assertRaisesRegex(ValueError, "recording"):
                    a.handle("/api/restart", {})
                self.assertFalse(a.retiring)
        with patch.object(a.monitor, "source", "preview"):
            self.assertFalse(a.ready_to_restart(True))
        with patch.object(server, "players") as p:
            p.busy.return_value = True
            self.assertFalse(a.ready_to_restart(True, retire=True))
            with self.assertRaisesRegex(ValueError, "Player import"):
                a.handle("/api/feature", {"feature": "sound", "on": False})
            self.assertTrue(a.features["sound"])
        self.assertTrue(a.ready_to_restart(True, retire=True))
        with self.assertRaisesRegex(ValueError, "closing"):
            server.soundboard_action("record-start", {})
        with self.assertRaisesRegex(ValueError, "closing"):
            server.player_action("add", {})
        self.assertIsNone(self.board.proc)

    def test_replacement_keeps_an_isolated_session_isolated(self):
        with patch.object(server.sys, "argv", ["server.py", "--no-tray", "--port", "47829"]), \
                patch.object(server, "PORT", 47829), patch.object(server.subprocess, "Popen") as popen:
            server.spawn_replacement()
            args = popen.call_args.args[0]
            self.assertIn("--no-tray", args)
            self.assertEqual(args[args.index("--port")+1], "47829")
            self.assertIn("--no-window", args)

    def test_opening_a_cold_library_leaves_the_mixer_available(self):
        with patch.object(server, "DATA_DIR", server.STATE_FILE.parent):
            def load_slowly(*args):
                self.assertFalse(self.e.lock.locked())
                self.assertFalse(self.e.ready_to_restart(True))
                self.e.handle("/api/mixer", {"micMute": True})
                self.assertTrue(self.e.ping()["muted"])
                raise ValueError("simulated busy disk")

            with patch.object(server, "board", None), \
                    patch.object(server.soundboard, "Soundboard", side_effect=load_slowly), \
                    self.assertRaisesRegex(ValueError, "busy disk"):
                server.soundboard_action("warmup", {})
            with patch.object(server.player, "Player", side_effect=load_slowly), \
                    self.assertRaisesRegex(ValueError, "busy disk"):
                server.active_player()
        self.assertTrue(self.e.ready_to_restart(True))

    def test_unreadable_libraries_are_not_treated_as_corrupt(self):
        root = server.STATE_FILE.parent
        self.board.meta.write_bytes(b'{"clips":[]}')
        with patch.object(Path, "read_bytes", side_effect=PermissionError("locked")), \
                patch.object(server.soundboard.Soundboard, "write_atomic") as save, \
                self.assertRaisesRegex(ValueError, "Could not read"):
            server.soundboard.Soundboard(server.APP_DIR, root)
        save.assert_not_called()
        self.assertTrue(self.board.meta.is_file())
        self.assertFalse(list(self.board.root.glob("library.broken-*.json")))
        with patch.object(Path, "read_text", side_effect=PermissionError("locked")), \
                patch.object(server.player.Player, "_recover") as recover, \
                self.assertRaisesRegex(ValueError, "Could not read"):
            server.player.Player(server.APP_DIR, root, server.log)
        recover.assert_not_called()

    def test_startup_hooks_only_a_complete_chain(self):
        a = self.e
        a.unhook()
        a.applied["mute"] = a.current["mute"] = True
        with patch.object(a, "install_plugins"), patch.object(a, "install_sound_plugins"), \
                patch.object(a, "write_mic", side_effect=lambda **kw: setattr(a, "mic_error", "locked")):
            a.startup()
        self.assertFalse(a.is_hooked())
        a.heal()
        self.assertTrue(a.is_hooked())
        self.assertEqual(a.mic_file.read_text(), a.last_text)
        self.assertTrue(a.ping()["muted"])


class Persistence(unittest.TestCase):
    def setUp(self):
        self.e, _, _ = self.enterContext(isolated())
        self.e.save()
        self.backup = server.STATE_FILE.with_name("settings.backup.json")

    def test_no_disk_writes_on_unchanged_settings(self):
        with patch.object(server, "write_atomic") as write, patch.object(server, "keep_history") as history:
            self.e.save()
            write.assert_not_called()
            history.assert_not_called()

    def test_short_read_lock_never_rolls_back_a_valid_profile(self):
        original = json.loads(server.STATE_FILE.read_bytes())
        original["applied"]["gain"] = 12
        server.STATE_FILE.write_text(json.dumps(original))
        with patch.object(Path, "read_text", side_effect=[PermissionError("busy"), json.dumps(original)]), \
                patch.object(server.time, "sleep") as sleep:
            data, reason = server.load_settings()
        sleep.assert_called_once()
        self.assertFalse(reason)
        self.assertEqual(data["applied"]["gain"], 12)
        self.assertFalse(list(server.STATE_FILE.parent.glob("settings.broken-*.json")))

    def test_corruption_without_an_intact_copy_starts_muted_and_preserves_both_sources(self):
        primary = b'{"applied": null, "presets":{"Mine":{"gain":8}}}'
        backup = b"\xff\xff"
        server.STATE_FILE.write_bytes(primary)
        self.backup.write_bytes(backup)
        a = server.MicControl()
        self.assertIn("Mine", a.presets)
        self.assertIn("before unmuting", a.notice)
        self.assertTrue(a.current["mute"])
        self.assertTrue(a.current["guitar"]["mute"])
        a.lib.files = set()
        a.write_mic(now=True)
        self.assertTrue(a.ping()["muted"])
        self.assertIn("Copy: L=0.0", a.mic_file.read_text())
        a.save()
        self.assertEqual({p.read_bytes() for p in server.STATE_FILE.parent.glob("settings.broken-*.json")},
                         {primary, backup})
        for path in (server.STATE_FILE, self.backup):
            saved = json.loads(path.read_bytes())["applied"]
            self.assertTrue(saved["mute"])
            self.assertTrue(saved["guitar"]["mute"])
        self.assertFalse(list(server.history_dir().glob("settings-????-??-??.json")))

    def test_damaged_mix_must_not_replace_a_good_backup_or_unmute_an_old_one(self):
        backup = {"applied": {"gain": 13, "mute": False, "guitar": {"mute": False}},
                  "presets": {"Radio": {"gain": 2}}}
        self.backup.write_text(json.dumps(backup))
        for damaged in (None, [], {}, {"unrelated": 5}, {"gain": None}, {"gain": "invalid"}, {"mute": None, "gain": 2},
                        {"mute": True, "guitar": {"mute": []}}):
            with self.subTest(mix=damaged):
                server.STATE_FILE.write_text(json.dumps({"applied": damaged}))
                a = server.MicControl()
                self.assertIn("backup", a.notice)
                self.assertIn("Radio", a.presets)
                self.assertEqual(a.applied["gain"], 13)
                self.assertTrue(a.applied["mute"])
                self.assertTrue(a.applied["guitar"]["mute"])
        server.STATE_FILE.write_text(json.dumps({"presets": None, "device": "usb"}))
        self.assertIn("Radio", server.MicControl().presets)
        server.STATE_FILE.unlink()
        self.assertTrue(server.MicControl().applied["mute"])

    def test_recovery_keeps_the_existing_connected_input_over_a_stale_detached_backup(self):
        dev = self.e.device()
        other = dict(dev, id="other", name="Old mic")
        self.backup.write_text(json.dumps({"device": "other", "detached": True, "applied": {"gain": 13}}))
        server.STATE_FILE.write_text("{")
        with patch.object(server, "capture_devices", return_value=[other, dev]):
            a = server.MicControl()
        self.assertFalse(a.detached)
        self.assertEqual(a.device_id, dev["id"])
        a.lib.files = set()
        with patch.object(a, "install_plugins"), patch.object(a, "install_sound_plugins"):
            a.startup()
        self.assertTrue(a.is_hooked())
        self.assertIn("Device: Example Mic\n", a.mic_file.read_text())
        self.assertIn("Copy: L=0.0", a.mic_file.read_text())

    def test_recovery_does_not_choose_between_identical_inputs_or_switch_after_unplug(self):
        dev = self.e.device()
        twin = dict(dev, id="twin")
        other = dict(dev, id="other", name="Other")
        # Even a matching old endpoint ID is not proof of which twin the user
        # last selected. The generated chain can only tell us the label.
        self.backup.write_text(json.dumps({"device": "twin", "applied": {"mute": False}}))
        server.STATE_FILE.write_text("{")
        with patch.object(server, "capture_devices", return_value=[other, twin, dev]):
            a = server.MicControl()
        self.assertIsNone(a.device_id)
        self.assertIn("Several inputs", a.notice)
        self.assertFalse(a.mic_connected())
        a.lib.files = set()
        a.write_mic(now=True)
        self.assertIn("Device: Example Mic\n", a.mic_file.read_text())
        self.assertIn("Copy: L=0.0", a.mic_file.read_text())
        a.refresh_devices()
        self.assertIsNone(a.device_id)
        a.save()
        again = server.MicControl()
        self.assertIsNone(again.device_id)
        self.assertIn("Several inputs", again.notice)
        again.lib.files = set()
        snapshot = again.snapshot()
        self.assertTrue(snapshot["inputNeedsSelection"])
        with self.assertRaisesRegex(ValueError, "previous input"):
            again.handle("/api/device", {"id": dev["id"]})
        chosen = again.handle("/api/device", dict(id=dev["id"], expectedDeviceId=None,
                              releaseMute=True, expectedSwitchId=snapshot["switchId"]))
        self.assertFalse(chosen["inputNeedsSelection"])
        self.assertEqual(again.device_id, dev["id"])
        self.assertTrue(again.current["mute"])
        self.assertEqual(server.MicControl().device_id, dev["id"])

    def test_recovery_does_not_reconnect_a_disconnected_input(self):
        self.e.unhook()
        self.assertFalse(self.e.capture_attached())
        server.STATE_FILE.write_text("{")
        a = server.MicControl()
        a.lib.files = set()
        with patch.object(a, "install_plugins"), patch.object(a, "install_sound_plugins"):
            a.startup()
        self.assertTrue(a.detached)
        self.assertFalse(a.capture_attached())
        self.assertFalse(a.mic_connected())
        self.assertTrue(a.current["mute"])

    def test_a_failed_backup_and_missing_primary_never_reverse_a_mute(self):
        a = self.e
        with patch.object(server, "keep_backup", return_value=False):
            a.handle("/api/mixer", {"micMute": True, "guitarMute": True})
        self.assertTrue(json.loads(server.STATE_FILE.read_bytes())["applied"]["mute"])
        self.assertFalse(json.loads(self.backup.read_bytes())["applied"]["mute"])
        server.STATE_FILE.unlink()
        again = server.MicControl()
        self.assertTrue(again.applied["mute"])
        self.assertTrue(again.applied["guitar"]["mute"])

    def test_cannot_destroy_the_only_damaged_source_if_the_recovery_copy_fails(self):
        primary = b"broken primary"
        backup = b"broken backup"
        server.STATE_FILE.write_bytes(primary)
        self.backup.write_bytes(backup)
        with patch.object(server.shutil, "copyfile", side_effect=OSError("disk full")):
            a = server.MicControl()
            a._save_recovery()
            self.assertTrue(a._pending_recovery_save)
            self.assertEqual(server.STATE_FILE.read_bytes(), primary)
            self.assertEqual(self.backup.read_bytes(), backup)
        a._save_recovery()
        self.assertFalse(a._pending_recovery_save)
        self.assertEqual({f.read_bytes() for f in server.history_dir().glob("*-before-recovery-*.json")},
                         {primary, backup})
        self.assertEqual(self.backup.read_bytes(), server.STATE_FILE.read_bytes())

    def test_new_install_and_older_working_mixes_keep_their_normal_switches(self):
        server.STATE_FILE.unlink()
        self.backup.unlink()
        self.assertFalse(server.MicControl().current["mute"])
        server.STATE_FILE.write_text(json.dumps({"applied": {"version": 1, "gain": 7, "mute": False}}))
        a = server.MicControl()
        self.assertIsNone(a.notice)
        self.assertFalse(a.current["mute"])
        self.assertFalse(a.current["guitar"]["mute"])
        self.assertEqual(a.current["gain"], 7)

    def test_backup_read_lock_after_missing_primary_cannot_overwrite_a_valid_source(self):
        server.STATE_FILE.unlink()
        original = self.backup.read_bytes()
        read = server.read_settings_file

        def deny(path):
            if path == self.backup:
                raise PermissionError("busy")
            return read(path)

        with patch.object(server, "read_settings_file", side_effect=deny):
            a = server.MicControl()
        self.assertTrue(a.current["mute"])
        with patch.object(server.shutil, "copyfile", side_effect=OSError("busy")):
            a.save()
        self.assertIsNotNone(a._pending_backup)
        self.assertEqual(self.backup.read_bytes(), original)
        a.heal()
        self.assertIsNone(a._pending_backup)
        saved, = server.history_dir().glob("settings.backup-before-recovery-*.json")
        self.assertEqual(saved.read_bytes(), original)
        self.assertEqual(self.backup.read_bytes(), server.STATE_FILE.read_bytes())

    def test_unavailable_primary_is_preserved_before_a_recovered_save(self):
        original = json.loads(server.STATE_FILE.read_bytes())
        original["applied"]["gain"] = 17
        content = json.dumps(original).encode()
        server.STATE_FILE.write_bytes(content)
        read = server.read_settings_file

        def deny(path):
            if path == server.STATE_FILE:
                raise PermissionError("locked")
            return read(path)

        with patch.object(server, "read_settings_file", side_effect=deny):
            a = server.MicControl()
        self.assertTrue(a.applied["mute"])
        a.save()
        kept, = server.history_dir().glob("settings-before-recovery-*.json")
        self.assertEqual(kept.read_bytes(), content)
        self.assertTrue(json.loads(server.STATE_FILE.read_bytes())["applied"]["mute"])
        a.save()
        self.assertEqual(list(server.history_dir().glob("settings-before-recovery-*.json")), [kept])

    def test_failed_backup_is_repaired_without_rewriting_the_primary(self):
        original = server.write_atomic

        def refuse(path, *args, **kwargs):
            if path == self.backup:
                raise OSError("backup temporarily locked")
            return original(path, *args, **kwargs)

        with patch.object(server, "write_atomic", side_effect=refuse):
            self.e.handle("/api/boost", {"gain": 11})
        self.assertIsNotNone(self.e._pending_backup)
        primary = server.STATE_FILE.stat().st_mtime_ns
        self.e.heal()
        self.assertEqual(server.STATE_FILE.stat().st_mtime_ns, primary)
        self.assertIsNone(self.e._pending_backup)
        self.assertEqual(self.backup.read_bytes(), server.STATE_FILE.read_bytes())
        self.assertEqual(json.loads(self.backup.read_bytes())["applied"]["gain"], 11)

    def test_locked_settings_retry_keeps_a_live_mute_across_restart(self):
        a = self.e
        a.current["gain"] = 3
        with patch.object(a, "save", side_effect=OSError("locked")), self.assertRaisesRegex(ValueError, "Muted live"):
            a.handle("/api/mixer", {"micMute": True})
        self.assertTrue(a.ping()["muted"])
        self.assertTrue(a._pending_recovery_save)
        a.heal()
        self.assertFalse(a._pending_recovery_save)
        again = server.MicControl()
        self.assertTrue(again.applied["mute"])
        self.assertNotEqual(again.applied["gain"], 3)  # draft never committed

    def test_startup_survives_transient_save_error(self):
        a = self.e
        a.applied["gain"] = 5
        with patch.object(a, "save", side_effect=OSError("busy")), patch.object(a, "install_plugins"):
            a.startup()
        self.assertTrue(a._pending_recovery_save)
        a.heal()
        self.assertEqual(server.MicControl().applied["gain"], 5)

    def test_corrupt_primary_and_backup_can_use_last_intact_day(self):
        folder = server.history_dir()
        folder.mkdir(exist_ok=True)
        saved = {"applied": {"gain": 12, "mute": False}, "presets": {"Mine": {"gain": 4}}}
        (folder / "settings-2026-01-01.json").write_text(json.dumps(saved))
        (folder / "settings-2026-01-02.json").write_text("{")
        (folder / "settings-2026-01-03.json").write_text("[]")
        server.STATE_FILE.write_text("{")
        self.backup.write_text("not JSON")
        a = server.MicControl()
        self.assertEqual(a.applied["gain"], 12)
        self.assertTrue(a.applied["mute"])
        self.assertTrue(a.applied["guitar"]["mute"])
        self.assertIn("Mine", a.presets)
        self.assertIn("restored", a.notice)
        server.STATE_FILE.unlink()
        self.backup.unlink()
        self.assertEqual(server.load_settings(), ({}, False))  # deliberate reset

    def test_partial_plugin_copy_keeps_old_dll_and_no_temp_file(self):
        folder = server.STATE_FILE.parent
        old, new = folder / "old.dll", folder / "new.dll"
        old.write_bytes(b"AAAA")
        new.write_bytes(b"BBBB")
        with patch.object(server.shutil, "copyfile", side_effect=lambda _src, dst: dst.write_bytes(b"B")), \
                self.assertRaises(OSError):
            server.install_plugin(new, old)
        self.assertEqual(old.read_bytes(), b"AAAA")
        with patch.object(server.os, "replace", side_effect=PermissionError), self.assertRaises(PermissionError):
            server.install_plugin(new, old)
        self.assertEqual(old.read_bytes(), b"AAAA")
        self.assertFalse(list(folder.glob("*.tmp")))
        server.install_plugin(new, old)
        self.assertEqual(old.read_bytes(), b"BBBB")
        with patch.object(server.shutil, "copyfile", side_effect=AssertionError):
            server.install_plugin(new, old)
        new.write_bytes(b"")
        with self.assertRaises(OSError):
            server.install_plugin(new, old)
        self.assertFalse(server.compatible_smart_plugin(old))
        self.assertEqual(old.read_bytes(), b"BBBB")

    def test_reformatted_includes_are_not_duplicated_or_left_after_disconnect(self):
        e = self.e
        cfg = e.config_dir / "config.txt"
        other = '# Include: MicControl\\mic.txt\nInclude: other\\MicControl\\mic.txt\nPreamp: -2 dB\n'
        cfg.write_text(other + '  INCLUDe :  "./MICCONTROL/mic.txt"\n'
                       + f'Include: "{e.sound_file}"\n')
        e.hook()
        self.assertTrue(e.is_hooked())
        self.assertNotIn("MICCONTROL/mic", cfg.read_text())
        cfg.write_text(cfg.read_text() + 'Include : "MicControl/mic.txt"\n')
        self.assertFalse(e.is_hooked())
        e.unhook()
        self.assertEqual(cfg.read_text(), other)

    def test_reformatted_capture_include_never_survives_disconnect(self):
        e = self.e
        cfg = e.config_dir / "config.txt"
        cfg.write_text(f'INCLUDE: "{e.mic_file}"\n')
        self.assertTrue(e.capture_attached())
        e.unhook()
        self.assertFalse(e.capture_attached())


class Background(unittest.TestCase):
    def test_notification_rearms_invalidates_and_closes(self):
        with tempfile.TemporaryDirectory() as tmp, \
                patch.object(server, "current_engine_version", side_effect=["one", "two", "three", "four"]) as version, \
                patch.object(server, "page_version", side_effect=["p1", "p2", "p3", "p4"]):
            watch = server.CodeWatch(Path(tmp))
            try:
                self.assertTrue(watch.handle)
                self.assertEqual(watch.poll(0), "one")
                self.assertEqual(watch.poll(1), "one")
                self.assertEqual(version.call_count, 1)
                f = Path(tmp) / "code"
                for i, expected in enumerate(("two", "three"), 2):
                    f.write_text("x" * i)
                    self.assertEqual(watch.kernel.WaitForSingleObject(watch.handle, 2000), 0)
                    self.assertEqual(watch.poll(i), expected)
                    self.assertEqual(watch.page, f"p{i}")
                self.assertEqual(watch.poll(64), "four")  # backstop for a missed signal
            finally:
                watch.close()
                watch.close()
            self.assertIsNone(watch.handle)

    def test_failed_native_notification_falls_back_to_polling(self):
        with patch.object(ctypes, "WinDLL", side_effect=OSError), \
                patch.object(server, "current_engine_version", side_effect=["a", "b"]), \
                patch.object(server, "page_version", return_value="page"):
            watch = server.CodeWatch(Path("."))
            self.assertEqual(watch.poll(0), "a")
            self.assertEqual(watch.poll(1), "b")

    def test_event_query_closes_handles_and_fails_open_to_full_reader(self):
        api = Mock()
        api.EvtQuery.return_value = 11
        api.EvtNext.return_value = False
        with patch.object(ctypes, "WinDLL", return_value=api), patch.object(ctypes, "get_last_error") as last:
            last.return_value = 259
            with patch.object(server.subprocess, "run", side_effect=AssertionError):
                self.assertEqual(server.audio_crashes(time.time()), [])
            self.assertEqual(api.EvtClose.call_args.args[0].value, 11)
            last.return_value = 1460
            self.assertTrue(server.has_application_errors("*"))

            def read(_query, _limit, event, _timeout, _flags, n):
                event._obj.value, n._obj.value = 12, 1
                return True

            api.EvtNext.side_effect = read
            self.assertTrue(server.has_application_errors("*"))
            self.assertEqual([c.args[0].value for c in api.EvtClose.call_args_list], [11, 11, 12, 11])
            api.EvtQuery.return_value = 0
            self.assertTrue(server.has_application_errors("*"))

    def test_blocked_monitor_pipe_coalesces_and_leaves_lock_available(self):
        m = server.Monitor({})
        m.proc = proc = Mock()
        proc.poll.return_value = None
        blocked, drain, sent = threading.Event(), threading.Event(), threading.Event()
        calls = []

        def write(command):
            calls.append(command)
            if len(calls) == 1:
                blocked.set()
                drain.wait(3)
            if command == "v 1.350\n":
                sent.set()

        proc.stdin.write.side_effect = write
        try:
            m.set_volume(.25)
            self.assertTrue(blocked.wait(1))
            worker = m.controls.thread
            for i in range(300):
                m.set_volume(i / 300)
            m.set_volume(1.35)
            self.assertTrue(m.lock.acquire(timeout=.1))
            m.lock.release()
            self.assertEqual(calls, ["v 0.250\n"])
            drain.set()
            self.assertTrue(sent.wait(1))
            proc.poll.side_effect = [None, 0]
            m.shutdown()
            worker.join(1)
            self.assertFalse(worker.is_alive())
            self.assertEqual(calls, ["v 0.250\n", "v 1.350\n", "q\n"])
            self.assertIsNone(m.controls)
        finally:
            drain.set()
            if m.controls:
                m.controls.post(None)

    def test_role_refresh_avoids_process_but_handles_unknown_endpoint_and_fallback(self):
        m = server.Monitor({})
        m.outputs = [dict(id="a", default=True, comms=False), dict(id="b", default=False, comms=True)]
        m.enumerated_at = time.monotonic()
        with patch.object(mic_watch, "default_outputs", side_effect=[("b", "a"), ("b", "a"), ("c", "a"), OSError]), \
                patch.object(server.subprocess, "run", return_value=Mock(stdout='[{"id":"c","default":true}]')) as run:
            for _ in range(2):
                m.listing.acquire()
                m._list(True)
                self.assertTrue(m.outputs[1]["default"])
                self.assertTrue(m.outputs[0]["comms"])
            run.assert_not_called()
            self.assertEqual(m.output_generation, 1)
            for _ in range(2):
                m.listing.acquire()
                m._list(True)
            self.assertEqual(run.call_count, 2)
            self.assertEqual(m.outputs, [{"id": "c", "default": True}])
            self.assertFalse(m.listing.locked())

    def test_voice_estimate_is_reused_until_new_speech(self):
        level = mic_watch.VoiceLevel()
        level.speech.extend([(1., -25.)] * mic_watch.NEEDED)
        first = level.estimate()
        with patch("builtins.sorted", side_effect=AssertionError):
            level.feed(0., 2.)
            self.assertEqual(level.estimate(), first)
        level.floor = -80.
        level.flags.extend([True] * 8)
        level.feed(.9, 3.)
        self.assertNotEqual(level.estimate(), first)

    def test_large_damaged_history_cannot_prevent_launch(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "voice-history.json"
            for body in ("[" * 2000 + "]" * 2000,
                         '{"points":[],"events":[{"t":' + "1" * 4000 + '}]}'):
                path.write_text(body)
                self.assertEqual(mic_watch.History(path).points, [])

    def test_chunk_cache_retains_recent_effects_and_caps_encoded_bytes(self):
        lib = chain.Library()
        lib.MAX_CHUNKS, lib.MAX_CHUNK_BYTES = 2, 8
        lib.plugins["fake"] = {"params": [{"name": "a", "index": 0}, {"name": "b", "index": 1}]}
        host = lib.hosts["fake"] = Mock()
        host.chunk.side_effect = [b"one", b"two", b"tri", b"two", b"oversized"]
        first = lib.chunk("fake", {"a": 1, "b": 2})
        lib.chunk("fake", {"a": 2, "b": 2})
        self.assertEqual(first, lib.chunk("fake", {"b": 2, "a": 1}))
        lib.chunk("fake", {"a": 3, "b": 2})
        self.assertEqual(first, lib.chunk("fake", {"a": 1, "b": 2}))
        lib.chunk("fake", {"a": 2, "b": 2})
        self.assertEqual(host.chunk.call_count, 4)
        lib.chunk("fake", {"a": 4, "b": 2})
        self.assertEqual((len(lib.chunk_cache), lib.chunk_bytes), (2, 8))


@contextmanager
def loopback():
    with isolated() as (engine, _, _), server.Server(("127.0.0.1", 0), server.Handler) as httpd:
        host, port = httpd.server_address
        with patch.object(server, "ALLOWED_HOSTS", {f"{host}:{port}"}):
            thread = threading.Thread(target=httpd.serve_forever, args=(.02,), daemon=True)
            thread.start()
            try:
                yield engine, httpd
            finally:
                httpd.shutdown()
                thread.join(2)


class Requests(unittest.TestCase):
    def test_native_heartbeats_skip_web_file_scans_and_keep_legacy_shape(self):
        with isolated() as (e, _, _):
            e.snapshot()
            probe = Probe()
            legacy = probe.get("/api/ping")
            with patch.object(server, "page_version", side_effect=AssertionError):
                tray = probe.get("/api/ping?client=tray")
                with patch.object(e, "preset_status", side_effect=AssertionError):
                    desktop = probe.get("/api/ping?window=1&client=desktop")
            studio = probe.get("/api/ping?window=1&client=studio")
            self.assertEqual(set(legacy) - set(tray), {"page"})
            self.assertEqual(set(legacy) - set(studio), {"voicePreset", "voicePresets"})
            self.assertEqual(set(studio) - set(desktop), {"page", "switchId"})
            self.assertEqual(studio["switchId"], e.snapshot()["switchId"])
            self.assertNotIn("switchId", legacy)
            self.assertEqual(tray["voicePresets"], legacy["voicePresets"])
            self.assertEqual(studio["revision"], desktop["revision"])

    def test_reuse_one_tcp_connection_for_polling_and_edits(self):
        with loopback() as (a, httpd), patch.object(httpd, "process_request", wraps=httpd.process_request) as serve:
            with closing(http.client.HTTPConnection(*httpd.server_address, timeout=3)) as client:
                for i in range(30):
                    if i == 12:
                        client.request("POST", "/api/mixer", '{"micMute":true}', {"X-Mic-Control": "1"})
                    else:
                        client.request("GET", "/api/ping?client=tray")
                    response = client.getresponse()
                    self.assertEqual(response.status, 200)
                    self.assertFalse(response.will_close)
                    data = json.loads(response.read())
                    if i != 12:
                        self.assertIs(data["muted"], i > 12)
            self.assertTrue(a.current["mute"])
            self.assertEqual(serve.call_count, 1)

    def test_reject_incomplete_or_ambiguous_body_before_any_action(self):
        with loopback() as (a, httpd):
            host, port = httpd.server_address
            for headers in ("Content-Length: 5", "Content-Length: 2\r\nContent-Length: 2",
                            "Transfer-Encoding: chunked", "Content-Length: -2"):
                with socket.create_connection((host, port), timeout=3) as client:
                    client.sendall((f"POST /api/quit HTTP/1.1\r\nHost: {host}:{port}\r\n"
                                    f"X-Mic-Control: 1\r\n{headers}\r\n\r\n{{}}").encode())
                    client.shutdown(socket.SHUT_WR)
                    self.assertIn(b" 400 ", client.recv(1024))
                self.assertFalse(a.quit_requested)

    def test_first_device_list_never_holds_the_mixer_lock(self):
        with isolated() as (a, _, _):
            def check():
                self.assertFalse(a.lock.locked())
                return []
            with patch.object(a.monitor, "list_outputs", side_effect=check):
                self.assertIn("current", Probe().get("/api/state"))


if __name__ == "__main__":
    unittest.main()
