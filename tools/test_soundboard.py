"""Soundboard library/API validation. Temporary files only; no live mic recording."""
import base64
import io
import json
import math
from pathlib import Path
import struct
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
import wave
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import soundboard
import server
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_engine_performance import isolated

APP = Path(__file__).resolve().parent.parent


def tone():
    stream = io.BytesIO()
    with wave.open(stream, 'wb') as wav:
        wav.setparams((1, 2, 48000, 0, 'NONE', 'not compressed'))
        wav.writeframes(b''.join(struct.pack('<h', int(3000 * math.sin(i * math.tau * 440 / 48000))) for i in range(48000)))
    return stream.getvalue()


class WaveformAndPollingTests(unittest.TestCase):
    """No hardware, native helper, or user library involved."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.board = soundboard.Soundboard(APP, tmp.name)
        self.native = []
        self.devices = dict(inputs=[], outputs=[])
        self.playing = []

        def call(op, **kwargs):
            self.native.append(op)
            if op == 'devices':
                return self.devices
            if op == 'probe':
                return {'duration': 1}
            if op == 'status':
                return dict(playing=self.playing, route=False, mic=False, recording=False)

        self.board.call = call
        self.board.add_file('test.wav', tone())
        self.clip = self.board.clips[0]
        self.path = self.board.root / self.clip['file']
        self.native.clear()

    def test_peaks_are_real_and_include_single_sample_stereo_transients(self):
        with wave.open(str(self.path), 'wb') as wav:
            wav.setparams((2, 2, 48000, 0, 'NONE', 'not compressed'))
            frames = bytearray(48000 * 4)
            struct.pack_into('<hh', frames, 12000 * 4, 0, -32768)
            struct.pack_into('<hh', frames, 36000 * 4, 8192, 0)
            wav.writeframes(frames)
        request = {'id': self.clip['id']}
        with patch.object(soundboard, 'read_peaks', wraps=soundboard.read_peaks) as decode:
            waveform = self.board.handle('waveform', request)
            envelope = base64.b64decode(waveform['peaks'])
            self.assertEqual(waveform['peakDb'], 0)
            self.assertEqual([p for p in envelope if p], [255, 128])
            self.assertEqual(envelope[len(envelope) // 4], 255)
            self.assertEqual(envelope[3 * len(envelope) // 4], 128)
            self.board.handle('update', dict(request, start=.4, end=.6))
            self.assertEqual(self.board.handle('waveform', request), waveform)
            self.assertEqual(decode.call_count, 1)
            with wave.open(str(self.path), 'wb') as wav:
                wav.setparams((1, 2, 48000, 0, 'NONE', 'not compressed'))
                wav.writeframes(bytes(48000 * 2))
            silent = self.board.handle('waveform', request)
            self.assertIsNone(silent['peakDb'])
            self.assertFalse(any(base64.b64decode(silent['peaks'])))
            self.assertEqual(decode.call_count, 2)

    def test_waveform_requires_known_clip_and_decoder_failure_preserves_edits(self):
        with self.assertRaises(ValueError):
            self.board.handle('waveform', {'path':str(self.path)})
        with self.assertRaises(ValueError):
            self.board.handle('waveform', {'id':str(self.path)})
        self.path.write_bytes(b'undecodable')
        with patch.object(soundboard.shutil, 'which', return_value=None):
            with self.assertRaises(ValueError):
                self.board.handle('waveform', self.clip)
        self.board.handle('update', dict(id=self.clip['id'], start=.254, end=.674))
        self.assertEqual(self.clip['start'], .254)

    def test_stop_is_explicit_and_scoped_to_the_requested_path(self):
        ident = self.clip['id']
        with patch.object(self.board, 'call', wraps=self.board.call) as call:
            for target in ('preview', 'chat'):
                self.board.handle('stop', dict(id=ident, target=target))
                call.assert_any_call('stop', id=ident, target=target)
            self.board.handle('stop', dict(id=ident))
            call.assert_any_call('stop', id=ident)
            self.board.handle('stop', {})
            call.assert_any_call('stop', id='')
            call.reset_mock()
            for invalid in ({'target':'preview'}, {'id':ident, 'target':'other'},
                            {'id':ident, 'target':None}, {'id':None}, {'id':ident, 'target':[]}):
                with self.assertRaises(ValueError):
                    self.board.handle('stop', invalid)
            call.assert_not_called()

    def test_send_carries_the_destination_selected_at_click_time(self):
        ident = self.clip['id']
        with patch.object(self.board, 'call', wraps=self.board.call) as call:
            self.board.handle('play', dict(id=ident, expectedRoute='original'))
            call.assert_any_call('play', id=ident, preview=False, output='default', expectedRoute='original')
            call.reset_mock()
            for invalid in ('', None, 1, []):
                with self.assertRaises(ValueError):
                    self.board.handle('play', dict(id=ident, expectedRoute=invalid))
            call.assert_not_called()

    def test_slow_waveform_does_not_block_stop(self):
        started = threading.Event()
        finish = threading.Event()

        def decode(*args):
            started.set()
            finish.wait(3)
            return dict(peaks='AAAA', peakDb=None)

        with patch.object(soundboard, 'read_peaks', side_effect=decode):
            worker = threading.Thread(target=self.board.waveform, args=(self.clip['id'],))
            worker.start()
            try:
                self.assertTrue(started.wait(2))
                before = time.monotonic()
                self.board.handle('stop', {})
                self.assertIn('stop', self.native)
                self.assertLess(time.monotonic() - before, 1)
            finally:
                finish.set()
                worker.join(2)
            self.assertFalse(worker.is_alive())

    def test_deltas_cover_playback_edits_devices_and_recovery(self):
        revision = self.board.revision
        self.playing = [{'id':self.clip['id'], 'preview': True}]
        status = self.board.handle('poll', {'revision':revision})
        self.assertNotIn('clips', status)
        self.assertNotIn('devices', status)
        self.assertEqual(status['status']['playing'], self.playing)
        self.board.handle('update', dict(id=self.clip['id'], name='Renamed'))
        self.assertNotIn('configure', self.native)
        changed = self.board.handle('poll', {'revision':revision})
        self.assertEqual(changed['clips'][0]['name'], 'Renamed')
        self.assertNotEqual(changed['revision'], revision)
        self.board.handle('update', dict(id=self.clip['id'], name='Renamed'))
        self.assertEqual(changed['revision'], self.board.revision)
        self.devices = dict(inputs=[], outputs=[{'id':'new', 'name':'Speakers'}])
        self.board.devices_at = 0
        status = self.board.handle('poll', {'revision':changed['revision']})
        self.assertEqual(status['devices'], self.devices)
        self.assertNotEqual(status['revision'], changed['revision'])
        self.board.meta.write_text('broken', encoding='utf8')
        recovered = soundboard.Soundboard(APP, self.board.root.parent)
        self.assertEqual(recovered.clips[0]['name'], 'Renamed')
        self.assertEqual(recovered.meta.read_bytes(), recovered.meta.with_name('library.backup.json').read_bytes())
        with patch.object(soundboard.Soundboard, 'write_atomic') as write:
            clean = soundboard.Soundboard(APP, self.board.root.parent)
            self.assertIsNone(clean.notice)
            write.assert_not_called()

    def test_live_devices_and_snapshot_order_survive_poll_and_disconnect(self):
        board = self.board
        devices = dict(inputs=[dict(id='physical', name='USB Mic')],
                       outputs=[dict(id='virtual', name='CABLE Input')])
        live = dict(route=True, routeOutput='virtual', mic=True, playing=[])
        with patch.object(board, 'call', side_effect=lambda op, **kw: devices if op == 'devices' else live):
            before = board.handle('route', dict(on=True, output='virtual', input='physical', mic=True))
            self.assertEqual(before['status']['routeInput'], 'physical')
            delta = board.handle('poll', dict(revision=before['revision']))
            self.assertGreater(delta['sequence'], before['sequence'])
            self.assertEqual(delta['status']['routeInput'], 'physical')
            self.assertNotIn('clips', delta)
        board.mic_fx_id = self.clip['id']
        offline = dict(route=False, mic=False, playing=[])
        with patch.object(board, 'call', side_effect=[dict(live, route=False, error='Lost device'), offline]) as call:
            result = board.snapshot()
            call.assert_any_call('route', on=False)
            self.assertEqual(result['status']['error'], 'Lost device')
            self.assertIsNone(result['micFxId'])
            self.assertIsNone(result['status']['routeInput'])
            self.assertFalse(result['status']['mic'])

    def test_clear_mic_fx_never_applies_a_hidden_voice_effect(self):
        self.board.mic_fx_id = self.clip['id']
        with patch.object(self.board, 'call', return_value=dict(route=True, mic=True)) as call:
            snapshot = self.board.handle('micfx', dict(id=None, fx=dict(robot=1, pitch=-8)))
            call.assert_any_call('micfx', fx=soundboard.effects(dict(volume=1)))
            self.assertIsNone(snapshot['micFxId'])

    def test_invalid_hotkeys_never_assign_or_clear_a_shortcut(self):
        self.board.handle('update', dict(id=self.clip['id'], hotkey=4))
        for invalid in (10, -1, 100.5, -0.1, True):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                self.board.handle('update', dict(id=self.clip['id'], hotkey=invalid))
            self.assertEqual(self.clip['hotkey'], 4)

    def test_capture_source_clears_when_discarded(self):
        status = self.board.handle('record-start', dict(output='headphones'))
        self.assertEqual(status['status']['captureOutput'], 'headphones')
        done = self.board.handle('record-discard', {})
        self.assertIsNone(done['status']['captureOutput'])

    def test_warmup_only_starts_worker_for_global_hotkeys(self):
        with patch.object(self.board, 'start') as start:
            self.board.handle('warmup', {})
            start.assert_not_called()
            self.board.hotkeys = True
            self.board.handle('warmup', {})
            start.assert_called_once()


class ControlledMicrophoneTests(unittest.TestCase):
    """Synthetic endpoints and a fake sender. Never open an audio device."""

    def setUp(self):
        self.e, self.inputs, _ = self.enterContext(isolated())
        self.e.features['soundboard'] = True
        self.inputs.append(dict(self.inputs[0], id='other', name='Other mic'))
        self.e.snapshot(refresh=True)
        self.assertTrue(self.e.mic_connected())
        self.board = soundboard.Soundboard(APP, server.STATE_FILE.parent)
        self.enterContext(patch.object(server, 'board', self.board))
        self.addCleanup(self.board.close)
        self.id = '{0.0.1.00000000}.USB'
        self.start = dict(on=True, mic=True, input=self.id, output='virtual')
        self.status = dict(route=False, mic=False, playing=[])
        self.starts = []

        def fake(op, **data):
            if op == 'devices':
                return dict(inputs=[dict(id='other', name='Other mic'), dict(id=self.id, name='USB mic')],
                            outputs=[dict(id='virtual', name='CABLE Input')])
            if op == 'route':
                self.starts.append(data)
                self.status.update(route=data['on'], mic=data['on'] and data.get('mic', False))
            return self.status.copy()

        self.board.call = fake

    @staticmethod
    def route(request):
        return server.soundboard_action('route', request)['status']

    def test_never_send_uncontrolled_mic_or_trust_suffix_or_saved_preference(self):
        for endpoint in ('other', 'USB', 'default', 'prefix.USB', '{0.0.0.00000000}.USB', '', None):
            with self.subTest(endpoint=endpoint), self.assertRaisesRegex(ValueError, 'selected in Settings'):
                self.route(dict(self.start, input=endpoint))
        self.assertFalse(self.starts)
        self.e.handle('/api/mixer', dict(micMute=True))
        live = self.route(self.start)
        self.assertEqual(live['controlledInput'], self.id.casefold())
        self.assertTrue(live['micMuted'])
        self.assertEqual(live['routeInput'], self.id)
        with self.assertRaisesRegex(ValueError, 'Disconnect chat'):
            self.e.handle('/api/device', dict(id='other'))
        self.assertEqual(self.e.device_id, 'usb')
        self.assertTrue(self.e.current['mute'])
        self.route(dict(on=False))
        state = self.e.snapshot()
        self.e.handle('/api/device', dict(id='other', expectedDeviceId=state['deviceId'],
                      expectedSwitchId=state['switchId'], releaseMute=True))
        with self.assertRaisesRegex(ValueError, 'selected in Settings'):
            self.route(self.start)

    def test_clips_only_during_outage_and_device_change(self):
        self.e.publish_direct('Repairing microphone processing.')
        with self.assertRaisesRegex(ValueError, 'Reconnect'):
            self.route(self.start)
        self.assertFalse(self.starts)
        clips = self.route(dict(self.start, mic=False, input=''))
        self.assertTrue(clips['route'])
        self.assertIsNone(clips['controlledInput'])
        self.e.handle('/api/device', dict(id='other'))
        self.assertTrue(self.board.chat_active)
        self.assertIsNone(self.board.route_input)
        self.e._live_mixer = None
        with self.assertRaisesRegex(ValueError, 'Reconnect'):
            self.route(self.start)
        self.assertFalse(self.route(dict(on=False))['route'])

    def test_route_and_recording_changes_are_guarded_across_windows(self):
        first = self.route(self.start)
        self.route(dict(on=False))
        with self.assertRaisesRegex(ValueError, 'changed'):
            self.route(dict(self.start, expectedRouteId=first['routeId']))
        self.assertFalse(self.board.chat_active)
        self.route(self.start)
        with self.assertRaisesRegex(ValueError, 'reconnected'):
            self.board.handle('play', dict(id='test', expectedRoute='virtual', expectedRouteId=first['routeId']))
        self.route(dict(on=False))
        ident = self.board.handle('record-start', dict(output='headphones'))['status']['captureId']
        for action in ('record-discard', 'record-stop'):
            with self.subTest(action=action), self.assertRaisesRegex(ValueError, 'recording changed'):
                self.board.handle(action, dict(expectedCaptureId='stale'))
        self.assertEqual(self.board.record_id, ident)
        self.board.handle('record-discard', dict(expectedCaptureId=ident))
        self.assertIsNone(self.board.record_id)

    def test_controller_rechecks_route_after_native_open(self):
        call = self.board.call

        def change(op, **data):
            if op == 'route' and data['on']:
                self.e.publish_direct('Waiting for Windows Audio.')
            return call(op, **data)

        self.board.call = change
        with self.assertRaisesRegex(ValueError, 'changed while connecting'):
            self.route(self.start)
        self.assertEqual([r['on'] for r in self.starts], [True, False])
        self.assertIsNone(self.board.route_input)

    def test_route_start_cannot_overlap_a_device_change_already_in_progress(self):
        with self.e.lock:
            with self.assertRaisesRegex(ValueError, 'settings are changing'):
                self.route(self.start)
        self.assertFalse(self.starts)

    def test_unconfirmed_helper_disconnect_ends_the_stale_sender(self):
        self.route(self.start)
        with patch.object(self.board, 'call', return_value={'route': False, 'mic': True}), \
                patch.object(self.board, 'close', wraps=self.board.close) as close:
            self.board.disconnect_unsafe()
            close.assert_called_once_with(force=True)
        self.assertIsNone(self.board.route_input)
        self.assertFalse(self.board.chat_active)

    def test_deferred_disconnect_cannot_stop_a_newer_route(self):
        self.route(self.start)
        self.e.publish_direct('Reconnecting.')
        with patch.object(server.threading, 'Thread') as task:
            server.protect_soundboard_mic()
            server.protect_soundboard_mic()
            task.assert_called_once()
        self.e.publish_direct()
        newer = self.route(self.start)
        task.call_args.kwargs['target']()
        self.assertEqual(newer['routeId'], self.board.route_id)
        self.assertEqual(self.board.route_input, self.id)
        self.assertFalse(self.board.disconnecting)

    def test_lost_processing_disconnects_off_mixer_thread_even_if_the_window_is_closed(self):
        self.route(self.start)
        self.e._live_mixer = None
        entered, release, finished = threading.Event(), threading.Event(), threading.Event()
        call = self.board.call

        def stop(op, **data):
            if op == 'route' and not data['on']:
                entered.set()
                release.wait(3)
                finished.set()
            return call(op, **data)

        self.board.call = stop
        try:
            server.protect_soundboard_mic()
            self.assertTrue(entered.wait(1))
            self.assertFalse(finished.is_set())
            self.e.handle('/api/mixer', dict(micMute=True))
            self.assertTrue(self.e.current['mute'])
            self.assertFalse(finished.is_set())
        finally:
            release.set()
        self.assertTrue(finished.wait(1))
        with self.board.lock:
            self.assertFalse(self.board.chat_active)
            self.assertIsNone(self.board.route_input)
            self.assertIn('Chat disconnected', self.board.notice)


class LibraryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.board = soundboard.Soundboard(APP, self.tmp.name)

    def tearDown(self):
        self.board.close()
        self.tmp.cleanup()

    def add(self):
        self.board.add_file('voice.wav', tone())
        return self.board.clips[-1]

    def test_import_trim_loop_fx_survive_restart_and_original_is_kept(self):
        clip = self.add()
        self.board.handle('update', dict(id=clip['id'], start=.1, end=.6, loop=True, hotkey=3, fx={'pitch':-5,'robot':.6}))
        original = self.board.root / clip['file']
        self.assertEqual(original.read_bytes(), tone())
        self.board.close()
        reopened = soundboard.Soundboard(APP, self.tmp.name)
        try:
            self.assertEqual(reopened.clips[0]['fx']['pitch'], -5)
            self.assertTrue(reopened.clips[0]['loop'])
            self.assertFalse(reopened.snapshot()['status']['route'])
            reopened.handle('remove', {'id':clip['id']})
            self.assertTrue(original.exists())
            self.assertEqual(reopened.clips, [])
        finally:
            reopened.close()

    def test_invalid_upload_never_enters_library(self):
        for name, data in [('x.exe',b'bad'),('x.wav',b'not audio'),('x.wav',b'')]:
            with self.subTest(name=name, data=data):
                with self.assertRaises(ValueError):self.board.add_file(name,data)
        self.assertEqual(self.board.clips,[])
        self.assertEqual(list(self.board.root.glob('*.wav')),[])

    def test_invalid_trim_nonfinite_and_hotkey_conflict_preserve_saved_clip(self):
        a=self.add(); b=self.add()
        self.board.handle('update',{'id':a['id'],'hotkey':2})
        before=self.board.meta.read_bytes()
        for bad in ({'hotkey':2},{'start':.8,'end':.3},{'fx':{'pitch':math.nan}},{'loop':'true'}):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):self.board.handle('update',{'id':b['id'],**bad})
                self.assertEqual(self.board.meta.read_bytes(),before)

    def test_damaged_library_is_kept_aside_and_the_board_recovers(self):
        clip = self.add()
        self.board.close()
        soundboard.Soundboard(APP, self.tmp.name).close()  # a start that saw the library load fine keeps a copy
        for raw in ('{broken', '[]', 'null', '{"clips":"bad"}'):
            with self.subTest(raw=raw):
                self.board.meta.write_text(raw, encoding='utf-8')
                board = soundboard.Soundboard(APP, self.tmp.name)
                try:
                    self.assertEqual([c['id'] for c in board.clips], [clip['id']])  # back from the last good copy
                    self.assertTrue(any(f.read_text('utf-8') == raw for f in board.root.glob('library.broken-*.json')))
                    self.assertIn('damaged', board.snapshot()['error'])
                    self.assertIsNone(board.snapshot()['error'])                    # said once, not every second
                    self.assertTrue((board.root / clip['file']).is_file())          # the audio is never touched
                finally:
                    board.close()
        board = soundboard.Soundboard(APP, self.tmp.name)
        try:
            board.add_file('more.wav', tone())                                      # and the board works again
            self.assertEqual(len(json.loads(board.meta.read_text('utf-8'))['clips']), 2)
        finally:
            board.close()

    def test_damaged_library_without_an_earlier_copy_starts_empty_but_usable(self):
        self.board.meta.write_text('{broken', encoding='utf-8')
        board = soundboard.Soundboard(APP, self.tmp.name)
        try:
            self.assertEqual(board.clips, [])
            self.assertIn('starts empty', board.notice)
            board.add_file('first.wav', tone())
            self.assertEqual(len(board.clips), 1)
            self.assertEqual([f.read_text('utf-8') for f in board.root.glob('library.broken-*.json')], ['{broken'])
        finally:
            board.close()

    def test_write_failure_rolls_back_update(self):
        clip=self.add()
        with patch.object(self.board,'save',side_effect=OSError('disk full')):
            with self.assertRaises(OSError):self.board.handle('update',{'id':clip['id'],'name':'Changed'})
        self.assertEqual(clip['name'],'voice')

    def test_speakers_and_virtual_input_feedback_rejected(self):
        devices={'outputs':[{'id':'speaker','name':'Headphones'},{'id':'cable','name':'CABLE Input'}],
                 'inputs':[{'id':'virtual','name':'CABLE Output'}]}
        with patch.object(self.board,'call',return_value=devices):
            with self.assertRaisesRegex(ValueError,'virtual cable'):
                self.board.handle('route',{'on':True,'output':'speaker'})
            with self.assertRaisesRegex(ValueError,'physical microphone'):
                self.board.handle('route',{'on':True,'output':'cable','input':'virtual','mic':True})

    def test_no_route_cannot_send(self):
        clip=self.add()
        with self.assertRaisesRegex(ValueError,'virtual cable'):
            self.board.handle('play',{'id':clip['id']})

    def test_hear_sent_setting_persists_and_rejects_virtual_headphones(self):
        devices = {'outputs':[{'id':'headphones','name':'Headphones'}, {'id':'cable','name':'CABLE Input'}], 'inputs':[]}
        with patch.object(self.board, 'call', return_value=devices):
            for output in ('cable', 'missing', 'default'):
                with self.assertRaisesRegex(ValueError, 'headphones'):
                    self.board.handle('listen', {'on':True, 'output':output})
            with self.assertRaises(ValueError):
                self.board.handle('listen', {'on':'yes', 'output':'headphones'})
            self.board.handle('listen', {'on':True, 'output':'headphones'})
        reopened = soundboard.Soundboard(APP, self.tmp.name)
        try:
            self.assertTrue(reopened.listen)
            self.assertEqual(reopened.listen_output, 'headphones')
            self.assertTrue(reopened.snapshot()['listen'])
            self.assertFalse(reopened.snapshot()['status']['route'])
        finally:
            reopened.close()

    def test_hear_sent_disk_failure_preserves_setting(self):
        devices = {'outputs':[{'id':'headphones','name':'Headphones'}], 'inputs':[]}
        with patch.object(self.board, 'call', return_value=devices), patch.object(self.board, 'save', side_effect=OSError('disk full')):
            with self.assertRaises(OSError):
                self.board.handle('listen', {'on':True, 'output':'headphones'})
        self.assertFalse(self.board.listen)
        self.assertEqual(self.board.listen_output, '')

    def test_committed_import_survives_helper_refresh_failure(self):
        with patch.object(self.board, 'configure', side_effect=ValueError('helper disconnected')):
            with self.assertRaises(ValueError):
                self.add()
        saved = json.loads(self.board.meta.read_text('utf-8'))['clips'][0]
        self.assertTrue((self.board.root / saved['file']).is_file())
        self.assertEqual((self.board.root / saved['file']).read_bytes(), tone())

    def test_recording_marker_survives_restart_until_commit(self):
        board = self.board
        audio = tone()

        def start(op, **args):
            if op == 'record-start':
                self.assertEqual(json.loads(board.pending.read_bytes()), Path(args['path']).stem)
                Path(args['path']).write_bytes(audio)

        with patch.object(board, 'call', side_effect=start), patch.object(board, 'snapshot'):
            board.handle('record-start', dict(output='private-device'))
        ident = board.record_id
        marker = board.pending.read_bytes()
        self.assertNotIn(b'private-device', marker)
        board.close()
        recovered = soundboard.Soundboard(APP, self.tmp.name)
        self.addCleanup(recovered.close)
        self.assertEqual(recovered.record_id, ident)
        self.assertIsNone(recovered.proc)
        self.assertIsNone(recovered.capture_output)
        self.assertTrue(recovered.snapshot()['pendingRecording'])
        with patch.object(recovered, 'save', side_effect=OSError('disk full')), self.assertRaises(OSError):
            recovered.handle('record-stop', {})
        self.assertEqual(recovered.pending.read_bytes(), marker)
        result = recovered.handle('record-stop', {})
        self.assertFalse(result['pendingRecording'])
        self.assertFalse(board.pending.exists())
        self.assertEqual([c['id'] for c in result['clips']], [ident])
        self.assertEqual((board.root / (ident + '.wav')).read_bytes(), audio)
        # Simulate an exit between committing the library and removing the marker.
        board.pending.write_bytes(marker)
        again = soundboard.Soundboard(APP, self.tmp.name)
        self.assertIsNone(again.record_id)
        self.assertEqual(len(again.clips), 1)

    def test_interrupted_start_does_not_lose_audio_or_create_a_phantom_capture(self):
        board = self.board
        with patch.object(board, 'write_atomic', side_effect=OSError('locked')), \
                patch.object(board, 'call') as native, self.assertRaises(OSError):
            board.handle('record-start', {})
        native.assert_not_called()
        with patch.object(board, 'call', side_effect=ValueError('device lost')), self.assertRaises(ValueError):
            board.handle('record-start', {})
        self.assertIsNone(board.record_id)
        self.assertFalse(board.pending.exists())

        def interrupted(op, **args):
            Path(args['path']).write_bytes(b'')
            raise ValueError('lost after starting')

        with patch.object(board, 'call', side_effect=interrupted), self.assertRaises(ValueError):
            board.handle('record-start', {})
        empty = board.root / (board.record_id + '.wav')
        recovered = soundboard.Soundboard(APP, self.tmp.name)
        self.addCleanup(recovered.close)
        self.assertEqual(recovered.record_id, board.record_id)
        with patch.object(Path, 'unlink', side_effect=OSError('locked')), self.assertRaises(OSError):
            recovered.handle('record-discard', {})
        self.assertIsNotNone(recovered.record_id)
        self.assertFalse(recovered.handle('record-discard', {})['pendingRecording'])
        self.assertTrue(empty.is_file())
        self.assertFalse(board.pending.exists())
        self.assertIsNone(soundboard.Soundboard(APP, self.tmp.name).record_id)

    def test_bad_capture_marker_never_opens_a_device_or_follows_a_path(self):
        (Path(self.tmp.name) / 'outside.wav').write_bytes(tone())
        for marker in (b'{', b'"../outside"', b'{}', b'0' * 2048, b'"' + b'a' * 32 + b'"'):
            self.board.pending.write_bytes(marker)
            recovered = soundboard.Soundboard(APP, self.tmp.name)
            self.assertIsNone(recovered.record_id)
            self.assertIsNone(recovered.proc)

    def test_helper_timeout_clears_only_transient_state(self):
        board = self.board
        board.proc = proc = Mock()
        proc.poll.return_value = None
        board.route_input, board.mic_fx_id = 'mic', 'clip'
        board.chat_active = True
        board.record_id = 'pending'
        board.commands = soundboard.queue.Queue()
        with patch.object(soundboard, 'COMMAND_TIMEOUT', .02), self.assertRaisesRegex(ValueError, 'timed out'):
            board.call('status')
        proc.kill.assert_called_once()
        self.assertIsNone(board.proc)
        self.assertFalse(board.chat_active)
        self.assertIsNone(board.route_input)
        self.assertIsNone(board.mic_fx_id)
        self.assertEqual(board.record_id, 'pending')

    def test_recording_save_failure_can_be_retried(self):
        self.board.record_id = 'recording-test'
        path = self.board.root / 'recording-test.wav'
        path.write_bytes(tone())
        with patch.object(self.board, 'save', side_effect=OSError('disk full')):
            with self.assertRaises(OSError):
                self.board.handle('record-stop', {})
        self.assertEqual(self.board.record_id, 'recording-test')
        self.assertTrue(path.exists())
        result = self.board.handle('record-stop', {})
        self.assertFalse(result['pendingRecording'])
        self.assertEqual(len(result['clips']), 1)

    def test_empty_recording_can_be_discarded_and_original_kept(self):
        self.board.record_id = 'empty'
        path = self.board.root / 'empty.wav'
        path.write_bytes(b'')
        with self.assertRaises(ValueError):
            self.board.handle('record-stop', {})
        self.assertTrue(self.board.record_id)
        self.assertFalse(self.board.handle('record-discard', {})['pendingRecording'])
        self.assertTrue(path.exists())

    def test_starter_pack_is_playable_and_idempotent_after_rename(self):
        first = self.board.handle('starter-pack', {})
        self.assertEqual(len(first['clips']), 6)
        self.board.handle('update', {'id':first['clips'][0]['id'], 'name':'My horn', 'favorite':True})
        second = self.board.handle('starter-pack', {})
        self.assertEqual(len(second['clips']), 6)
        self.assertTrue(second['clips'][0]['favorite'])
        for c in second['clips']:
            self.assertAlmostEqual(c['duration'], 1.8)
            self.assertGreater((self.board.root / c['file']).stat().st_size, 1000)

    def test_snapshot_is_independent_of_future_edits(self):
        clip = self.add()
        before = self.board.snapshot()
        self.board.handle('update', {'id':clip['id'], 'name':'New', 'favorite':True})
        self.assertEqual(before['clips'][0]['name'], 'voice')
        self.assertFalse(before['clips'][0]['favorite'])

    def test_fractional_shortcuts_and_non_boolean_favorites_rejected(self):
        clip = self.add()
        for patch_data in ({'hotkey':1.5}, {'favorite':'yes'}):
            with self.assertRaises(ValueError):
                self.board.handle('update', {'id':clip['id'], **patch_data})

    def test_pending_recording_reserves_a_slot_through_save_and_reload(self):
        board = self.board
        # Generate unique metadata using one short fixture instead of 99 live imports.
        clip = self.add()
        board.clips = [dict(clip, id=str(n)) for n in range(soundboard.MAX_CLIPS - 1)]
        board.record_id = 'pending'
        (board.root / 'pending.wav').write_bytes(tone())
        with self.assertRaisesRegex(ValueError, 'limit'):
            board.add_file('extra.wav', tone())
        with self.assertRaisesRegex(ValueError, 'limit'):
            board.handle('starter-pack', {})
        result = board.handle('record-stop', {})
        self.assertEqual(len(result['clips']), soundboard.MAX_CLIPS)
        self.assertFalse(result['pendingRecording'])
        reopened = soundboard.Soundboard(APP, self.tmp.name)
        self.assertEqual(len(reopened.clips), soundboard.MAX_CLIPS)
        self.assertEqual(reopened.clips[-1]['id'], 'pending')
        with self.assertRaisesRegex(ValueError, 'limit'):
            reopened.add_file('extra.wav', tone())
        # Also recover a file produced before this fix, with one extra capture.
        board.clips.append(dict(clip, id='overflow'))
        board.save()
        legacy = soundboard.Soundboard(APP, self.tmp.name)
        self.assertEqual(len(legacy.clips), soundboard.MAX_CLIPS + 1)
        with self.assertRaisesRegex(ValueError, 'limit'):
            legacy.add_file('extra.wav', tone())

    def test_pack_import_preflights_capacity_and_rolls_back_all_files(self):
        board = self.board
        with patch.object(soundboard, 'MAX_CLIPS', 5):
            with self.assertRaisesRegex(ValueError, 'limit'):
                board.handle('starter-pack', {})
        self.assertEqual(list(board.root.iterdir()), [])
        with patch.object(soundboard, 'starter_audio', return_value=tone()), \
                patch.object(board, 'save', side_effect=OSError('disk full')):
            with self.assertRaises(OSError):
                board.handle('starter-pack', {})
        self.assertEqual(board.clips, [])
        self.assertEqual(list(board.root.iterdir()), [])

    def test_minimum_trim_and_blank_name_have_stable_values(self):
        clip = self.add()
        self.board.handle('update', dict(id=clip['id'], name='   ', start=.28, end=.29))
        restored = soundboard.Soundboard(APP, self.tmp.name)
        self.assertEqual(len(restored.clips), 1)
        self.assertEqual(restored.clips[0]['name'], 'Clip')
        self.assertEqual(restored.clips[0]['end'], .29)
        with self.assertRaisesRegex(ValueError, '0.01 seconds'):
            self.board.handle('update', dict(id=clip['id'], start=.28, end=.289))

    def test_mic_effects_follow_clip_and_reset_on_removal_or_disconnect(self):
        board = self.board
        clip = self.add()
        live = dict(route=True, mic=True)
        with patch.object(board, 'call', return_value=live) as call:
            result = board.handle('micfx', {'id': clip['id']})
            self.assertEqual(result['micFxId'], clip['id'])
            self.assertEqual(board.snapshot()['micFxId'], clip['id'])
            board.handle('update', {'id': clip['id'], 'fx': {'pitch': -5}})
            call.assert_any_call('micfx', fx=soundboard.effects({'pitch': -5}))
            live['route'] = False
            self.assertIsNone(board.snapshot()['micFxId'])
            with self.assertRaisesRegex(ValueError, 'microphone'):
                board.handle('micfx', {'id': clip['id']})
            live['route'] = True
            board.handle('micfx', {'id': clip['id']})
            removed = board.handle('remove', {'id': clip['id']})
            call.assert_any_call('micfx', fx=soundboard.effects({'volume': 1}))
            self.assertIsNone(removed['micFxId'])

    def test_invalid_preview_flag_never_sends_to_chat(self):
        with patch.object(self.board, 'call') as call:
            with self.assertRaisesRegex(ValueError, 'preview'):
                self.board.handle('play', {'id': 'a', 'preview': 'true'})
            call.assert_not_called()

    def test_hung_window_reveal_cannot_block_audio_settings(self):
        entered,release=threading.Event(),threading.Event()
        fake=SimpleNamespace(lock=threading.Lock())
        def hung_window():
            entered.set();release.wait(2);return True
        with patch.object(server,'show_existing_window',side_effect=hung_window):
            try:
                start=time.monotonic()
                self.assertEqual(server.MicControl.handle(fake,'/api/open-window',{}),{'ok':True})
                self.assertLess(time.monotonic()-start,.5)
                self.assertTrue(entered.wait(1))
                self.assertTrue(fake.lock.acquire(timeout=.1))
                fake.lock.release()
            finally:release.set()


if __name__ == '__main__':unittest.main()
