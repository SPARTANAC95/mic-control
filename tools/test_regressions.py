"""Offline regression suite. Uses temporary settings/configs; never changes the live mic.

Run: python -m unittest discover -s tools -p test_regressions.py -v
"""
import copy
import http.client
import json
import math
import random
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import chain
import server
from vsthost import Plugin


class SettingsTests(unittest.TestCase):
    def setUp(self):
        self.lib = chain.Library()

    def test_configured_capture_device_precedes_unconfigured_interface(self):
        configured = dict(id='usb', name='USB Mic', adapter='Generic', apo=True)
        other = dict(id='interface', name='Analogue', adapter='Focusrite', apo=False)
        with patch.object(server, 'endpoints', return_value=[other, configured]):
            self.assertEqual(server.capture_devices(), [configured, other])

    def test_duplicate_effect_ids_terminate_and_stay_unique(self):
        # Previously x -> x-2 -> x-2 looped forever when these ids were supplied.
        slots = [{"uid": uid, "plugin": "supermassive"} for uid in ("x", "x-2", "x", "x", "x-1")]
        result = chain.sanitize_rack(slots, self.lib)
        self.assertEqual(len(result), 5)
        self.assertEqual(len({s['uid'] for s in result}), 5)

    def test_plugin_positions_keep_precision(self):
        slot = {"plugin": "supermassive", "values": {"Mix": 0.123456}}
        self.assertEqual(chain.sanitize_rack([slot], self.lib)[0]['values']['Mix'], 0.123456)

    def test_malformed_legacy_settings_recover(self):
        for version in (None, 'junk', [], {}, True, 1, 2):
            with self.subTest(version=version):
                result = chain.sanitize({'version': version, 'rack': 'bad', 'denoise': {'strength': []},
                    'reverb': {'on': True, 'mix': 'bad', 'decay': None},
                    'delay': {'on': True, 'feedback': {}}, 'guitar': {'rack': None}}, self.lib)
                self.assertEqual(result['version'], 2)
                json.dumps(result, allow_nan=False)

    def test_nonfinite_numbers_never_change_gain_or_volume(self):
        for v in (math.inf, -math.inf, math.nan, True, 'junk', {}, 10 ** 400):
            with self.subTest(value=str(v)[:20]):
                self.assertEqual(chain.sanitize({'gain': v}, self.lib)['gain'], 0)
        for v in (math.inf, -math.inf, math.nan, True, 'junk', 10 ** 400):
            self.assertEqual(server.clamp_volume(v, .25), .25)

    def test_latency_excludes_unavailable_and_disabled_effects(self):
        settings = chain.sanitize({'denoise': {'on': True}, 'comp': {'on': True}}, self.lib)
        self.lib.files = set()
        self.assertEqual(chain.chain_latency_ms(settings, self.lib), 0)
        self.lib.files = {p['file'] for p in self.lib.plugins.values()}
        self.lib.disabled = set(self.lib.plugins)
        self.assertEqual(chain.chain_latency_ms(settings, self.lib), 0)
        self.lib.disabled.clear()
        settings['enabled'] = False
        self.assertEqual(chain.chain_latency_ms(settings, self.lib), 0)

    def test_rnnoise_latency_only_at_48khz(self):
        self.lib.plugins['rnnoise']['latency'] = 480
        settings = chain.sanitize({'denoise': {'on': True}, 'limiter': {'on': False}}, self.lib)
        self.lib.files = {self.lib.plugins['rnnoise']['file']}
        self.assertGreater(chain.chain_latency_ms(settings, self.lib, 48000), 0)
        self.assertEqual(chain.chain_latency_ms(settings, self.lib, 44100), 0)

    def test_nested_garbage_is_safe_and_idempotent(self):
        rng = random.Random(45)
        junk = [None, [], {}, 'bad', True, math.inf, 1e308, 0]
        for _ in range(250):
            raw = {key: rng.choice(junk) for key in chain.DEFAULTS}
            clean = chain.sanitize(raw, self.lib)
            self.assertEqual(chain.sanitize(clean, self.lib), clean)
            json.dumps(clean, allow_nan=False)

    def test_mono_plugin_output_is_copied_to_both_channels(self):
        plugin = Plugin.__new__(Plugin)
        plugin.ins, plugin.outs, plugin.block, plugin.eff = 1, 1, 2, None
        def process(effect, inputs, outputs, count):
            for i in range(count):
                outputs[0][i] = inputs[0][i]
        plugin._proc = process
        left, right = plugin.run([.25, .5, .75], [0, 0, 0])
        self.assertEqual(left, [.25, .5, .75])
        self.assertEqual(right, left)

    def test_mismatched_audio_channels_are_rejected(self):
        with self.assertRaises(ValueError):
            Plugin.__new__(Plugin).run([0, 0], [0])


class EngineTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='miccontrol-regression-')
        self.root = Path(self.temp.name)
        self.cfg = self.root / 'apo'
        self.cfg.mkdir()
        self.patches = [patch.object(server, 'STATE_FILE', self.root / 'settings.json'),
            patch.object(server, 'LOG_FILE', self.root / 'test.log'),
            patch.object(server, 'apo_paths', return_value=(None, self.cfg)),
            patch.object(server, 'capture_devices', return_value=[]),
            patch.object(server, 'playback_devices', return_value=[]),
            patch.object(server.Monitor, 'list_outputs', return_value=[]),
            patch.object(server, 'autostart_enabled', return_value=False)]
        for p in self.patches:
            p.start()
        self.engine = None

    def tearDown(self):
        if self.engine and self.engine.flush_timer:
            self.engine.flush_timer.cancel()
        for p in reversed(self.patches):
            p.stop()
        self.temp.cleanup()

    def make_engine(self, data=None):
        if data is not None:
            server.STATE_FILE.write_text(json.dumps(data), encoding='utf-8')
        self.engine = server.MicControl()
        # Config generation is exercised, without loading third-party native plugins.
        self.engine.lib.files = set()
        return self.engine

    def test_corrupt_preset_containers_do_not_prevent_startup(self):
        engine = self.make_engine({'presets': ['bad'], 'guitarPresets': 'bad',
            'device': {}, 'deviceInfo': {'id': {}, 'name': 4}})
        self.assertEqual(engine.presets, {})
        self.assertEqual(engine.guitar_presets, {})
        self.assertIsNone(engine.device_info)
        engine.startup()

    def test_guitar_is_opt_in_and_stays_off_across_restarts_and_stale_previews(self):
        engine = self.make_engine()
        self.assertEqual(engine.current['route'], 'in1')
        self.assertFalse(engine.current['guitar']['on'])
        engine.handle('/api/mixer', {'guitarOn': True})
        engine.current['guitar']['level'] = -12
        engine.handle('/api/apply', {})
        stale = copy.deepcopy(engine.current)
        self.assertIn('Channel: R', engine.mic_file.read_text())
        engine.handle('/api/mixer', {'guitarOn': False})
        engine.handle('/api/preview', {'settings': stale})
        self.assertEqual(engine.current['route'], 'in1')
        self.assertNotIn('Channel: R', engine.mic_file.read_text())
        saved = self.make_engine().current
        self.assertEqual(saved['route'], 'in1')
        self.assertFalse(saved['guitar']['on'])
        self.assertEqual(saved['guitar']['level'], -12)

    def test_corrupt_json_is_preserved(self):
        server.STATE_FILE.write_text('{broken', encoding='utf-8')
        engine = self.make_engine()
        self.assertEqual(len(list(self.root.glob('settings.broken-*.json'))), 1)
        expected = copy.deepcopy(chain.DEFAULTS)
        expected['mute'] = expected['guitar']['mute'] = True
        self.assertEqual(engine.current, expected)

    def test_apply_failure_keeps_previous_saved_state(self):
        engine = self.make_engine()
        previous = copy.deepcopy(engine.applied)
        engine.current['gain'] = 5
        with patch.object(engine, 'save', side_effect=OSError('disk full')):
            with self.assertRaises(OSError):
                engine.handle('/api/apply', {})
        self.assertEqual(engine.applied, previous)
        self.assertEqual(engine.current['gain'], 5)

    def test_failed_presets_do_not_leak_into_the_next_save(self):
        engine = self.make_engine({'presets': {'Voice': {'gain': 2}}, 'guitarPresets': {'Lead': {'bass': 2}}})
        before = copy.deepcopy(engine.export())
        with patch.object(engine, 'save', side_effect=OSError('disk full')):
            for kind, name in [('mic', 'Voice'), ('guitar', 'Lead')]:
                for action, args in [('save', {'settings': {'gain': 7}}), ('save', {'name': 'New', 'settings': {}}),
                                     ('rename', {'to': 'New'}), ('delete', {})]:
                    with self.subTest(kind=kind, action=action), self.assertRaises(OSError):
                        engine.handle('/api/presets/' + action, {'kind': kind, 'name': name, **args})
                    self.assertEqual(engine.presets, before['presets'])
                    self.assertEqual(engine.guitar_presets, before['guitarPresets'])
        engine.save()
        self.assertEqual(json.loads(server.STATE_FILE.read_text())['presets'], before['presets'])

    def test_failed_restore_leaves_the_previous_preview_on_disk(self):
        engine = self.make_engine()
        engine.current['gain'] = 4
        engine.write_mic(now=True)
        before = engine.mic_file.read_bytes()
        data = {'applied': {'gain': 7}, 'presets': {'New': {'gain': 6}}}
        with patch.object(engine, 'save', side_effect=OSError('disk full')), self.assertRaises(OSError):
            engine.handle('/api/restore', {'data': data})
        self.assertEqual(engine.current['gain'], 4)
        self.assertEqual(engine.presets, {})
        self.assertEqual(engine.mic_file.read_bytes(), before)
        with patch.object(server, 'write_atomic', side_effect=OSError('read only')), self.assertRaises(ValueError):
            engine.handle('/api/restore', {'data': data})
        self.assertEqual(engine.current['gain'], 4)
        self.assertEqual(engine.presets, {})

    def test_failed_mute_cannot_claim_the_microphone_is_muted(self):
        engine = self.make_engine()
        engine.write_mic(now=True)
        with patch.object(server, 'write_atomic', side_effect=OSError('read only')), self.assertRaises(ValueError):
            engine.handle('/api/mixer', {'micMute': True})
        self.assertFalse(engine.current['mute'])
        self.assertFalse(engine.applied['mute'])
        self.assertNotIn('Copy: L=0.0', engine.mic_file.read_text())

    def test_live_mutes_are_not_silently_reversed_by_a_disk_error(self):
        engine = self.make_engine()
        with patch.object(engine, 'save', side_effect=OSError('disk full')), self.assertRaisesRegex(ValueError, 'live'):
            engine.handle('/api/mixer', {'micMute': True})
        self.assertIn('Copy: L=0.0', engine.mic_file.read_text())
        self.assertTrue(engine.current['mute'])
        with self.assertRaises(ValueError):
            engine.handle('/api/mixer', {'micMute': None})
        self.assertTrue(engine.current['mute'])
        engine.handle('/api/mixer', {'guitarOn': True, 'guitarMute': True})
        before = engine.mic_file.read_bytes()
        with patch.object(engine, 'save', side_effect=OSError('disk full')), self.assertRaises(OSError):
            engine.handle('/api/mixer', {'micMute': False, 'guitarMute': False})
        self.assertTrue(engine.current['mute'])
        self.assertTrue(engine.current['guitar']['mute'])
        self.assertTrue(engine.applied['mute'])
        self.assertTrue(engine.applied['guitar']['mute'])
        self.assertEqual(engine.mic_file.read_bytes(), before)

    def test_failed_monitor_save_does_not_start_or_reroute_monitoring(self):
        engine = self.make_engine()
        before = engine.monitor.settings()
        with patch.object(engine, 'save', side_effect=OSError('full')), patch.object(engine.monitor, 'sync') as sync:
            with self.assertRaises(OSError):
                engine.handle('/api/monitor', {'output': 'other', 'volume': 0.3, 'mode': 'exclusive', 'on': True})
            self.assertEqual(engine.monitor.settings(), before)
            self.assertFalse(engine.monitor.on)
            sync.assert_not_called()

    def test_guitar_latency_uses_the_selected_mic_rate_on_preview_and_snapshot(self):
        device = {'id': 'a', 'name': 'Desk', 'adapter': 'USB', 'rate': 96000, 'channels': 2, 'apo': False}
        with patch.object(server, 'capture_devices', return_value=[device]):
            engine = self.make_engine()
        with patch.object(chain, 'guitar_latency_ms', return_value=3.2) as latency:
            engine.snapshot()
            engine.handle('/api/preview', {'settings': engine.current})
            self.assertEqual([args[0][2] for args in latency.call_args_list], [96000, 96000])

    def test_failed_hotkey_and_level_saves_keep_old_values(self):
        engine = self.make_engine({'muteHotkey': 'ctrl+m'})
        engine.hotkey_ok = True
        with patch.object(engine, 'save', side_effect=OSError('full')):
            with self.assertRaises(OSError):
                engine.handle('/api/hotkey', {'mute': 'ctrl+alt+m'})
            with self.assertRaises(OSError):
                engine.handle('/api/level', {'speech': -20, 'noise': -60, 'peak': -5, 'gain': 4})
        self.assertIsNone(engine.level)
        self.assertEqual(engine.mute_hotkey, 'ctrl+m')
        self.assertTrue(engine.hotkey_ok)

    def test_failed_device_change_restores_the_old_route(self):
        first = {'id': 'a', 'name': 'Desk', 'adapter': 'USB', 'rate': 48000, 'channels': 2, 'apo': False}
        second = dict(first, id='b', name='Headset')
        with patch.object(server, 'capture_devices', return_value=[first, second]):
            engine = self.make_engine()
            engine.write_mic(now=True)
            with patch.object(engine, 'save', side_effect=OSError('disk full')), self.assertRaises(OSError):
                engine.handle('/api/device', {'id': 'b'})
            self.assertEqual(engine.device_id, 'a')
            self.assertEqual(engine.device_info['name'], 'Desk')
            self.assertIn('Device: USB Desk', engine.mic_file.read_text())

    def test_failed_disconnect_and_reconnect_keep_the_prior_link(self):
        engine = self.make_engine()
        engine.hook()
        with patch.object(engine, 'unhook', side_effect=OSError('read only')), self.assertRaises(OSError):
            engine.handle('/api/detach', {})
        self.assertFalse(engine.detached)
        self.assertTrue(engine.is_hooked())
        with patch.object(engine, 'save', side_effect=OSError('disk full')), self.assertRaises(OSError):
            engine.handle('/api/detach', {})
        self.assertFalse(engine.detached)
        self.assertTrue(engine.is_hooked())
        engine.handle('/api/detach', {})
        with patch.object(engine, 'install_plugins', side_effect=OSError('read only')), self.assertRaises(OSError):
            engine.handle('/api/hook', {})
        self.assertTrue(engine.detached)
        self.assertFalse(engine.is_hooked())

    def test_unavailable_sound_config_cannot_claim_a_live_pause(self):
        engine = self.make_engine({'soundMode': 'night'})
        with patch.object(server, 'write_atomic', side_effect=OSError('locked')), self.assertRaises(ValueError):
            engine.handle('/api/player/listen', {'on': True, 'session': 'a'})
        self.assertFalse(engine.held)

    def test_delayed_preview_error_recovers_without_another_slider_move(self):
        engine = self.make_engine()
        engine.hook()
        engine.write_mic(now=True)
        engine.write_sound()
        engine.current['gain'] = 9
        with patch.object(server, 'write_atomic', side_effect=OSError('busy')):
            engine._flush()
        self.assertIn('busy', engine.error)
        engine.heal()
        self.assertIsNone(engine.error)
        self.assertIn('Preamp: 9', engine.mic_file.read_text())

    def test_sound_failure_is_independent_of_mic_state(self):
        engine = self.make_engine({'features': {'sound': True}})
        engine.write_sound()
        before = engine.sound_file.read_bytes()
        with patch.object(server, 'write_atomic', side_effect=OSError('locked')), self.assertRaises(ValueError):
            engine.handle('/api/sound', {'mode': 'movie'})
        self.assertEqual(engine.sound, 'off')
        self.assertEqual(engine.sound_file.read_bytes(), before)
        engine.handle('/api/apply', {})
        self.assertIn('locked', engine.error)
        engine.handle('/api/sound', {'mode': 'night'})
        self.assertIsNone(engine.error)
        self.assertIn('Mode: Night', engine.sound_file.read_text())
        with patch.object(engine, 'save', side_effect=OSError('disk full')), self.assertRaises(OSError):
            engine.handle('/api/sound', {'mode': 'game'})
        self.assertEqual(engine.sound, 'night')
        self.assertIn('Mode: Night', engine.sound_file.read_text())

    def test_quitting_with_a_player_open_restores_the_live_sound_mode(self):
        engine = self.make_engine({'soundMode': 'music'})
        engine.handle('/api/player/listen', {'on': True})
        self.assertIn('Mode: Off', engine.sound_file.read_text())
        engine.finalize()
        self.assertFalse(engine.held)
        self.assertIn('Mode: Music', engine.sound_file.read_text())

    def test_each_player_holds_the_mode_until_it_stops_or_expires(self):
        engine = self.make_engine({'soundMode': 'voice'})
        path = '/api/player/listen'
        with patch.object(server.time, 'monotonic', return_value=50) as now:
            engine.handle(path, {'session': 'a', 'on': True})
            engine.handle(path, {'session': 'b', 'on': True})
            self.assertTrue(engine.handle(path, {'session': 'a', 'on': False})['held'])
            now.return_value += server.PLAYER_HOLD + 1
            engine.check_hold()
            self.assertFalse(engine.held)
            self.assertIn('Mode: Voice', engine.sound_file.read_text())

    def test_auto_level_bypass_expires_and_respects_manual_switches(self):
        for previous, manual in [(False, None), (True, None), (False, True)]:
            engine = self.make_engine()
            with patch.object(server.time, 'monotonic', return_value=50) as now:
                engine.handle('/api/bypass', {'on': previous})
                engine.handle('/api/bypass', {'on': True, 'autoLevel': True})
                self.assertTrue(engine.bypass)
                if manual is not None:
                    engine.handle('/api/bypass', {'on': manual})
                now.return_value += 21
                engine.check_hold()
                self.assertEqual(engine.bypass, previous if manual is None else manual)
                self.assertEqual(engine.mic_file.read_text(), chain.render(engine.current, engine.lib,
                                 server.device_pattern(None), engine.plugin_dir, engine.bypass))

    def test_config_failure_prevents_apply(self):
        engine = self.make_engine()
        engine.current['gain'] = 5
        with patch.object(server, 'write_atomic', side_effect=OSError('access denied')):
            with self.assertRaises(ValueError):
                engine.handle('/api/apply', {})
        self.assertEqual(engine.applied['gain'], 0)

    def test_apply_persist_revert_and_mute(self):
        engine = self.make_engine()
        s = copy.deepcopy(engine.current)
        s['gain'] = 4
        engine.handle('/api/preview', {'settings': s})
        engine.handle('/api/apply', {})
        self.assertEqual(json.loads(server.STATE_FILE.read_text())['applied']['gain'], 4)
        s['gain'] = 7
        engine.handle('/api/preview', {'settings': s})
        engine.handle('/api/mixer', {'micMute': True})
        engine.handle('/api/preview', {'settings': s})
        self.assertTrue(engine.current['mute'])
        engine.handle('/api/revert', {})
        self.assertEqual(engine.current['gain'], 4)
        self.assertTrue(engine.current['mute'])

    def test_tray_mic_status_tracks_hardware_and_hook_without_an_open_window(self):
        dev = dict(id="usb", name="Mic", adapter="Example", rate=48000, channels=2, apo=True, apoKey="fake")
        with patch.object(server, "capture_devices", return_value=[dev]) as capture, \
                patch.object(server, "key_mtime", return_value=None) as changed, \
                patch.object(server, "boot_time", return_value=10):
            engine = self.make_engine()
            engine.startup()
            self.assertIsNone(engine.last_window)
            self.assertTrue(engine.ping()["micConnected"])
            self.assertTrue(engine.handle("/api/bypass", {"on": True})["apo"]["micConnected"])
            engine.sound_error = "unrelated output error"
            self.assertTrue(engine.ping()["micConnected"])
            engine.mic_error = "locked"
            self.assertFalse(engine.ping()["micConnected"])
            engine.mic_error = engine.sound_error = None
            for devices, timestamp, expected in [([], None, False), ([dict(dev, apo=False)], None, False),
                                                 ([dev], 11, False), ([dev], 5, True)]:
                capture.return_value, changed.return_value = devices, timestamp
                engine.poll_devices(server.time.monotonic(), True)
                self.assertIs(engine.ping()["micConnected"], expected)
            engine.mic_file.write_text("truncated")
            self.assertFalse(engine.snapshot()["apo"]["micConnected"])
            engine.heal()
            self.assertTrue(engine.ping()["micConnected"])
            engine.handle("/api/detach", {})
            self.assertFalse(engine.ping()["micConnected"])
            engine.handle("/api/hook", {})
            self.assertTrue(engine.ping()["micConnected"])

    def test_quit_after_fast_slider_return_cannot_leave_previous_preview(self):
        engine = self.make_engine()
        engine.handle("/api/preview", {"settings": dict(engine.applied, gain=7)})
        with patch.object(server, "RELOAD_GAP", 60):
            engine.handle("/api/preview", {"settings": engine.applied})
            self.assertEqual(engine.current, engine.applied)
            self.assertIn("Preamp: 7", engine.mic_file.read_text())
            engine.finalize()
            self.assertIn("Preamp: 0", engine.mic_file.read_text())
            self.assertIsNone(engine.flush_timer)

    def test_edited_managed_files_and_wrong_stages_are_repaired(self):
        engine = self.make_engine({"applied": {"mute": True}})
        with patch.object(server, "RELOAD_GAP", 0):
            engine.startup()
            cfg = self.cfg / "config.txt"
            files = [engine.mic_file, engine.sound_file, cfg]
            original = [f.read_bytes() for f in files]
            engine.mic_file.write_text("No mute")
            engine.sound_file.write_bytes(b"\xff")
            cfg.write_text(cfg.read_text().replace("Stage: capture", "Stage: post-mix"))
            self.assertFalse(engine.is_hooked())
            engine.heal()
            self.assertEqual(original, [f.read_bytes() for f in files])
            with patch.object(server, "write_atomic") as write:
                engine.heal()
                write.assert_not_called()

    def test_monitor_pauses_when_selected_headphones_disappear(self):
        monitor = self.make_engine().monitor
        monitor.on = True
        monitor.output = "headphones"
        speakers = {"id": "speakers", "default": True}
        headphones = {"id": "headphones"}
        with patch.object(server, "MONITOR_EXE", Path(__file__)), \
                patch.object(monitor, "list_outputs", return_value=[speakers]) as outputs, \
                patch.object(monitor, "_start") as launch:
            monitor.sync("mic")
            launch.assert_not_called()
            self.assertIn("paused", monitor.error)
            outputs.return_value = [speakers, headphones]
            monitor.sync("mic")
            self.assertEqual(launch.call_args.args[0][1:], ("headphones", True))
            monitor.output = "default"
            monitor.sync("mic")
            self.assertEqual(launch.call_args.args[0][1:], ("speakers", False))

    def test_monitor_invalid_requests_cannot_start_or_redirect_audio(self):
        engine = self.make_engine()
        for body in ({"on": "false"}, {"output": []}, {"mode": "exclusiv"}, {"output": None}):
            with self.assertRaises(ValueError):
                engine.handle("/api/monitor", body)
        self.assertFalse(engine.monitor.on)
        self.assertEqual(engine.monitor.mode, "auto")
        self.assertEqual(engine.monitor.output, "default")

    def test_ping_does_not_advertise_an_unconfirmed_mute(self):
        engine = self.make_engine()
        engine.write_mic(now=True)

        def refuse(*args, **kwargs):
            self.assertFalse(engine.ping()["muted"])
            raise OSError("locked")

        with patch.object(server, "write_atomic", side_effect=refuse), self.assertRaises(ValueError):
            engine.handle("/api/mixer", {"micMute": True})
        self.assertFalse(engine.ping()["muted"])

    def test_stale_preview_reports_the_live_mixer_switches(self):
        engine = self.make_engine()
        stale = copy.deepcopy(engine.current)
        engine.handle("/api/mixer", {"micMute": True, "guitarOn": True, "guitarMute": True})
        reply = engine.handle("/api/preview", {"settings": stale})
        for key in ("muted", "guitarOn", "guitarMute", "micConnected"):
            self.assertEqual(reply[key], engine.ping()[key])
        self.assertTrue(reply["muted"] and reply["guitarOn"] and reply["guitarMute"])

    def test_fixed_inserts_are_actually_disabled_after_crash(self):
        engine = self.make_engine({"applied": {"route": "guitar", "gate": {"on": True}}})
        engine.lib.files = {chain.GATE_DLL, chain.COMP_DLL}
        engine.write_mic(now=True)
        self.assertIn(chain.GATE_DLL, engine.last_text)
        self.assertIn(chain.COMP_DLL, engine.last_text)
        engine.check_crashes([(server.time.time(), filename.upper()) for filename in engine.lib.files])
        self.assertNotIn(chain.GATE_DLL, engine.last_text)
        self.assertNotIn(chain.COMP_DLL, engine.last_text)
        self.assertEqual({c["name"] for c in engine.snapshot()["crashGuard"]}, {"ReaGate", "ReaComp"})
        reloaded = self.make_engine()
        self.assertEqual(reloaded.lib.disabled, {"reagate", "reacomp"})
        self.assertIsNone(chain.sound_source(reloaded.lib, "reacomp"))
        reloaded.lib.files.add(chain.COMP_DLL)
        self.assertEqual(chain.sound_source(reloaded.lib, "reacomp"), chain.COMP_DLL)

    def test_failed_crash_guard_reset_keeps_plugin_disabled(self):
        engine = self.make_engine({"crashGuard": {"nova": "today"}})
        with patch.object(engine, "save", side_effect=OSError("locked")), self.assertRaises(OSError):
            engine.handle("/api/crash-guard/clear", {"id": "nova"})
        self.assertIn("nova", engine.lib.disabled)
        self.assertIn("nova", engine.crashed)

    def test_invalid_requests_do_not_reset_settings(self):
        engine = self.make_engine()
        engine.current['gain'] = 3
        for path, body in [('/api/preview', {}), ('/api/preview', {'settings': []}),
                           ('/api/device', {'id': 'missing'}), ('/api/presets/save', {'name': 'Empty'})]:
            with self.assertRaises(ValueError):
                engine.handle(path, body)
            self.assertEqual(engine.current['gain'], 3)

    def test_missing_plugins_and_bypass_are_reported(self):
        engine = self.make_engine()
        engine.bypass = True
        s = engine.snapshot()
        self.assertEqual(s['latency'], 0)
        self.assertEqual(s['guitarLatency'], 0)
        self.assertIn(chain.GATE_DLL, s['apo']['missingPlugins'])

    def test_hook_preserves_user_config_and_is_idempotent(self):
        engine = self.make_engine()
        cfg = self.cfg / 'config.txt'
        original = 'Device: all\nPreamp: -3 dB\n'
        cfg.write_text(original)
        engine.hook()
        first = cfg.read_text()
        engine.hook()
        self.assertEqual(first, cfg.read_text())
        self.assertIn(original, first)
        self.assertEqual((self.cfg / 'config.txt.before-mic-control').read_text(), original)

    def test_http_validation(self):
        engine = self.make_engine()
        httpd = server.ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        port = httpd.server_address[1]
        with patch.object(server, 'app', engine), patch.object(server, 'ALLOWED_HOSTS', {f'127.0.0.1:{port}'}):
            worker = threading.Thread(target=httpd.serve_forever, daemon=True)
            worker.start()
            try:
                for body, headers, expected in [('[]', {'X-Mic-Control': '1'}, 400),
                    ('{}', {}, 403), ('{', {'X-Mic-Control': '1'}, 400),
                    ('{}', {'X-Mic-Control': '1', 'Origin': 'https://example.com'}, 403)]:
                    client = http.client.HTTPConnection('127.0.0.1', port, timeout=3)
                    client.request('POST', '/api/preview', body, headers)
                    response = client.getresponse()
                    self.assertEqual(response.status, expected)
                    response.read(); client.close()
            finally:
                httpd.shutdown(); worker.join(); httpd.server_close()


class HardeningTests(unittest.TestCase):
    """What keeps the engine alive and the settings safe when things go wrong around it."""
    setUp, tearDown, make_engine = EngineTests.setUp, EngineTests.tearDown, EngineTests.make_engine

    def test_damaged_settings_fall_back_to_the_last_good_copy(self):
        self.make_engine({'presets': {'Mine': {'gain': 3}}, 'applied': {'gain': 5}})
        backup = server.STATE_FILE.with_name('settings.backup.json')
        self.assertTrue(backup.exists())
        self.assertEqual(backup.parent, self.root)  # never next to the real settings
        server.STATE_FILE.write_text('{"applied": {"gain"', encoding='utf-8')  # a write cut short
        engine = self.make_engine()
        self.assertIn('Mine', engine.presets)
        self.assertEqual(engine.applied['gain'], 5)
        self.assertIn('restored', engine.notice)
        self.assertEqual(len(list(self.root.glob('settings.broken-*.json'))), 1)
        engine.handle('/api/notice/clear', {})
        self.assertIsNone(engine.snapshot()['notice'])

    def test_settings_with_a_byte_order_mark_still_load(self):
        server.STATE_FILE.write_text(json.dumps({'applied': {'gain': 7}}), encoding='utf-8-sig')  # saved by Notepad
        self.assertEqual(self.make_engine().applied['gain'], 7)

    def test_latest_saved_sound_survives_damage_even_before_a_restart(self):
        engine = self.make_engine({'applied': {'gain': 1}})
        engine.current['gain'] = 8
        engine.handle('/api/apply', {})
        server.STATE_FILE.write_text('[' * 1200 + ']' * 1200)
        recovered = self.make_engine()
        self.assertEqual(recovered.applied['gain'], 8)
        self.assertIn('restored', recovered.notice)
        recovered.save()
        server.STATE_FILE.write_text('{}')
        self.assertEqual(self.make_engine().applied['gain'], 8)

    def test_invalid_mode_containers_cannot_stop_startup(self):
        for value in ([], {}, False, 5):
            self.assertEqual(self.make_engine({'soundMode': value}).sound, 'off')

    def test_an_unfinished_block_does_not_swallow_the_users_eq(self):
        engine = self.make_engine()
        path = self.cfg / 'config.txt'
        user = 'Device: all\nPreamp: -6 dB\n'
        path.write_text(f'{server.MARK_BEGIN}: mic chain >>>\n{user}')
        engine.hook()
        self.assertIn(user, path.read_text())
        engine.unhook()
        self.assertIn(user, path.read_text())
        path.write_text(f'# {server.INCLUDE_LINE}\n# {server.SOUND_INCLUDE_LINE}\n')
        self.assertFalse(engine.is_hooked())
        path.write_text(f'{server.MARK_BEGIN}: mic chain >>>\n{server.INCLUDE_LINE}\n{user}')
        engine.unhook()
        self.assertEqual(path.read_text(), user)

    def test_connect_and_disconnect_preserve_other_config_bytes(self):
        engine = self.make_engine()
        path = self.cfg / 'config.txt'
        original = b'\xef\xbb\xbf# Studio \x96 EQ\r\nInclude: Caf\xe9.txt\r\n'
        path.write_bytes(original)
        engine.hook()
        self.assertEqual((self.cfg / 'config.txt.before-mic-control').read_bytes(), original)
        engine.unhook()
        self.assertEqual(path.read_bytes(), original)
        unsupported = 'Preamp: -5 dB\n'.encode('utf-16')
        path.write_bytes(unsupported)
        with self.assertRaises(OSError):
            engine.hook()
        self.assertEqual(path.read_bytes(), unsupported)

    def test_write_atomic_leaves_no_temp_file_behind(self):
        target = self.root / 'file.txt'
        with patch.object(server.os, 'replace', side_effect=OSError('disk full')):
            with self.assertRaises(OSError):
                server.write_atomic(target, 'text')
        self.assertEqual(list(self.root.glob('*.tmp')), [])
        server.write_atomic(target, 'text')
        self.assertEqual(target.read_text(), 'text')

    def test_stale_temp_files_are_swept_but_other_files_are_left_alone(self):
        engine = self.make_engine()
        old, mine = self.cfg / 'config.txt.1234.tmp', self.cfg / 'notes.tmp'
        for f in (old, mine):
            f.write_text('x')
        server.os.utime(old, (1, 1))
        server.os.utime(mine, (1, 1))
        engine.sweep_temp_files()
        self.assertFalse(old.exists())
        self.assertTrue(mine.exists())

    def test_restore_adds_presets_and_loads_the_sound_as_a_preview(self):
        engine = self.make_engine()
        engine.handle('/api/mixer', {'micMute': True})
        before = copy.deepcopy(engine.applied)
        data = {'app': 'Mic Control', 'applied': {'gain': 9, 'mute': False, 'route': 'in2'},
                'presets': {'Kept': {'gain': 2}, 'Flat': {'gain': 99}, '': {}, 'Junk': 'bad'},
                'guitarPresets': {'Lead': {'bass': 4}}}
        result = engine.handle('/api/restore', {'data': data})
        self.assertEqual(result['restored'], 2)
        self.assertEqual(sorted(engine.presets), ['Kept'])
        self.assertEqual(engine.guitar_presets['Lead']['bass'], 4)
        self.assertEqual(engine.current['gain'], 9)
        self.assertEqual(engine.current['route'], 'in2')
        self.assertTrue(engine.current['mute'])          # a backup never unmutes
        self.assertEqual(engine.applied, before)         # nothing is final until Apply
        self.assertTrue(result['dirty'])

    def test_a_refused_restore_changes_nothing(self):
        engine = self.make_engine()
        engine.presets = {f'p{i}': chain.sanitize({}, engine.lib) for i in range(server.MAX_PRESETS)}
        before = (dict(engine.presets), copy.deepcopy(engine.current))
        for data in (None, [], {'presets': {}}, {'app': 'Other'},
                     {'app': 'Mic Control', 'presets': {'new one': {}, 'another': {}}, 'applied': {'gain': 9}}):
            with self.subTest(data=str(data)[:40]):
                with self.assertRaises(ValueError):
                    engine.handle('/api/restore', {'data': data})
                self.assertEqual((engine.presets, engine.current), before)

    def test_rename_keeps_the_sound_and_refuses_taken_names(self):
        engine = self.make_engine()
        engine.handle('/api/presets/save', {'name': 'One', 'settings': {'gain': 4}})
        engine.handle('/api/presets/save', {'name': 'Two', 'settings': {'gain': 5}})
        engine.handle('/api/presets/rename', {'name': 'One', 'to': '  Uno  '})
        self.assertEqual(engine.presets['Uno']['gain'], 4)
        self.assertNotIn('One', engine.presets)
        for to in ('Two', 'Flat', '', '   '):
            with self.assertRaises(ValueError):
                engine.handle('/api/presets/rename', {'name': 'Uno', 'to': to})
        with self.assertRaises(ValueError):
            engine.handle('/api/presets/rename', {'name': 'Gone', 'to': 'X'})
        self.assertEqual(sorted(json.loads(server.STATE_FILE.read_text())['presets']), ['Two', 'Uno'])

    def test_mute_shortcut_is_validated_and_normalised(self):
        for raw, want in (('Alt+Ctrl+M', 'ctrl+alt+m'), ('win+shift+f13', 'shift+win+f13'), ('ctrl + pause', 'ctrl+pause'),
                          ('m', None), ('shift+m', None), ('ctrl+alt', None), ('ctrl+a+b', None), ('ctrl+f25', None), (5, None)):
            self.assertEqual(server.clean_hotkey(raw), want, raw)
        engine = self.make_engine()
        self.assertEqual(engine.handle('/api/hotkey', {'mute': 'Alt+Ctrl+M'})['hotkeys']['mute'], 'ctrl+alt+m')
        for bad in ('m', 'ctrl+alt+3'):  # the soundboard owns Ctrl+Alt+digits
            with self.assertRaises(ValueError):
                engine.handle('/api/hotkey', {'mute': bad})
        engine.handle('/api/hotkey/status', {'combo': 'ctrl+alt+x', 'ok': False})  # a report about an older shortcut
        self.assertIsNone(engine.hotkey_ok)
        engine.handle('/api/hotkey/status', {'combo': 'ctrl+alt+m', 'ok': True})
        self.assertTrue(engine.snapshot()['hotkeys']['ok'])
        self.assertEqual(json.loads(server.STATE_FILE.read_text())['muteHotkey'], 'ctrl+alt+m')
        self.assertEqual(engine.handle('/api/hotkey', {'mute': ''})['hotkeys']['mute'], '')

    def test_the_shortcut_flips_mute_whatever_it_was(self):
        engine = self.make_engine()
        self.assertTrue(engine.handle('/api/mixer', {'micMute': 'toggle'})['applied']['mute'])
        self.assertFalse(engine.handle('/api/mixer', {'micMute': 'toggle'})['current']['mute'])

    def test_level_measurement_is_kept_only_when_complete(self):
        engine = self.make_engine()
        with self.assertRaises(ValueError):
            engine.handle('/api/level', {'speech': -30})
        with self.assertRaises(ValueError):
            engine.handle('/api/level', {'speech': math.nan, 'noise': -60, 'peak': -3, 'gain': 4})
        level = engine.handle('/api/level', {'speech': -30.52, 'noise': -66, 'peak': -12, 'gain': 8.5})['level']
        self.assertEqual((level['speech'], level['gain']), (-30.5, 8.5))
        self.assertEqual(self.make_engine().level['noise'], -66)

    def test_builtin_presets_leave_the_boost_to_auto_level(self):
        presets = chain.builtin_presets(chain.Library())
        self.assertEqual({p['gain'] for p in presets.values()}, {0})
        self.assertLessEqual({'Podcast Deep', 'Broadcast Clear', 'Gaming Chat', 'Natural', 'Flat'}, set(presets))
        self.assertEqual(self.make_engine().snapshot()['levelTarget'], chain.LEVEL_TARGET)

    def test_a_crash_is_handled_once_even_when_the_log_is_read_twice(self):
        engine = self.make_engine()
        crash = (server.time.time(), 'TDR Kotelnikov.dll')
        with patch.object(server, 'audio_crashes', return_value=[crash]):
            self.assertEqual(engine.find_crashes(), [crash])
            self.assertEqual(engine.find_crashes(), [])
        engine.check_crashes([crash])
        self.assertIn('kotelnikov', engine.crashed)

    def test_watchdog_survives_failures_and_quit_always_quits(self):
        calls, stopped = [], threading.Event()

        def failing_sync(_):
            calls.append(1)
            if len(calls) >= 3:
                fake.quit_requested = True
            raise RuntimeError('monitor exploded')

        fake = SimpleNamespace(last_ping=None, closing_at=None, quit_requested=False, device_id=None, engine_version='v1', held=False,
                               monitor=SimpleNamespace(sync=failing_sync))
        real_sleep = server.time.sleep
        with patch.object(server, 'app', fake), patch.object(server, 'server', SimpleNamespace(shutdown=stopped.set)), \
                patch.object(server, 'use_tray', False), patch.object(server.time, 'sleep', lambda s: real_sleep(0.01)):
            worker = threading.Thread(target=server.watchdog, daemon=True)
            worker.start()
            worker.join(5)
        self.assertFalse(worker.is_alive())
        self.assertTrue(stopped.is_set())
        self.assertGreaterEqual(len(calls), 3)
        self.assertIn('watchdog problem', server.LOG_FILE.read_text(encoding='utf-8'))

    def test_only_one_engine_per_port(self):
        with patch.object(server, 'PORT', 50000 + random.randrange(9000)):
            try:
                self.assertTrue(server.claim_instance())
                self.assertFalse(server.claim_instance())  # a second engine started in the same instant
            finally:
                server.ctypes.windll.kernel32.CloseHandle(server.ctypes.c_void_p(server._instance))
                server._instance = None
            first = server.Server(('127.0.0.1', 0), server.Handler)
            try:
                with self.assertRaises(OSError):  # Windows would otherwise let two programs listen on one port
                    server.Server(first.server_address, server.Handler)
            finally:
                first.server_close()

    def test_starting_again_writes_nothing_when_nothing_changed(self):
        # every write to Equalizer APO's folder restarts all plugins: a gap in the audio of every app
        (self.cfg / 'config.txt').write_text('Device: all\nPreamp: -3 dB\n')
        self.make_engine({'applied': {'gain': 4, 'gate': {'on': True}}, 'soundMode': 'movie'}).startup()
        files = [self.cfg / 'config.txt', self.cfg / 'MicControl' / 'mic.txt', self.cfg / 'MicControl' / 'sound.txt']
        before = [f.stat().st_mtime_ns for f in files]
        engine = self.make_engine()
        engine.startup()
        self.assertEqual([f.stat().st_mtime_ns for f in files], before)
        self.assertIsNone(engine.error)
        engine.handle('/api/mixer', {'micMute': True})  # a real change still gets through
        self.assertNotEqual(files[1].stat().st_mtime_ns, before[1])
        self.assertIn('Copy: L=0.0', files[1].read_text())

    def test_two_quit_modes_preserve_or_disconnect_the_saved_chain(self):
        cfg = self.cfg / 'config.txt'
        cfg.write_text('Device: all\nPreamp: -2 dB\n')
        engine = self.make_engine({'applied': {'gain': 4}})
        engine.startup()
        engine.handle('/api/preview', {'settings': {'gain': 5}})
        engine.handle('/api/quit', {})
        engine.finalize()
        self.assertTrue(engine.quit_requested)
        self.assertTrue(engine.is_hooked())
        self.assertEqual(engine.current['gain'], 4)
        engine = self.make_engine()
        engine.startup()
        self.assertFalse(engine.ping()['detached'])
        with patch.object(engine, 'unhook', side_effect=OSError('read only')), self.assertRaises(OSError):
            engine.handle('/api/disconnect-and-quit', {})
        self.assertFalse(engine.quit_requested)
        self.assertTrue(engine.is_hooked())
        self.assertEqual(engine.handle('/api/disconnect-and-quit', {}), {'ok': True})
        engine.finalize()
        self.assertTrue(engine.quit_requested)
        self.assertTrue(engine.ping()['detached'])
        self.assertEqual(cfg.read_text(), 'Device: all\nPreamp: -2 dB\n')
        again = self.make_engine()                      # off while the app is closed, not for good
        again.startup()
        self.assertFalse(again.detached)
        self.assertTrue(again.is_hooked())
        self.assertIn('Preamp: -2 dB', cfg.read_text())
        self.assertEqual(again.applied['gain'], 4)
        again.handle('/api/detach', {})                 # Disconnect in Settings does stay
        final = self.make_engine()
        final.startup()
        self.assertTrue(final.detached)
        self.assertFalse(final.is_hooked())

    def test_disconnect_is_a_real_off_switch_and_self_repair_respects_it(self):
        cfg = self.cfg / 'config.txt'
        cfg.write_text('Device: all\nPreamp: -3 dB\n')
        engine = self.make_engine()
        engine.startup()
        self.assertTrue(engine.is_hooked())
        state = engine.handle('/api/detach', {})
        self.assertEqual(cfg.read_text(), 'Device: all\nPreamp: -3 dB\n')  # the user's own lines, nothing of ours
        self.assertTrue(state['apo']['detached'])
        engine.heal()                                                       # must not sneak the blocks back in
        self.assertFalse(engine.is_hooked())
        again = self.make_engine()                                          # and it survives a restart
        again.startup()
        self.assertTrue(again.detached)
        self.assertFalse(again.is_hooked())
        state = again.handle('/api/hook', {})
        self.assertTrue(again.is_hooked())
        self.assertFalse(state['apo']['detached'])
        self.assertIn('Preamp: -3 dB', cfg.read_text())
        self.assertFalse(json.loads(server.STATE_FILE.read_text())['detached'])

    def test_daily_copies_are_kept_for_two_weeks_and_can_be_restored(self):
        engine = self.make_engine({'applied': {'gain': 6}, 'presets': {'Mine': {'gain': 2}}})
        folder = server.history_dir()
        folder.mkdir()
        for day in range(1, 21):
            (folder / f'settings-2020-01-{day:02d}.json').write_text('{}')
        (folder / 'notes.txt').write_text('mine')
        engine.save()
        copies = sorted(p.name for p in folder.glob('settings-*.json'))
        self.assertEqual(len(copies), server.HISTORY_DAYS)
        self.assertEqual(copies[0], 'settings-2020-01-08.json')            # the oldest ones went
        self.assertTrue((folder / 'notes.txt').exists())
        today = folder / copies[-1]
        stamp = today.stat().st_mtime_ns
        engine.presets.clear()
        engine.save()                                                       # same day: the copy stays as it was
        self.assertEqual(today.stat().st_mtime_ns, stamp)
        result = engine.handle('/api/restore', {'data': json.loads(today.read_text())})
        self.assertEqual(result['restored'], 1)
        self.assertIn('Mine', engine.presets)

    def test_settings_are_flushed_to_disk(self):
        target = self.root / 'durable.json'
        with patch.object(server.os, 'fsync', wraps=server.os.fsync) as fsync:
            server.write_atomic(target, '{"a": 1}', durable=True)
            self.assertEqual(fsync.call_count, 1)
            server.write_atomic(target, '{"a": 2}')
            self.assertEqual(fsync.call_count, 1)
        self.assertEqual(json.loads(target.read_text()), {'a': 2})

    def test_tray_icon_that_keeps_dying_is_not_restarted_forever(self):
        starts, clock = [], [1000.0]
        dead = SimpleNamespace(poll=lambda: 1)
        with patch.object(server, 'TRAY_EXE', Path(sys.executable)), patch.object(server.time, 'monotonic', lambda: clock[0]), \
                patch.object(server.ctypes.windll.user32, 'GetSystemMetrics', return_value=0), \
                patch.object(server.subprocess, 'Popen', side_effect=lambda *a, **k: starts.append(1) or dead):
            icon = server.TrayIcon()
            self.assertIsNone(icon.problem())
            for _ in range(30):
                icon.keep()          # starts it (or notices it is gone)
                clock[0] += 1
                icon.keep()
                clock[0] += 100
            self.assertTrue(icon.gave_up)
            self.assertFalse(icon.keep())
            self.assertEqual(len(starts), server.TrayIcon.GIVE_UP_AFTER)  # e.g. no .NET runtime: one dialog each, then stop
            self.assertIn('.NET', icon.problem())
            healthy = server.TrayIcon()                                     # one that runs for a while and then exits is fine
            for _ in range(12):
                healthy.keep()
                clock[0] += 3600
            self.assertFalse(healthy.gave_up)

    def test_tray_recovers_even_after_a_long_shell_stall(self):
        clock, exits, starts = [1000.0], [None], []

        def start(*args, **kwargs):
            starts.append(clock[0])
            exits[0] = None
            return SimpleNamespace(poll=lambda: exits[0])

        with patch.object(server, 'TRAY_EXE', Path(sys.executable)), \
                patch.object(server.ctypes.windll.user32, 'GetSystemMetrics', return_value=0), \
                patch.object(server.time, 'monotonic', lambda: clock[0]), \
                patch.object(server.subprocess, 'Popen', side_effect=start):
            icon = server.TrayIcon()
            icon.keep()
            for i, wait in enumerate((0, 4, 8, 16, 32, 60, 60, 60)):
                clock[0] += 14
                exits[0] = (86, 87)[i % 2]
                icon.keep()
                self.assertFalse(icon.gave_up)
                self.assertEqual(icon.failures, 0)
                self.assertIsNone(icon.problem())
                if wait:
                    clock[0] += wait - .1
                    icon.keep()
                    self.assertEqual(len(starts), i + 1)
                    clock[0] += .1
                    icon.keep()
                self.assertEqual(len(starts), i + 2)
                self.assertTrue(icon.alive())
            clock[0] += 90
            exits[0] = 86
            icon.keep()
            self.assertTrue(icon.alive())  # promptly recover again after a healthy run
            clock[0] += 1
            exits[0] = 1
            icon.keep()
            self.assertEqual((icon.failures, icon.stalls), (1, 0))

    def test_watchdog_keeps_closed_mixer_alive_through_repeated_tray_stalls(self):
        engine = self.make_engine()
        now, starts = 1000, []
        engine.last_ping, engine.closing_at = now - 1, now
        # Keep the real window-close policy, but skip device, file and crash scans.
        engine.monitor = SimpleNamespace(source='preview')
        engine.lock = SimpleNamespace(acquire=lambda timeout: False)
        engine.code_watch = SimpleNamespace(poll=lambda _: engine.engine_version)
        engine.find_crashes = lambda: []

        def start(*args, **kwargs):
            started = now
            code = (86, 87, 86, None)[len(starts)]
            starts.append(started)
            return SimpleNamespace(poll=lambda: code if now - started >= 14 else None)

        def tick(seconds):
            nonlocal now
            now += seconds
            self.assertLessEqual(now, 1055)
            engine.quit_requested = now == 1055

        with (patch.object(server, 'app', engine), patch.object(server, 'server') as http,
              patch.object(server, 'tray', server.TrayIcon()), patch.object(server, 'use_tray', True),
              patch.object(server, 'players', None), patch.object(server, 'signal_desktop') as notify,
              patch.object(server, 'TRAY_EXE', Path(sys.executable)),
              patch.object(server.ctypes.windll.user32, 'GetSystemMetrics', return_value=0),
              patch.object(server.time, 'sleep', tick), patch.object(server.time, 'monotonic', lambda: now),
              patch.object(server.subprocess, 'Popen', side_effect=start)):
            server.tray.keep()
            server.watchdog()
            self.assertEqual(starts, [1000, 1014, 1032, 1054])  # immediate, then 4 s and 8 s delays
            notify.assert_called_once_with('Quit')
            http.shutdown.assert_called_once()
            self.assertNotIn('watchdog problem', server.LOG_FILE.read_text(encoding='utf-8'))

    def test_tray_start_failure_keeps_the_controller_until_retry(self):
        icon, now = server.TrayIcon(), 1000
        running = SimpleNamespace(poll=lambda: None)
        with (patch.object(server, 'TRAY_EXE', Path(sys.executable)),
              patch.object(server.ctypes.windll.user32, 'GetSystemMetrics', return_value=0),
              patch.object(server.time, 'monotonic', lambda: now),
              patch.object(server.subprocess, 'Popen', side_effect=[OSError('busy'), running]) as start):
            self.assertTrue(icon.keep())
            now += 59
            with patch.object(server, 'TRAY_EXE', self.root / 'missing.exe'):
                self.assertFalse(icon.keep())  # a missing helper must not hold an invisible app open
            self.assertTrue(icon.keep())
            start.assert_called_once()
            now += 1
            self.assertTrue(icon.keep())
            self.assertTrue(icon.alive())
            self.assertEqual(start.call_count, 2)

    def test_tray_does_not_relaunch_during_sign_out(self):
        icon = server.TrayIcon()
        icon.proc = SimpleNamespace(poll=lambda: 0)
        with patch.object(server, 'TRAY_EXE', Path(sys.executable)), \
                patch.object(server.ctypes.windll.user32, 'GetSystemMetrics', return_value=1) as ending, \
                patch.object(server.subprocess, 'Popen') as start:
            self.assertFalse(icon.keep())
            self.assertEqual(icon.failures, 0)
            self.assertFalse(start.called)
            ending.return_value = 0  # sign-out cancelled
            self.assertTrue(icon.keep())
            self.assertEqual(icon.failures, 1)
            self.assertIn('exit code 0', server.LOG_FILE.read_text())
            ending.return_value = 1
            self.assertFalse(icon.keep())  # even a scheduled retry must yield to sign-out
            self.assertFalse(start.called)

    def test_autostart_entry_is_repaired_only_when_it_points_elsewhere(self):
        for value, repaired in (('"old\\pythonw.exe" "D:\\old\\server.py" --no-window', True), (None, False), (server.autostart_command(), False)):
            with patch.object(server, 'autostart_value', return_value=value), patch.object(server, 'set_autostart') as write:
                server.repair_autostart()
                self.assertEqual(write.called, repaired, value)

    def test_a_crash_loop_is_acted_on_once(self):
        engine = self.make_engine()
        now = server.time.time()
        with patch.object(server, 'audio_crashes', side_effect=[[(now, 'SoundModes-LoudMax64.dll')], [(now + 9, 'SOUNDMODES-LoudMax64.dll')]]):
            self.assertEqual(len(engine.find_crashes()), 1)
            self.assertEqual(engine.find_crashes(), [])

    def test_a_failed_start_is_written_down(self):
        with patch.object(server.sys, 'argv', ['server.py', '--no-window']), patch.object(server, 'server', None):
            try:
                raise OSError('Port 47820 on this PC is taken by another program')
            except OSError as e:
                server.fatal(e)
        text = server.LOG_FILE.read_text(encoding='utf-8')
        self.assertIn('could not start: Port 47820', text)
        self.assertIn('Traceback', text)

    def test_voice_gate_closes_below_where_it_opens(self):
        params = chain.gate_params(chain.DEFAULTS['gate'])
        self.assertAlmostEqual(20 * math.log10(params['Hystrsis']), -4, places=3)

    def test_unreadable_catalog_is_reported_not_fatal(self):
        (self.root / 'catalog.json').write_text('{broken')
        for path in (self.root / 'catalog.json', self.root / 'missing.json'):
            lib = chain.Library(path)
            self.assertEqual(lib.plugins, {})
            self.assertTrue(lib.load_error)
        self.assertIsNone(chain.Library().load_error)

    def test_updated_code_takes_over_only_after_its_files_settle(self):
        watch = server.UpdateWatch('v1')
        self.assertIsNone(watch.ready('v1', 0))                 # nothing new
        self.assertIsNone(watch.ready('v2', 10))                # just changed: may still be written
        self.assertIsNone(watch.ready('v2', 10 + server.UPDATE_SETTLE - 1))
        self.assertIsNone(watch.ready('v3', 14))                # changed again: the wait starts over
        self.assertIsNone(watch.ready('v3', 14 + server.UPDATE_SETTLE - 1))
        self.assertEqual(watch.ready('v3', 14 + server.UPDATE_SETTLE), 'v3')
        self.assertEqual(watch.ready('v3', 99), 'v3')           # still wanted while an unapplied preview holds it back
        self.assertIsNone(watch.ready('v3|-', 200))             # a file is missing right now (mid-copy)
        watch.reject('v3')
        self.assertIsNone(watch.ready('v3', 300))               # failed its start check: not tried again
        self.assertIsNone(watch.ready('v4', 300))
        self.assertEqual(watch.ready('v4', 300 + server.UPDATE_SETTLE), 'v4')

    def test_the_code_on_disk_passes_its_own_start_check(self):
        server.STATE_FILE.write_text(json.dumps({'applied': {'gain': 5, 'comp': {'on': True}}, 'presets': {'Mine': {}}}), encoding='utf-8')
        self.assertIsNone(server.preflight())
        self.assertEqual(json.loads(server.STATE_FILE.read_text())['applied']['gain'], 5)  # only a copy was used

    def test_code_that_does_not_start_is_reported_not_switched_to(self):
        failed = SimpleNamespace(returncode=1, stdout='', stderr="Traceback ...\nAttributeError: 'MicControl' object has no attribute 'detached'\n")
        with patch.object(server.subprocess, 'run', return_value=failed):
            self.assertIn("no attribute 'detached'", server.preflight())
        with patch.object(server.subprocess, 'run', side_effect=server.subprocess.TimeoutExpired('python', 90)):
            self.assertTrue(server.preflight())
        with self.assertRaises(SystemExit):                      # the check refuses to run on the real setup
            with patch.dict(server.os.environ, {'MICCONTROL_HOME': ''}):
                server.selfcheck()

    def test_watchdog_keeps_the_running_engine_when_the_update_fails_its_check(self):
        versions, stopped = iter(['v1', 'v2'] + ['v2'] * 500), threading.Event()
        engine = self.make_engine()
        engine.engine_version = 'v1'
        engine.monitor = SimpleNamespace(sync=lambda _: None)
        real_sleep, clock = server.time.sleep, [0.0]

        def tick(_):
            clock[0] += 1
            real_sleep(0.005)
            if clock[0] > 40:
                engine.quit_requested = True

        with patch.object(server, 'app', engine), patch.object(server, 'server', SimpleNamespace(shutdown=stopped.set)), \
                patch.object(server, 'use_tray', False), patch.object(server.time, 'sleep', tick), \
                patch.object(server.time, 'monotonic', lambda: clock[0]), patch.object(server, 'audio_crashes', return_value=[]), \
                patch.object(server, 'current_engine_version', side_effect=lambda: next(versions)), \
                patch.object(server, 'preflight', return_value='SyntaxError: half a file') as check:
            worker = threading.Thread(target=server.watchdog, daemon=True)
            worker.start()
            worker.join(10)
        self.assertFalse(worker.is_alive())
        self.assertEqual(check.call_count, 1)                    # checked once, then left alone
        self.assertFalse(server.restart_after_shutdown)
        self.assertEqual(engine.update_problem, 'SyntaxError: half a file')
        self.assertIn("doesn't start, so the running engine stays", server.LOG_FILE.read_text(encoding='utf-8'))

    def test_automatic_restart_waits_for_edits_started_during_preflight(self):
        engine = self.make_engine()
        engine.engine_version = 'old'
        stopped, clock = threading.Event(), [0]

        def tick(_):
            clock[0] += 1
            if clock[0] > 10:
                engine.quit_requested = True

        def edit():
            engine.current['gain'] = 12

        with patch.object(server, 'app', engine), patch.object(server, 'server', SimpleNamespace(shutdown=stopped.set)), \
                patch.object(server, 'use_tray', False), patch.object(server.time, 'sleep', tick), \
                patch.object(server.time, 'monotonic', lambda: clock[0]), patch.object(server, 'restart_after_shutdown', False), \
                patch.object(server, 'current_engine_version', return_value='new'), patch.object(server, 'preflight', side_effect=edit):
            server.watchdog()
            self.assertTrue(stopped.is_set())
            self.assertEqual(engine.current['gain'], 12)
            self.assertFalse(server.restart_after_shutdown)

    def test_a_replugged_mic_with_a_new_windows_id_is_followed(self):
        old = {'id': 'old-guid', 'name': 'Analogue 1 + 2', 'adapter': 'Focusrite USB Audio', 'rate': 48000}
        new = dict(old, id='new-guid', apo=True, apoKey='x', channels=2)
        other = dict(new, id='other', name='Microphone', adapter='Webcam')
        with patch.object(server, 'capture_devices', return_value=[other, new]):
            engine = self.make_engine({'device': 'old-guid', 'deviceInfo': old})
            self.assertEqual(engine.device_id, 'new-guid')
            self.assertEqual(json.loads(server.STATE_FILE.read_text())['device'], 'new-guid')
        with patch.object(server, 'capture_devices', return_value=[new, dict(new, id='twin')]):
            engine = self.make_engine({'device': 'old-guid', 'deviceInfo': old})  # two mics with that name: don't guess
            self.assertEqual(engine.device_id, 'old-guid')

    def test_first_mic_plugged_in_after_startup_is_actually_used(self):
        engine = self.make_engine()
        engine.write_mic(now=True)
        self.assertIn('no-device-selected', engine.mic_file.read_text())
        dev = {'id': 'usb', 'name': 'Mic', 'adapter': 'USB Audio', 'rate': 48000, 'channels': 2, 'apo': False}
        with patch.object(server, 'capture_devices', return_value=[dev]):
            engine.refresh_devices()
        self.assertIn('Device: USB Audio Mic', engine.mic_file.read_text())
        self.assertEqual(json.loads(server.STATE_FILE.read_text())['device'], 'usb')
        with patch.object(server, 'capture_devices', return_value=[dict(dev, name='Renamed')]):
            engine.refresh_devices()
        self.assertIn('Device: USB Audio Renamed', engine.mic_file.read_text())

    def test_player_finds_its_clips_again_when_the_list_is_damaged(self):
        import player
        folder = self.root / 'player' / 'abcdef012345'
        folder.mkdir(parents=True)
        (folder / 'info.json').write_text(json.dumps({'versions': {}, 'recipes': chain.SOUND_VERSION}))
        (folder / 'job.json').write_text(json.dumps({'path': 'D:\\Movies\\Rogue One.mkv', 'start': 61.5, 'length': 60}))
        (self.root / 'player' / 'unfinished00').mkdir()
        (self.root / 'player' / 'clips.json').write_text('{broken')
        found = player.Player(server.APP_DIR, self.root, lambda message: None)
        self.assertEqual([(c['id'], c['name'], c['source']) for c in found.clips], [('abcdef012345', 'Rogue One', 'Rogue One.mkv')])
        self.assertEqual(json.loads((self.root / 'player' / 'clips.json').read_text())[0]['start'], 61.5)

    def test_clean_install_and_optional_tools(self):
        engine = self.make_engine()
        self.assertEqual(engine.current, chain.DEFAULTS)
        self.assertFalse(engine.presets or engine.guitar_presets)
        self.assertEqual(engine.features, {'sound': False, 'soundboard': False})
        with patch.object(server, 'app', engine), patch.object(server, 'board', None):
            with self.assertRaisesRegex(ValueError, 'Enable Soundboard'):
                server.soundboard_action('warmup', {})
            with self.assertRaisesRegex(ValueError, 'Enable Sound modes'):
                engine.handle('/api/sound', {'mode': 'game'})
            with self.assertRaises(ValueError):
                engine.handle('/api/feature', {'feature': 'sound', 'on': 'false'})
            engine.handle('/api/feature', {'feature': 'sound', 'on': True})
            engine.handle('/api/sound', {'mode': 'night'})
            with patch.object(engine, 'save', side_effect=OSError('full')), self.assertRaises(OSError):
                engine.handle('/api/feature', {'feature': 'sound', 'on': False})
            self.assertTrue(engine.ping()['soundEnabled'])
            self.assertEqual(engine.sound, 'night')
            engine.handle('/api/feature', {'feature': 'sound', 'on': False})
            self.assertFalse(engine.ping()['soundEnabled'])
            self.assertEqual(self.make_engine().sound, 'off')

    def test_board_disable_stops_helper_but_protects_recording(self):
        engine = self.make_engine({'features': {'soundboard': True}})
        helper = server.soundboard.Soundboard(self.root, self.root)
        helper.record_id, helper.route_input = 'record', 'mic'
        with patch.object(server, 'board', helper), patch.object(helper, 'close', wraps=helper.close) as close:
            with self.assertRaisesRegex(ValueError, 'recording'):
                engine.handle('/api/feature', {'feature': 'soundboard', 'on': False})
            close.assert_not_called()
            helper.record_id = None
            engine.handle('/api/feature', {'feature': 'soundboard', 'on': False})
            close.assert_called_once()
            self.assertIsNone(helper.route_input)
            self.assertFalse(self.make_engine().features['soundboard'])

    def test_get_requests_answer_even_when_something_breaks(self):
        engine = self.make_engine({'features': {'sound': True}})
        httpd = server.Server(('127.0.0.1', 0), server.Handler)
        port = httpd.server_address[1]
        broken = SimpleNamespace(state=lambda: 1 / 0)
        with patch.object(server, 'app', engine), patch.object(server, 'players', broken), \
                patch.object(server, 'ALLOWED_HOSTS', {f'127.0.0.1:{port}'}):
            worker = threading.Thread(target=httpd.serve_forever, daemon=True)
            worker.start()
            try:
                def get(path):
                    client = http.client.HTTPConnection('127.0.0.1', port, timeout=5)
                    client.request('GET', path)
                    response = client.getresponse()
                    body = response.read()
                    client.close()
                    return response, body
                self.assertEqual(get('/api/state?x=1')[0].status, 200)           # a query string is fine
                ping = json.loads(get('/api/ping')[1])
                self.assertEqual((ping['apoError'], ping['soundHeld'], ping['bypass']), (None, False, False))
                self.assertEqual(get('/api/player/state')[0].status, 500)        # an answer, not a dropped connection
                self.assertEqual(get('/nope')[0].status, 404)
                self.assertEqual(get('/fonts/../server.py')[0].status, 404)      # no way out of the fonts folder
                response, body = get('/api/export')
                self.assertIn('attachment', response.getheader('Content-Disposition'))
                self.assertEqual(json.loads(body)['app'], 'Mic Control')
                server.LOG_FILE.write_text("private-device-name")
                summary = json.loads(get('/api/diagnostics')[1])
                self.assertEqual(set(summary), {'python','engine','apoInstalled','monitorExe','trayExe','tray','ffmpeg'})
                self.assertNotIn('private-device-name', str(summary))
                self.assertNotIn(str(self.cfg), str(summary))
                self.assertIn(b'<title>Mic Control</title>', get('/')[1])
            finally:
                httpd.shutdown(); worker.join(); httpd.server_close()


if __name__ == '__main__':
    unittest.main()
