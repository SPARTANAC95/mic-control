"""Soundboard library/API validation. Temporary files only; no live mic recording."""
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
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import soundboard
import server

APP = Path(__file__).resolve().parent.parent


def tone():
    stream = io.BytesIO()
    with wave.open(stream, 'wb') as wav:
        wav.setparams((1, 2, 48000, 0, 'NONE', 'not compressed'))
        wav.writeframes(b''.join(struct.pack('<h', int(3000 * math.sin(i * math.tau * 440 / 48000))) for i in range(48000)))
    return stream.getvalue()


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
