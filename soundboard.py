"""Persistent sound library and supervised native audio worker. No changes to APO settings."""
import base64
from collections import OrderedDict
import copy
import io
import json
import math
import os
from pathlib import Path
import queue
import shutil
import subprocess
import threading
import time
import uuid
import wave
from array import array

MAX_UPLOAD = 25 * 1024 * 1024
MAX_CLIPS = 100
COMMAND_TIMEOUT = 15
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


def read_peaks(path, duration):
    """Compact time-domain envelope of the source, independent of trim, gain and effects."""
    # PCM pads are common. This path works without a codec install, including the
    # built-in pack. Keep every source channel, so a transient on the right counts.
    raw = None
    if path.suffix.lower() == '.wav':
        try:
            with wave.open(str(path), 'rb') as wav:
                channels = wav.getnchannels()
                if wav.getsampwidth() == 2 and channels in (1, 2) and wav.getnframes() <= 120 * 192000:
                    raw = wav.readframes(wav.getnframes())
        except (wave.Error, EOFError):
            pass
    if raw is None:
        # Same optional decoder as Sound Modes Player. Limit it to a local audio
        # file and 120 seconds. No sound device is opened by this analysis.
        ffmpeg = shutil.which('ffmpeg')
        if not ffmpeg:
            raise ValueError('No waveform decoder for this file. Install FFmpeg or use the time fields.')
        try:
            decoded = subprocess.run([ffmpeg, '-nostdin', '-v', 'error', '-threads', '1',
                '-protocol_whitelist', 'file,pipe', '-format_whitelist', 'wav,aiff,flac,mp3,mov,aac,asf',
                '-i', str(path), '-map', '0:a:0', '-t', '120', '-ar', '48000',
                '-af', 'aformat=channel_layouts=mono|stereo', '-c:a', 'pcm_s16le',
                '-f', 'wav', 'pipe:1'], capture_output=True, timeout=12,
                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        except subprocess.TimeoutExpired as exc:
            raise ValueError('Waveform analysis timed out. You can still use the time fields.') from exc
        if decoded.returncode:
            raise ValueError('No waveform for this format. You can still use the time fields.')
        # Keep mono sources mono. Expanding them to stereo reduces their
        # measured peak by about 3 dB and needlessly doubles the scan work.
        with wave.open(io.BytesIO(decoded.stdout), 'rb') as wav:
            channels = wav.getnchannels()
            raw = wav.readframes(120 * 48000)
    if not raw or len(raw) % (channels * 2):
        raise ValueError('This clip has no readable waveform.')
    samples = memoryview(raw).cast('h')  # Windows PCM16, little-endian
    frames = len(samples) // channels
    bins = min(frames, max(512, math.ceil(duration * 200)), 16384)
    envelope = bytearray(bins)
    highest = 0
    # At most 7.4 ms per bucket. Square-root scaling keeps low-level sounds
    # visible without normalizing away their relative volume.
    for i in range(bins):
        window = samples[(i * frames // bins) * channels:((i + 1) * frames // bins) * channels]
        peak = max(-min(window), max(window))
        highest = max(highest, peak)
        envelope[i] = round(255 * math.sqrt(peak / 32768))
    return dict(peaks=base64.b64encode(envelope).decode('ascii'),
                peakDb=round(20 * math.log10(highest / 32768), 1) if highest else None)


class Soundboard:
    def __init__(self, app_dir, data_dir):
        self.root = Path(data_dir) / 'soundboard-data'
        self.root.mkdir(parents=True, exist_ok=True)
        self.meta = self.root / 'library.json'
        self.pending = self.root / 'pending-capture.json'
        self.exe = Path(app_dir) / 'soundboard' / 'bin' / 'MicSoundboard.exe'
        self.lock = threading.RLock()
        self.sequence = 0
        self.proc = None
        self.commands = None
        self.responses = queue.Queue()
        self.clips = []
        self.hotkeys = False
        self.listen = False
        self.listen_output = ''
        self.record_id = None
        self.capture_output = None
        self.route_input = None
        self.route_id = uuid.uuid4().hex  # Changes even on reconnect to the same endpoint.
        self.disconnecting = False
        self.chat_active = False
        self.mic_fx_id = None  # Only live while the native microphone route is active.
        self.devices = dict(inputs=[], outputs=[])
        self.devices_at = 0
        self.notice = None  # shown once in the window after a recovery
        self.revision = uuid.uuid4().hex
        # Decoding can take longer than a hotkey or Stop request should wait.
        self.wave_lock = threading.Lock()
        self.wave_cache = OrderedDict()
        self.load()
        self.recover_capture()

    def recover_capture(self):
        """Recover the Save/Discard choice only. Never reopen an audio device."""
        try:
            with self.pending.open('rb') as file:
                marker = file.read(129)
            if len(marker) > 128:
                return
            ident = json.loads(marker)
            if not isinstance(ident, str) or uuid.UUID(ident).hex != ident:
                return
            path = self.root / (ident + '.wav')
            if not path.is_file() or path.is_symlink():
                return
            if any(c['id'] == ident or c['file'].lower() == path.name for c in self.clips):
                return  # The library commit survived but clearing the marker did not.
            self.record_id = ident
            self.notice = ((self.notice or '') + ' A recording is waiting. Save or discard it to continue.').strip()
        except (OSError, ValueError, RecursionError):
            pass

    def clear_capture(self, *, committed=False):
        try:
            self.pending.unlink(missing_ok=True)
        except OSError:
            if not committed:
                raise  # A failed discard must keep the Save/Discard choice available.
            # A committed clip is authoritative. Recovery also checks the library.
            self.notice = 'Your clip was saved. Its recording marker could not be removed.'
        self.record_id = self.capture_output = None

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
                content = path.read_bytes()
                self.clips, self.hotkeys, self.listen, self.listen_output = self.parse(json.loads(content.decode('utf-8-sig')))
            except FileNotFoundError:
                continue
            except OSError as exc:
                # A locked library is not corrupt. A later open can retry it.
                raise ValueError('Could not read the Soundboard library. Retry after the file is available.') from exc
            except (ValueError, KeyError, TypeError, RecursionError) as exc:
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
                    if backup.read_bytes() == content:
                        return
                except OSError:
                    pass
                self.keep_backup(content)
            else:
                self.notice = (self.notice or 'Your sound library file was missing.') + ' The board was restored from the last good copy.'
                if not self.meta.exists():
                    try:
                        self.write_atomic(self.meta, content)
                    except OSError:
                        self.notice += ' The repaired library could not be saved.'
            return
        if self.notice:
            self.notice += ' There was no earlier copy, so the board starts empty: add your sounds again.'

    @staticmethod
    def write_atomic(target, content):
        tmp = target.with_suffix('.tmp')
        try:
            with open(tmp, 'wb') as f:
                f.write(content)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, target)
        finally:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass

    def keep_backup(self, content):
        try:
            self.write_atomic(self.meta.with_name('library.backup.json'), content)
        except OSError:
            self.notice = 'The sound library is saved, but its backup could not be updated.'

    def save(self):
        content = json.dumps(dict(clips=self.clips, hotkeys=self.hotkeys, listen=self.listen,
                                  listenOutput=self.listen_output), indent=2).encode('utf-8')
        self.write_atomic(self.meta, content)
        self.revision = uuid.uuid4().hex
        self.keep_backup(content)

    def waveform(self, ident):
        # Resolve by library ID only. Never accept a path from the browser.
        with self.lock:
            clip = next((c for c in self.clips if c['id'] == ident), None)
            if not clip:
                raise ValueError('Clip not found.')
            path = self.root / clip['file']
            duration = clip['duration']
        if path.suffix.lower() not in EXTENSIONS or path.resolve().parent != self.root.resolve():
            raise ValueError('The original audio file is no longer in the library.')
        with self.wave_lock:
            stat = path.stat()
            key = (path.name, stat.st_size, stat.st_mtime_ns)
            if key not in self.wave_cache:
                self.wave_cache[key] = read_peaks(path, duration)
                if len(self.wave_cache) > 24:
                    self.wave_cache.popitem(last=False)
            self.wave_cache.move_to_end(key)
            return dict(id=ident, **self.wave_cache[key])

    def reap(self):
        """Drop stale route flags only after a confirmed child exit."""
        if self.proc and self.proc.poll() is not None:
            self.close()

    def disconnect_unsafe(self):
        """The caller owns the board lock and has rechecked the active input."""
        self.reap()
        if not self.route_input:
            return
        try:
            result = self.call('route', on=False)
            if not isinstance(result, dict) or result.get('mic') is not False or result.get('route') is not False:
                raise ValueError('The microphone stop was not confirmed.')
        except (ValueError, OSError):
            # Do not leave an unconfirmed, potentially unmuted source live.
            self.close(force=True)
        self.route_id = uuid.uuid4().hex
        self.route_input = self.mic_fx_id = None
        self.chat_active = False
        self.notice = 'Chat disconnected because the microphone changed or lost processing. Check Settings before reconnecting.'

    def start(self):
        self.reap()
        if self.proc:
            return
        if not self.exe.exists():
            raise ValueError('Soundboard helper is missing. Build soundboard/Soundboard.csproj first.')
        self.mic_fx_id = None
        self.route_input = None
        self.chat_active = False
        self.responses = queue.Queue()
        self.commands = queue.Queue()
        self.proc = subprocess.Popen([str(self.exe)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, text=True, encoding='utf-8', bufsize=1, creationflags=0x08000000)
        def write(proc, commands, replies):
            # A wedged helper may stop draining a full pipe. Include the write in
            # the same deadline as the reply, including for a large library.
            try:
                with proc.stdin as pipe:
                    for command in iter(commands.get, None):
                        pipe.write(command)
                        pipe.flush()
            except (OSError, ValueError):
                replies.put({'error': 'Soundboard command was interrupted.'})

        def read(proc, replies):
            try:
                for line in proc.stdout:
                    try:
                        replies.put(json.loads(line))
                    except ValueError:
                        pass
            except (OSError, ValueError):
                pass
            finally:
                replies.put({'error': 'Soundboard audio engine stopped. Try again.'})
        threading.Thread(target=write, args=(self.proc, self.commands, self.responses), daemon=True,
                         name='soundboard-commands').start()
        threading.Thread(target=read, args=(self.proc, self.responses), daemon=True).start()
        self.call('configure', clips=self.native_clips(), hotkeys=self.hotkeys,
                  listen=self.listen, listenOutput=self.listen_output, started=True)

    def call(self, op, started=False, **data):
        if not started:
            self.start()
        request = uuid.uuid4().hex
        try:
            self.commands.put(json.dumps(dict(request=request, op=op, **data)) + '\n')
            reply = self.responses.get(timeout=COMMAND_TIMEOUT)
            if not isinstance(reply, dict):
                raise OSError('Invalid Soundboard response.')
            if reply.get('request') != request or not ('result' in reply or 'error' in reply):
                raise OSError(reply.get('error', 'Soundboard response was interrupted.'))
            if 'error' in reply:
                raise ValueError(reply['error'])
            return reply['result']
        except (BrokenPipeError, OSError, queue.Empty) as exc:
            self.close(force=True)
            raise ValueError('Soundboard engine disconnected or timed out. Retry the action.') from exc

    def native_clips(self):
        return [dict(id=c['id'], path=str(self.root / c['file']), start=c['start'], end=c['end'],
                     loop=c['loop'], hotkey=c['hotkey'], fx=c['fx']) for c in self.clips]

    def configure(self):
        return self.call('configure', clips=self.native_clips(), hotkeys=self.hotkeys,
                         listen=self.listen, listenOutput=self.listen_output)

    def snapshot(self, refresh=False, revision=None):
        with self.lock:
            status = self.call('status')
            # A render failure can leave the native microphone running even
            # though the route is reported as off. Close that orphaned route.
            if not status.get('route') and (status.get('routeOutput') or status.get('mic')):
                reason = status.get('error') or 'Chat output disconnected. Reconnect the device to resume.'
                status = dict(self.call('route', on=False), error=reason)
            if not status.get('route') or not status.get('mic'):
                self.mic_fx_id = None
                self.route_input = None
            if self.chat_active and not status.get('route'):
                self.route_id = uuid.uuid4().hex
            self.chat_active = bool(status.get('route'))
            status = dict(status, routeInput=self.route_input, routeId=self.route_id, captureId=self.record_id,
                          captureOutput=self.capture_output if self.record_id else None)
            if refresh or time.monotonic() - self.devices_at > 15:
                devices = self.call('devices')
                if self.devices != devices:
                    self.revision = uuid.uuid4().hex
                    self.devices = devices
                self.devices_at = time.monotonic()
            notice, self.notice = self.notice, None
            # A panic stop can overtake a slow response. Serialize snapshots
            # under the same lock as mutations so clients can ignore stale ones.
            self.sequence = max(self.sequence + 1, time.perf_counter_ns() // 1000)
            result = dict(sequence=self.sequence, revision=self.revision, status=status,
                          pendingRecording=bool(self.record_id),
                          micFxId=self.mic_fx_id, error=notice)
            # All persistent edits and device changes advance the revision.
            # Playback, recording and live mic effects always travel separately.
            if revision != self.revision:
                result.update(clips=copy.deepcopy(self.clips), hotkeys=self.hotkeys, devices=self.devices,
                              listen=self.listen, listenOutput=self.listen_output)
            return result

    def clean(self, data, clip):
        name = str(data.get('name', clip.get('name', 'Clip'))).strip()[:80] or 'Clip'
        start = number(data.get('start', clip.get('start', 0)), 0, clip['duration'])
        end = number(data.get('end', clip.get('end', clip['duration'])), 0, clip['duration'])
        if end - start < .01 - 1e-12:  # e.g. 0.29 - 0.28 is just below .01 in binary
            raise ValueError('End must be at least 0.01 seconds after start.')
        loop = data.get('loop', clip.get('loop', False))
        if not isinstance(loop, bool):
            raise ValueError('Loop must be on or off.')
        key = data.get('hotkey', clip.get('hotkey', 0))
        hotkey = number(key, 0, 9)
        if key != hotkey or hotkey != int(hotkey):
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
        if action == 'waveform':
            return self.waveform(data.get('id'))
        if action == 'poll':
            return self.snapshot(revision=data.get('revision'))
        with self.lock:
            if action == 'warmup':
                # Hidden pages don't need a native worker unless hotkeys are active.
                if self.hotkeys:
                    self.start()
                return {'ready': True}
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
                if all(old.get(k) == v for k, v in clean.items()):
                    return self.snapshot()
                clip.update(clean)
                try:
                    self.save()
                except Exception:
                    clip.update(old)
                    raise
                if any(clip[k] != old.get(k) for k in ('start', 'end', 'loop', 'hotkey', 'fx')):
                    self.configure()
                if self.mic_fx_id == clip['id'] and old.get('fx') != clip['fx']:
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
                if data['on'] and 'expectedRouteId' in data and data['expectedRouteId'] != self.route_id:
                    raise ValueError('Chat output changed in another window. Check the cable and try again.')
                output = str(data.get('output', ''))
                input_id = str(data.get('input', ''))
                if data.get('on') is True:
                    if self.record_id:
                        raise ValueError('Save your recording before sending to voice chat.')
                    devices = self.call('devices')
                    target = next((d for d in devices['outputs'] if d['id'] == output), None)
                    if not target or not any(s in target['name'].lower() for s in ('cable', 'virtual', 'voicemeeter')):
                        raise ValueError('Choose a virtual cable output, not headphones or speakers.')
                    source = next((d for d in devices['inputs'] if d['id'] == input_id), None)
                    if data.get('mic') and (not source or any(s in source['name'].lower() for s in ('cable', 'virtual', 'voicemeeter'))):
                        raise ValueError('Choose a physical microphone to avoid a feedback loop.')
                self.call('route', on=data['on'], output=output, input=input_id, mic=data.get('mic') is True)
                self.route_id = uuid.uuid4().hex
                self.chat_active = data['on']
                self.route_input = input_id if data['on'] and data.get('mic') else None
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
                    # Clearing the live source always means transparent audio.
                    # Never accept detached effects while showing the switch as off.
                    self.call('micfx', fx=effects({'volume': 1}))
                self.mic_fx_id = ident
            elif action == 'stop':
                ident = data.get('id', '')
                if not isinstance(ident, str):
                    raise ValueError('Choose a clip to stop.')
                if 'target' in data:
                    if not ident or data['target'] not in ('preview', 'chat'):
                        raise ValueError('Choose a clip and stop its preview or chat output.')
                    self.call('stop', id=ident, target=data['target'])
                else:
                    # Escape, global stops and previous windows stop both paths.
                    self.call('stop', id=ident)
            elif action == 'play':
                if not isinstance(data.get('preview', False), bool):
                    raise ValueError('Choose whether to preview or send this clip.')
                if not data.get('preview') and 'expectedRouteId' in data and data['expectedRouteId'] != self.route_id:
                    raise ValueError('Chat reconnected. Check the selected cable before sending again.')
                expected = data.get('expectedRoute', '')
                if not isinstance(expected, str) or ('expectedRoute' in data and not expected):
                    raise ValueError('Choose the chat output before sending.')
                self.call(action, id=str(data.get('id', '')), preview=data.get('preview') is True,
                          output=str(data.get('output', 'default')), expectedRoute=expected)
            elif action == 'record-start':
                if self.record_id:
                    raise ValueError('Save the current recording first.')
                self.check_capacity()
                ident = uuid.uuid4().hex
                path = self.root / (ident + '.wav')
                self.write_atomic(self.pending, json.dumps(ident).encode('ascii'))
                self.record_id = ident
                try:
                    output = str(data.get('output', 'default'))
                    self.call('record-start', output=output, path=str(path))
                    self.capture_output = output
                except Exception:
                    if not path.is_file():
                        self.clear_capture()
                    raise
            elif action in ('record-stop', 'record-discard'):
                if not self.record_id:
                    raise ValueError('No recording is waiting to be saved.')
                if 'expectedCaptureId' in data and data['expectedCaptureId'] != self.record_id:
                    raise ValueError('The recording changed in another window. Check the current capture.')
                self.call('record-stop')
                if action == 'record-discard':
                    self.clear_capture()  # Keep the original file for recovery.
                    return self.snapshot()
                ident = self.record_id
                try:
                    if not any(c['id'] == ident for c in self.clips):
                        self.finish_file(ident, self.root / (ident + '.wav'), 'Capture ' + time.strftime('%H-%M-%S'))
                finally:
                    if any(c['id'] == ident for c in self.clips):
                        self.clear_capture(committed=True)
                return self.snapshot()
            else:
                raise ValueError('Unknown soundboard action.')
            return self.snapshot()

    def close(self, *, force=False):
        with self.lock:
            if self.proc:
                if self.commands is not None:
                    self.commands.put(None)
                if force and self.proc.poll() is None:
                    self.proc.kill()
                try:
                    self.proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    self.proc.kill()
                    self.proc.wait(timeout=3)
                self.proc.stdout.close()
                self.proc = None
                self.commands = None
            self.route_input = self.mic_fx_id = self.capture_output = None
            self.route_id = uuid.uuid4().hex
            self.chat_active = False
