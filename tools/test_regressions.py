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

    def test_corrupt_json_is_preserved(self):
        server.STATE_FILE.write_text('{broken', encoding='utf-8')
        engine = self.make_engine()
        self.assertEqual(len(list(self.root.glob('settings.broken-*.json'))), 1)
        self.assertEqual(engine.current, chain.DEFAULTS)

    def test_apply_failure_keeps_previous_saved_state(self):
        engine = self.make_engine()
        previous = copy.deepcopy(engine.applied)
        engine.current['gain'] = 5
        with patch.object(engine, 'save', side_effect=OSError('disk full')):
            with self.assertRaises(OSError):
                engine.handle('/api/apply', {})
        self.assertEqual(engine.applied, previous)
        self.assertEqual(engine.current['gain'], 5)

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

        fake = SimpleNamespace(last_ping=None, closing_at=None, quit_requested=False, device_id=None,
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

    def test_get_requests_answer_even_when_something_breaks(self):
        engine = self.make_engine()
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
                self.assertEqual(get('/api/player/state')[0].status, 500)        # an answer, not a dropped connection
                self.assertEqual(get('/nope')[0].status, 404)
                self.assertEqual(get('/fonts/../server.py')[0].status, 404)      # no way out of the fonts folder
                response, body = get('/api/export')
                self.assertIn('attachment', response.getheader('Content-Disposition'))
                self.assertEqual(json.loads(body)['app'], 'Mic Control')
                self.assertIn('log', json.loads(get('/api/diagnostics')[1]))
                self.assertIn(b'<title>Mic Control</title>', get('/')[1])
            finally:
                httpd.shutdown(); worker.join(); httpd.server_close()


if __name__ == '__main__':
    unittest.main()
