"""Persistent sound library and supervised native audio worker. No changes to APO settings."""
import copy
import io
import json
import math
import os
from pathlib import Path
import queue
import subprocess
import threading
import time
import uuid
import wave
from array import array

MAX_UPLOAD = 25 * 1024 * 1024
MAX_CLIPS = 100
EXTENSIONS = {'.wav', '.mp3', '.m4a', '.aac', '.flac', '.aiff', '.aif', '.wma'}
DEFAULT_FX = dict(volume=.7, pitch=0, robot=0, echo=0, reverb=0, drive=0, telephone=False)

STARTER_SOUNDS = ('Air horn', 'Fail slide', 'Censor beep', 'Level up', 'Crickets', 'Suspense')


def starter_audio(name):
    """Original synthesized reaction sounds; no downloads or external codecs."""
    rate = 48000
    duration = 1.8
    samples = array('h')
    for i in range(int(rate * duration)):
        t = i / rate
        fade = min(1, t / .015, (duration - t) / .06)
        if name == 'Air horn':
            x = (math.sin(math.tau * 220 * t) + .5 * math.sin(math.tau * 277 * t)
                 + .3 * math.sin(math.tau * 440 * t)) / 1.8
            x *= 1 if t % .6 < .42 else 0
        elif name == 'Fail slide':
            x = math.sin(math.tau * (420 * t - 85 * t * t)) * (1 - t / duration)
        elif name == 'Censor beep':
            x = math.sin(math.tau * 1000 * t) * (1 if t % .6 < .35 else 0)
        elif name == 'Level up':
            notes = (523.25, 659.25, 783.99, 1046.5)
            x = math.sin(math.tau * notes[min(3, int(t / .3))] * t) * math.exp(-4 * (t % .3))
        elif name == 'Crickets':
            x = math.sin(math.tau * 3800 * t) * max(0, math.sin(math.tau * 18 * t)) ** 6
            x *= 1 if t % .7 < .3 else 0
        else:
            x = (math.sin(math.tau * 110 * t) + math.sin(math.tau * 116 * t)) / 2
            x *= t / duration
        samples.append(int(10000 * fade * x))
    stream = io.BytesIO()
    with wave.open(stream, 'wb') as wav:
        wav.setparams((1, 2, rate, 0, 'NONE', 'not compressed'))
        wav.writeframes(samples.tobytes())
    return stream.getvalue()


def number(value, lo, hi):
    if isinstance(value, bool) or not isinstance(value, (float, int)):
        raise ValueError('Expected a number.')
    try:
        if not math.isfinite(value):
            raise ValueError('Expected a finite number.')
    except OverflowError as exc:
        raise ValueError('Number too large.') from exc
    return min(hi, max(lo, value))


def effects(raw):
    if not isinstance(raw, dict):
        raise ValueError('Invalid effects.')
    result = DEFAULT_FX.copy()
    for key in result:
        if key not in raw:
            continue
        if key == 'telephone':
            if not isinstance(raw[key], bool):
                raise ValueError('Telephone must be on or off.')
            result[key] = raw[key]
        else:
            result[key] = number(raw[key], -12 if key == 'pitch' else 0, 12 if key == 'pitch' else 1)
    return result


class Soundboard:
    def __init__(self, app_dir, data_dir):
        self.root = Path(data_dir) / 'soundboard-data'
        self.root.mkdir(parents=True, exist_ok=True)
        self.meta = self.root / 'library.json'
        self.exe = Path(app_dir) / 'soundboard' / 'bin' / 'MicSoundboard.exe'
        self.lock = threading.RLock()
        self.proc = None
        self.responses = queue.Queue()
        self.clips = []
        self.hotkeys = False
        self.listen = False
        self.listen_output = ''
        self.record_id = None
        self.mic_fx_id = None  # Only live while the native microphone route is active.
        self.devices = dict(inputs=[], outputs=[])
        self.devices_at = 0
        self.notice = None  # shown once in the window after a recovery
        self.load()

    def parse(self, data):
        """(clips, hotkeys, listen, listen output) from library metadata, or an exception when it isn't valid."""
        # Older versions could add one pending capture to an already full board.
        # Keep it accessible so the user can remove a pad without losing the rest.
        if not isinstance(data, dict) or not isinstance(data.get('clips'), list) or len(data['clips']) > MAX_CLIPS + 1:
            raise ValueError('Invalid library metadata')
        listen_output = data.get('listenOutput', '')
        clips = []
        for clip in data['clips']:
            if not isinstance(clip, dict):
                raise ValueError('Invalid clip metadata')
            name = clip['file']
            if not isinstance(name, str) or not isinstance(clip.get('id'), str) or not clip['id']:
                raise ValueError('Invalid clip identity')
            if any(c['id'] == clip['id'] for c in clips):
                raise ValueError('Duplicate clip identity')
            if number(clip['duration'], .01, 120) != clip['duration']:
                raise ValueError('Invalid clip duration')
            if Path(name).name != name or '/' in name or '\\' in name:
                raise ValueError('Invalid clip file')
            if (self.root / name).is_file():
                clips.append({**clip, **self.clean(clip, clip)})
        return clips, data.get('hotkeys') is True, data.get('listen') is True, listen_output if isinstance(listen_output, str) else ''

    def load(self):
        """library.json, or the last copy that loaded fine when the file is damaged (a write cut short, a hand
        edit). The damaged file is kept next to it and the audio files are never touched, so nothing is lost
        and the board keeps working."""
        backup = self.meta.with_name('library.backup.json')
        for path in (self.meta, backup):
            if not path.exists():
                continue
            try:
                self.clips, self.hotkeys, self.listen, self.listen_output = self.parse(json.loads(path.read_text('utf-8-sig')))
            except (OSError, ValueError, KeyError, TypeError, RecursionError) as exc:
                if path == self.meta:
                    broken = self.meta.with_name(f"library.broken-{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:8]}.json")
                    try:
                        os.replace(self.meta, broken)  # out of the way, so the next save can't overwrite it
                    except OSError:
                        pass
                    self.notice = (f'Your sound library file was damaged ({exc}). It was kept as {broken.name}, '
                                   'and your audio files are untouched.')
                continue
            if path == self.meta:
                try:
                    backup.write_bytes(self.meta.read_bytes())  # this one loads: the new last good copy
                except OSError:
                    pass
            else:
                self.notice = (self.notice or 'Your sound library file was missing.') + ' The board was restored from the last good copy.'
            return
        if self.notice:
            self.notice += ' There was no earlier copy, so the board starts empty: add your sounds again.'

    def save(self):
        tmp = self.meta.with_suffix('.tmp')
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(dict(clips=self.clips, hotkeys=self.hotkeys, listen=self.listen, listenOutput=self.listen_output), f, indent=2)
            f.flush()
            os.fsync(f.fileno())  # after a power cut the library is the old one or the new one, never an empty file
        os.replace(tmp, self.meta)

    def start(self):
        if self.proc and self.proc.poll() is None:
            return
        if not self.exe.exists():
            raise ValueError('Soundboard helper is missing. Build soundboard/Soundboard.csproj first.')
        self.mic_fx_id = None
        self.responses = queue.Queue()
        self.proc = subprocess.Popen([str(self.exe)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, text=True, encoding='utf-8', bufsize=1, creationflags=0x08000000)
        def read(proc, replies):
            try:
                for line in proc.stdout:
                    try:
                        replies.put(json.loads(line))
                    except ValueError:
                        pass
            finally:
                replies.put({'error': 'Soundboard audio engine stopped. Try again.'})
        threading.Thread(target=read, args=(self.proc, self.responses), daemon=True).start()
        self.call('configure', clips=self.native_clips(), hotkeys=self.hotkeys,
                  listen=self.listen, listenOutput=self.listen_output, started=True)

    def call(self, op, started=False, **data):
        if not started:
            self.start()
        request = uuid.uuid4().hex
        try:
            self.proc.stdin.write(json.dumps(dict(request=request, op=op, **data)) + '\n')
            self.proc.stdin.flush()
            reply = self.responses.get(timeout=15)
            if reply.get('request') != request:
                raise OSError(reply.get('error', 'Soundboard response was interrupted.'))
            if 'error' in reply:
                raise ValueError(reply['error'])
            return reply['result']
        except (BrokenPipeError, OSError, queue.Empty) as exc:
            self.close()
            raise ValueError('Soundboard engine disconnected or timed out. Retry the action.') from exc

    def native_clips(self):
        return [dict(id=c['id'], path=str(self.root / c['file']), start=c['start'], end=c['end'],
                     loop=c['loop'], hotkey=c['hotkey'], fx=c['fx']) for c in self.clips]

    def configure(self):
        return self.call('configure', clips=self.native_clips(), hotkeys=self.hotkeys,
                         listen=self.listen, listenOutput=self.listen_output)

    def snapshot(self, refresh=False):
        with self.lock:
            status = self.call('status')
            if not status.get('route') or not status.get('mic'):
                self.mic_fx_id = None
            if refresh or time.monotonic() - self.devices_at > 15:
                self.devices = self.call('devices')
                self.devices_at = time.monotonic()
            notice, self.notice = self.notice, None  # said once; it stays on screen until the next action
            return dict(clips=copy.deepcopy(self.clips), hotkeys=self.hotkeys, devices=self.devices, status=status,
                        listen=self.listen, listenOutput=self.listen_output,
                        pendingRecording=bool(self.record_id), micFxId=self.mic_fx_id, error=notice)

    def clean(self, data, clip):
        name = str(data.get('name', clip.get('name', 'Clip'))).strip()[:80] or 'Clip'
        start = number(data.get('start', clip.get('start', 0)), 0, clip['duration'])
        end = number(data.get('end', clip.get('end', clip['duration'])), 0, clip['duration'])
        if end - start < .01 - 1e-12:  # e.g. 0.29 - 0.28 is just below .01 in binary
            raise ValueError('End must be at least 0.01 seconds after start.')
        loop = data.get('loop', clip.get('loop', False))
        if not isinstance(loop, bool):
            raise ValueError('Loop must be on or off.')
        hotkey = number(data.get('hotkey', clip.get('hotkey', 0)), 0, 9)
        if hotkey != int(hotkey):
            raise ValueError('Choose a whole-number shortcut from 0 to 9.')
        favorite = data.get('favorite', clip.get('favorite', False))
        if not isinstance(favorite, bool):
            raise ValueError('Favorite must be on or off.')
        return dict(name=name, start=start, end=end, loop=loop, hotkey=int(hotkey),
                    favorite=favorite, fx=effects(data.get('fx', clip.get('fx', DEFAULT_FX))))

    def check_capacity(self, count=1):
        # Reserve one slot from record-start through failed saves and retries.
        if count and len(self.clips) + int(bool(self.record_id)) + count > MAX_CLIPS:
            raise ValueError(f'Library limit is {MAX_CLIPS} clips. Remove a sound to make room.')

    def add_file(self, filename, blob):
        with self.lock:
            self.check_capacity()
            ext = Path(filename).suffix.lower()
            if ext not in EXTENSIONS:
                raise ValueError('Use WAV, MP3, M4A, AAC, FLAC, AIFF or WMA.')
            if not blob or len(blob) > MAX_UPLOAD:
                raise ValueError('Choose an audio file under 25 MB.')
            ident = uuid.uuid4().hex
            path = self.root / (ident + ext)
            try:
                path.write_bytes(blob)
                self.finish_file(ident, path, Path(filename).stem)
                return self.snapshot()
            except Exception:
                # A failed helper refresh after save must not delete committed audio.
                if not any(c['id'] == ident for c in self.clips):
                    path.unlink(missing_ok=True)
                raise

    def probe_clip(self, ident, path, name):
        duration = self.call('probe', path=str(path))['duration']
        if number(duration, .01, 120) != duration:
            raise ValueError('Clip duration must be between 0.01 and 120 seconds.')
        return dict(id=ident, file=path.name, duration=duration, name=name.strip()[:80] or 'Clip', start=0,
                    end=duration, loop=False, hotkey=0, favorite=False, fx=DEFAULT_FX.copy())

    def finish_file(self, ident, path, name):
        clip = self.probe_clip(ident, path, name)
        self.clips.append(clip)
        try:
            self.save()
        except Exception:
            self.clips.remove(clip)
            raise
        self.configure()

    def add_pack(self):
        missing = [name for name in STARTER_SOUNDS if not any(c.get('builtin') == name for c in self.clips)]
        if not missing:
            return
        self.check_capacity(len(missing))
        # Commit the whole pack together. A failed probe or write should not leave
        # orphan files, half a pack, or a running helper with uncommitted clips.
        previous = len(self.clips)
        paths = []
        try:
            for name in missing:
                ident = uuid.uuid4().hex
                path = self.root / (ident + '.wav')
                paths.append(path)
                path.write_bytes(starter_audio(name))
                self.clips.append(dict(self.probe_clip(ident, path, name), builtin=name))
            self.save()
        except Exception:
            del self.clips[previous:]
            for path in paths:
                path.unlink(missing_ok=True)
            raise
        self.configure()

    def handle(self, action, data):
        with self.lock:
            if action == 'starter-pack':
                self.add_pack()
            elif action == 'update':
                clip = next((c for c in self.clips if c['id'] == data.get('id')), None)
                if not clip:
                    raise ValueError('Clip not found.')
                clean = self.clean(data, clip)
                if clean['hotkey'] and any(c['id'] != clip['id'] and c['hotkey'] == clean['hotkey'] for c in self.clips):
                    raise ValueError('That hotkey already belongs to another clip.')
                old = clip.copy()
                clip.update(clean)
                try:
                    self.save()
                except Exception:
                    clip.update(old)
                    raise
                self.configure()
                if self.mic_fx_id == clip['id'] and 'fx' in data:
                    self.call('micfx', fx=clip['fx'])
            elif action == 'remove':
                clip = next((c for c in self.clips if c['id'] == data.get('id')), None)
                if not clip:
                    raise ValueError('Clip not found.')
                self.call('stop', id=clip['id'])
                previous = self.clips[:]
                self.clips.remove(clip)
                try:
                    self.save()
                except Exception:
                    self.clips = previous
                    raise
                if self.mic_fx_id == clip['id']:
                    self.call('micfx', fx=effects({'volume': 1}))
                    self.mic_fx_id = None
                self.configure()
                # Keep original audio on disk. Only remove it from the board.
            elif action == 'hotkeys':
                if not isinstance(data.get('on'), bool):
                    raise ValueError('Hotkeys must be on or off.')
                previous = self.hotkeys
                self.hotkeys = data['on']
                try:
                    self.save()
                except Exception:
                    self.hotkeys = previous
                    raise
                self.configure()
            elif action == 'listen':
                if not isinstance(data.get('on'), bool) or not isinstance(data.get('output', ''), str):
                    raise ValueError('Choose a listening device and turn listening on or off.')
                output = data.get('output', '')
                if data['on']:
                    devices = self.call('devices')
                    target = next((d for d in devices['outputs'] if d['id'] == output), None)
                    if not target or any(s in target['name'].lower() for s in ('cable', 'virtual', 'voicemeeter')):
                        raise ValueError('Choose your headphones for Hear sent sounds, not a virtual cable.')
                previous = self.listen, self.listen_output
                self.listen, self.listen_output = data['on'], output
                try:
                    self.save()
                except Exception:
                    self.listen, self.listen_output = previous
                    raise
                self.configure()
            elif action == 'route':
                if not isinstance(data.get('on'), bool) or not isinstance(data.get('mic', False), bool):
                    raise ValueError('Choose whether to enable chat output and the microphone.')
                if data.get('on') is True:
                    if self.record_id:
                        raise ValueError('Save your recording before sending to voice chat.')
                    output = str(data.get('output', ''))
                    input_id = str(data.get('input', ''))
                    devices = self.call('devices')
                    target = next((d for d in devices['outputs'] if d['id'] == output), None)
                    if not target or not any(s in target['name'].lower() for s in ('cable', 'virtual', 'voicemeeter')):
                        raise ValueError('Choose a virtual cable output, not headphones or speakers.')
                    source = next((d for d in devices['inputs'] if d['id'] == input_id), None)
                    if data.get('mic') and (not source or any(s in source['name'].lower() for s in ('cable', 'virtual', 'voicemeeter'))):
                        raise ValueError('Choose a physical microphone to avoid a feedback loop.')
                self.call('route', on=data.get('on') is True, output=str(data.get('output', '')),
                          input=str(data.get('input', '')), mic=data.get('mic') is True)
                self.mic_fx_id = None
            elif action == 'micfx':
                # The native route outlives the window. Return its live source on
                # every poll, so a reopened editor can see and turn off mic FX.
                ident = data.get('id')
                if ident is not None:
                    clip = next((c for c in self.clips if c['id'] == ident), None)
                    if not clip:
                        raise ValueError('Clip not found.')
                    state = self.call('micfx', fx=clip['fx'])
                    if not state.get('route') or not state.get('mic'):
                        raise ValueError('Enable voice-chat output with a microphone first.')
                else:
                    self.call('micfx', fx=effects(data.get('fx', {'volume': 1})))
                self.mic_fx_id = ident
            elif action in ('play', 'stop'):
                if action == 'play' and not isinstance(data.get('preview', False), bool):
                    raise ValueError('Choose whether to preview or send this clip.')
                self.call(action, id=str(data.get('id', '')), preview=data.get('preview') is True,
                          output=str(data.get('output', 'default')))
            elif action == 'record-start':
                if self.record_id:
                    raise ValueError('Save the current recording first.')
                self.check_capacity()
                ident = uuid.uuid4().hex
                self.call('record-start', output=str(data.get('output', 'default')), path=str(self.root / (ident + '.wav')))
                self.record_id = ident
            elif action == 'record-stop':
                if not self.record_id:
                    raise ValueError('No recording is waiting to be saved.')
                self.call('record-stop')
                ident = self.record_id
                try:
                    if not any(c['id'] == ident for c in self.clips):
                        self.finish_file(ident, self.root / (ident + '.wav'), 'Capture ' + time.strftime('%H-%M-%S'))
                finally:
                    if any(c['id'] == ident for c in self.clips):
                        self.record_id = None
                return self.snapshot()
            elif action == 'record-discard':
                self.call('record-stop')
                self.record_id = None  # Keep the original file for recovery.
            else:
                raise ValueError('Unknown soundboard action.')
            return self.snapshot()

    def close(self):
        with self.lock:
            if self.proc:
                try:
                    self.proc.stdin.close()
                    self.proc.wait(timeout=3)
                except (OSError, subprocess.TimeoutExpired):
                    self.proc.kill()
                    self.proc.wait(timeout=3)
                self.proc.stdout.close()
                self.proc = None
