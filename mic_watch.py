"""Notices when the microphone itself gets too quiet, or clips, while other apps use it.

Windows keeps a peak meter for every input. Reading it neither opens the microphone nor returns any
audio: one number, before Mic Control's effects, and only while another app is already recording.
From those numbers this estimates the same speech level Auto level measures, so the app can say how
much boost the voice needs instead of letting the first words of every sentence disappear.
"""
import ctypes as C
from collections import deque
import json
import math
import statistics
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
        self.heard_at = None              # when `last` was measured
        self.clips = deque(maxlen=8)
        self.floor = None
        self._count = 0
        self._changed = False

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
            self._changed = True
            if db >= CLIP_DB:
                self.clips.append(now)

    def estimate(self):
        """{speech, peak} in dBFS before effects, or None until there has been enough speech."""
        if len(self.speech) < NEEDED or (self.last is not None and not self._changed):
            return self.last
        values = sorted(db for _, db in self.speech)
        top = values[int(len(values) * .98)]
        used = [v for v in values if v > top - 30]
        mean = 10 * math.log10(sum(10 ** (v / 10) for v in used) / len(used))
        self.last = {"speech": round(mean - CREST, 1), "peak": round(values[int(len(values) * .995)], 1)}
        self.heard_at = self.speech[-1][0]
        self._changed = False
        return self.last

    def clipping(self, now):
        return sum(now - t < 60 for t in self.clips) >= 5


def advice(estimate, gain, target, clipping=False, was_quiet=False):
    """What to tell the user: {status, boost, short, knob, speech, peak}. status is "ok", "quiet" or "clipping".

    `short` is how much level is really missing, also beyond the +24 dB the app can add: a mic that is too
    quiet even for that must not pass as fine. `knob` says to use the interface's own gain knob instead."""
    if clipping:
        return {"status": "clipping", "boost": None, "short": 0.0, "knob": True, **(estimate or {"speech": None, "peak": 0.0})}
    if not estimate:
        return None
    # Never suggest a boost that pushes the loudest moments into the limiter.
    ideal = math.floor(min(target - estimate["speech"], -6 - estimate["peak"]) * 2) / 2
    boost = min(24.0, max(-12.0, ideal))
    short = ideal - gain
    quiet = short >= (GAP - 3 if was_quiet else GAP)  # a little hysteresis: no flickering warning
    return {"status": "quiet" if quiet else "ok", "boost": boost, "short": round(short, 1), "knob": ideal >= 18, **estimate}


class History:
    """The voice level over weeks: small numbers in one file, so a slow change can be seen and explained.

    A point is {t, speech, room, gain, source, device, channels}. The room is the key to the reason: when the
    voice and the room drop together, the signal was turned down (the gain knob, or Windows changed the format).
    When only the voice drops, the mouth moved away from the mic. The two sources measure the room differently,
    so rooms are only compared within one source."""
    KEEP = 1500
    DAYS = 180
    EVERY = 1800      # seconds between live points...
    SOONER = 600      # ...or this, when the level moved by
    MOVED = 4.0

    def __init__(self, path):
        self.path, self.points, self.events = path, [], []
        try:
            # The normal 1,500 rows total a few hundred kilobytes. A damaged
            # or unrelated export should never hold up microphone startup.
            if path.stat().st_size > 8 * 1024 * 1024:
                return
            data = json.loads(path.read_text(encoding="utf-8-sig"))
            points, events = data.get("points"), data.get("events")
            if isinstance(points, list):
                self.points = [p for p in map(self._point, points) if p]
            if isinstance(events, list):
                self.events = [e for e in map(self._event, events) if e]
        except (OSError, ValueError, KeyError, TypeError, AttributeError, OverflowError, RecursionError):
            pass  # missing or damaged: start again, nothing else depends on it
        self.points.sort(key=lambda p: p["t"])
        self.events.sort(key=lambda e: e["t"])
        self._trim()

    @staticmethod
    def _time(value):
        t = float(value)
        # A far-future date would cause _trim to discard all the valid history.
        if isinstance(value, bool) or not 0 <= t <= time.time() + 86400:
            raise ValueError("Invalid history timestamp.")
        return t

    @classmethod
    def _event(cls, event):
        try:
            if not isinstance(event["device"], str) or not isinstance(event["text"], str):
                return None
            return {"t": cls._time(event["t"]), "kind": "format", "text": event["text"][:120], "device": event["device"][:512]}
        except (KeyError, TypeError, ValueError, OverflowError):
            return None

    @staticmethod
    def _point(p):
        try:
            if not isinstance(p, dict) or not isinstance(p.get("device"), str) or len(p["device"]) > 512:
                return None
            if any(isinstance(p.get(k), bool) for k in ("speech", "gain", "room", "channels")):
                return None
            t, speech, gain = History._time(p["t"]), float(p["speech"]), float(p["gain"])
            room = None if p.get("room") is None else float(p["room"])
            channels = int(p["channels"]) if p.get("channels") else None
            if not (-160 <= speech <= 0 and -12 <= gain <= 24 and (room is None or -180 <= room <= 0)
                    and (channels is None or 1 <= channels <= 256) and p["source"] in ("live", "auto")):
                return None
            return {"t": t, "speech": speech, "gain": gain, "room": room, "source": p["source"],
                    "device": p["device"], "channels": channels}
        except (KeyError, TypeError, ValueError, OverflowError):
            return None

    def due(self, device, speech, now):
        last = next((p for p in reversed(self.points) if p["device"] == device and p["source"] == "live"), None)
        if not last or now < last["t"]:
            return True
        return now - last["t"] >= (self.SOONER if abs(last["speech"] - speech) >= self.MOVED else self.EVERY)

    def add(self, **point):
        point = self._point(point)
        if point and point not in self.points:
            self.points.append(point)
            self.points.sort(key=lambda p: p["t"])
            return True
        return False

    def _trim(self):
        newest = self.points[-1]["t"] if self.points else 0
        self.points = [p for p in self.points if p["t"] > newest - self.DAYS * 86400][-self.KEEP:]
        self.events = self.events[-100:]

    def text(self):
        self._trim()
        return json.dumps({"points": self.points, "events": self.events})

    def public(self, device, target):
        points = [p for p in self.points if p["device"] == device]
        events = [{"t": e["t"], "text": e["text"]} for e in self.events if e["device"] == device]
        return {"points": [{k: p[k] for k in ("t", "speech", "room", "gain", "source")} for p in points], "events": events,
                "limit": target - 24, "summary": self.summary(points, events, target)}

    @staticmethod
    def summary(points, events, target):
        """{title, why}: what happened to the level, and the most likely reason, in words."""
        if not points:
            return {"title": "No readings yet", "why": "Talk in a call or game for about 20 seconds, or run Auto level. Your voice level is then noted here, about twice an hour while you talk."}
        ends = lambda ps, key: (statistics.median(p[key] for p in ps[:3]), statistics.median(p[key] for p in ps[-3:])) if len(ps) >= 6 else (ps[0][key], ps[-1][key])
        first, last = ends(points, "speech")
        drop = first - last
        low = last < target - 24
        advice = " Turn up the gain knob on your audio interface or mic, then run Auto level." if low else " Run Auto level to match the boost to it."
        if len(points) == 1:
            return {"title": "One reading so far", "why": "More are added while you talk in calls and games." + (advice if low else "")}
        if abs(drop) < 4:
            return {"title": "Your voice level is steady", "why": ("It has been low all along." + advice) if low else "No change that needs attention."}
        size = f"{abs(drop):.0f} dB {'quieter' if drop > 0 else 'louder'}"
        why = ""
        for source in ("live", "auto"):
            same = [p for p in points if p["source"] == source and p["room"] is not None]
            if len(same) < 2:
                continue
            (v0, v1), (r0, r1) = ends(same, "speech"), ends(same, "room")
            moved, room = v0 - v1, r0 - r1
            if abs(moved) < 3 or moved * drop < 0:
                continue
            if room * moved > 0 and abs(room) >= abs(moved) * .5:
                formats = [e for e in events if same[0]["t"] <= e["t"] <= same[-1]["t"]]
                why = ("Your voice and room levels moved together. The input may have been turned " + ("down" if moved > 0 else "up") + ". "
                       + ("Windows changed the mic format in that time, which is the likely reason." if formats else
                          "The usual reasons are the gain knob or a changed mic format in Windows."))
            elif abs(room) <= 2:
                why = "The room level is steady. You may be " + (
                    "further from it or speaking more softly." if moved > 0 else "closer to it or speaking louder.")
            break
        return {"title": f"Your voice is {size} than at the start", "why": (why or "There is not enough data yet to tell why.") + advice}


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


def _devices():
    enumerator = C.c_void_p()
    clsid, iid = _GUID("BCDE0395-E52F-467C-8E3D-C4579291692E"), _GUID("A95664D2-9614-4F35-A746-DE8DB63617E6")
    C.oledll.ole32.CoCreateInstance(C.byref(clsid), None, 23, C.byref(iid), C.byref(enumerator))
    return enumerator


def _endpoint_id(device):
    ident = C.c_wchar_p()
    _method(device, 5, (C.POINTER(C.c_wchar_p),), C.byref(ident))
    try:
        return ident.value
    finally:
        C.windll.ole32.CoTaskMemFree(ident)


def default_outputs():
    """Return the multimedia and communications endpoint IDs without opening any stream.

    A cached list of devices is refreshed by MicMonitor --list on topology
    changes. Querying just its two default roles avoids a recurring .NET launch.
    Called only on a background thread.
    """
    if C.windll.ole32.CoInitializeEx(None, 0) < 0:
        raise OSError("Could not initialize the Windows audio device list")
    enumerator = None
    try:
        enumerator = _devices()
        result = []
        for role in (1, 2):
            device = C.c_void_p()
            try:
                _method(enumerator, 4, (C.c_int, C.c_int, C.POINTER(C.c_void_p)), 0, role, C.byref(device))
                result.append(_endpoint_id(device))
            except OSError as exc:
                if (getattr(exc, "winerror", 0) or 0) & 0xffffffff != 0x80070490:  # E_NOTFOUND
                    raise
                result.append(None)
            finally:
                _release(device)
        return tuple(result)
    finally:
        _release(enumerator)
        C.windll.ole32.CoUninitialize()


class Meter:
    """IAudioMeterInformation of one capture endpoint. Use and close it on the thread that made it."""

    def __init__(self, guid):
        self.meter = C.c_void_p()
        enumerator, device = C.c_void_p(), C.c_void_p()
        meter_iid = _GUID("C02216F6-8C67-4B5B-9D00-D008E73E0064")
        try:
            enumerator = _devices()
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

    def heard(self, within=90):
        """{speech, room} when the user is talking right now, else None: a silence must not repeat an old reading."""
        with self._lock:
            level = self._level
            estimate = level.estimate()
            if not estimate or level.heard_at is None or time.monotonic() - level.heard_at > within or level.floor is None:
                return None
            return {"speech": estimate["speech"], "room": round(level.floor - 10, 1)}  # 10 ms noise peaks sit 10 dB over its RMS

    def read(self):
        """(estimate or None, clipping)"""
        with self._lock:
            return self._level.estimate(), self._level.clipping(time.monotonic())

    def _run(self):
        initialized = C.windll.ole32.CoInitializeEx(None, 0) >= 0
        try:
            self._sample()
        finally:
            if initialized:
                C.windll.ole32.CoUninitialize()

    def _sample(self):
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
                level = self._level
                peak = meter.peak()
                with self._lock:
                    # A format/device change may reset the level during a slow read.
                    if level is self._level:
                        level.feed(peak, time.monotonic())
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
                self.reset()
                self.stop.wait(5)
        if meter:
            meter.close()
