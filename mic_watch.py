"""Notices when the microphone itself gets too quiet, or clips, while other apps use it.

Windows keeps a peak meter for every input. Reading it neither opens the microphone nor returns any
audio: one number, before Mic Control's effects, and only while another app is already recording.
From those numbers this estimates the same speech level Auto level measures, so the app can say how
much boost the voice needs instead of letting the first words of every sentence disappear.
"""
import ctypes as C
from collections import deque
import math
import threading
import time
import uuid

POLL = 0.05          # seconds between meter readings
CREST = 9.6          # dB between the mean of 10 ms peaks and Auto level's speech RMS, measured on real takes
NEEDED = 400         # speech readings (20 s of talking) before saying anything
KEPT = 1200          # judge by the last minute of speech
WINDOW = 180.0       # ...heard within this many seconds: scattered breaths and key presses never add up to it
UNLIKELY = 14.0      # dB under the voice Auto level measured: that is the room or a breath, not the user
GAP = 10.0           # dB of missing boost that is worth a warning (the estimate is good to about 1.5 dB)
CLIP_DB = -0.1


class VoiceLevel:
    """The arithmetic, without Windows: feed() peak readings, read estimate()."""

    def __init__(self):
        self.recent = deque(maxlen=600)   # 30 s, for the level of the room
        self.flags = deque(maxlen=8)      # 0.4 s: a key press is short, speech is not
        self.speech = deque(maxlen=KEPT)  # (time, dB)
        self.last = None                  # the latest full estimate holds through a silence
        self.clips = deque(maxlen=8)
        self.floor = None
        self._count = 0

    def feed(self, peak, now=0.0):
        if not (math.isfinite(peak) and peak > 1e-6):
            self.flags.clear()  # nobody is recording: not silence, just no reading
            return
        db = 20 * math.log10(peak)
        self.recent.append(db)
        self._count += 1
        if self.floor is None or self._count % 20 == 0:
            self.floor = sorted(self.recent)[len(self.recent) // 5]
        self.flags.append(db > max(self.floor + 18, -70))
        if len(self.flags) == 8 and sum(self.flags) >= 6 and self.flags[-1]:
            while self.speech and now - self.speech[0][0] > WINDOW:
                self.speech.popleft()
            self.speech.append((now, db))
            if db >= CLIP_DB:
                self.clips.append(now)

    def estimate(self):
        """{speech, peak} in dBFS before effects, or None until there has been enough speech."""
        if len(self.speech) < NEEDED:
            return self.last
        values = sorted(db for _, db in self.speech)
        top = values[int(len(values) * .98)]
        used = [v for v in values if v > top - 30]
        mean = 10 * math.log10(sum(10 ** (v / 10) for v in used) / len(used))
        self.last = {"speech": round(mean - CREST, 1), "peak": round(values[int(len(values) * .995)], 1)}
        return self.last

    def clipping(self, now):
        return sum(now - t < 60 for t in self.clips) >= 5


def advice(estimate, gain, target, clipping=False, was_quiet=False):
    """What to tell the user: {status, boost, speech, peak}. status is "ok", "quiet" or "clipping"."""
    if clipping:
        return {"status": "clipping", "boost": None, **(estimate or {"speech": None, "peak": 0.0})}
    if not estimate:
        return None
    # Never suggest a boost that pushes the loudest moments into the limiter.
    boost = min(24.0, max(-12.0, math.floor(min(target - estimate["speech"], -6 - estimate["peak"]) * 2) / 2))
    missing = boost - gain
    quiet = missing >= (GAP - 3 if was_quiet else GAP)  # a little hysteresis: no flickering warning
    return {"status": "quiet" if quiet else "ok", "boost": boost, **estimate}


# ----- the Windows side ---------------------------------------------------------------------------
class _GUID(C.Structure):
    _fields_ = [("bytes", C.c_ubyte * 16)]

    def __init__(self, text):
        super().__init__((C.c_ubyte * 16)(*uuid.UUID(text).bytes_le))


def _method(pointer, index, types, *args):
    table = C.cast(C.cast(pointer, C.POINTER(C.c_void_p))[0], C.POINTER(C.c_void_p))
    return C.WINFUNCTYPE(C.HRESULT, C.c_void_p, *types)(table[index])(pointer, *args)  # raises OSError


def _release(pointer):
    if pointer:
        table = C.cast(C.cast(pointer, C.POINTER(C.c_void_p))[0], C.POINTER(C.c_void_p))
        C.WINFUNCTYPE(C.c_ulong, C.c_void_p)(table[2])(pointer)


class Meter:
    """IAudioMeterInformation of one capture endpoint. Use and close it on the thread that made it."""

    def __init__(self, guid):
        self.meter = C.c_void_p()
        enumerator, device = C.c_void_p(), C.c_void_p()
        clsid, iid = _GUID("BCDE0395-E52F-467C-8E3D-C4579291692E"), _GUID("A95664D2-9614-4F35-A746-DE8DB63617E6")
        meter_iid = _GUID("C02216F6-8C67-4B5B-9D00-D008E73E0064")
        try:
            C.OleDLL("ole32").CoCreateInstance(C.byref(clsid), None, 23, C.byref(iid), C.byref(enumerator))
            _method(enumerator, 5, (C.c_wchar_p, C.POINTER(C.c_void_p)), "{0.0.1.00000000}." + guid, C.byref(device))
            _method(device, 3, (C.POINTER(_GUID), C.c_uint32, C.c_void_p, C.POINTER(C.c_void_p)),
                    C.byref(meter_iid), 23, None, C.byref(self.meter))
        finally:
            _release(device)
            _release(enumerator)

    def peak(self):
        value = C.c_float()
        _method(self.meter, 3, (C.POINTER(C.c_float),), C.byref(value))
        return value.value

    def close(self):
        _release(self.meter)
        self.meter = C.c_void_p()


class MicWatch:
    """Background thread. `device()` returns the endpoint GUID to watch, or None to pause."""

    def __init__(self, device, log=lambda text: None, meter=Meter):
        self._device, self._log, self._open = device, log, meter
        self._lock = threading.Lock()
        self._level = VoiceLevel()
        self._reported = False
        self.stop = threading.Event()

    def start(self):
        threading.Thread(target=self._run, daemon=True, name="mic-watch").start()

    def reset(self):
        """The mic, its format or its gain changed: what was heard before says nothing any more."""
        with self._lock:
            self._level = VoiceLevel()

    def read(self):
        """(estimate or None, clipping)"""
        with self._lock:
            return self._level.estimate(), self._level.clipping(time.monotonic())

    def _run(self):
        C.windll.ole32.CoInitializeEx(None, 0)
        meter = current = None
        while not self.stop.is_set():
            try:
                wanted = self._device()
                if wanted != current:
                    if meter:
                        meter.close()
                    meter, current = None, wanted
                    self.reset()
                if not wanted:
                    self.stop.wait(1)
                    continue
                if meter is None:
                    meter = self._open(wanted)
                peak = meter.peak()
                with self._lock:
                    self._level.feed(peak, time.monotonic())
                self.stop.wait(POLL if peak > 0 else .5)
            except Exception as e:  # noqa: BLE001 - unplugged, driver reset, Windows Audio restarting: try again
                if not self._reported:
                    self._reported = True
                    self._log(f"the Windows level meter for the mic isn't available right now: {e}")
                try:
                    if meter:
                        meter.close()
                except OSError:
                    pass
                meter = None
                self.stop.wait(5)
        if meter:
            meter.close()
