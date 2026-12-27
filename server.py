"""Mic Control: pro mic + guitar processing for every app, through Equalizer APO.

Equalizer APO runs inside the Windows audio engine, so once it is attached to the selected input,
whatever it is told to do happens before any app (Discord, OBS, games, browsers) gets the audio.
This server keeps the settings, writes Equalizer APO's config (see chain.py) and serves the app.
"""

import base64
import copy
import ctypes
import hashlib
import json
import math
import os
import re
import secrets
import shutil
import struct
import subprocess
import sys
import threading
import time
import traceback
import webbrowser
import winreg
import xml.etree.ElementTree as ET
from collections import deque
from contextlib import contextmanager, ExitStack
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import NamedTuple
from urllib.request import Request, urlopen
from urllib.parse import urlsplit, parse_qs

import chain
import live_engine
import mic_watch
import player
import soundboard

APP_DIR = Path(__file__).resolve().parent
# MICCONTROL_HOME / MICCONTROL_APO_CONFIG let a test copy run against throwaway folders instead of the
# real settings and the real Equalizer APO config (the live microphone).
DATA_DIR = Path(os.environ.get("MICCONTROL_HOME") or APP_DIR)
APO_CONFIG_OVERRIDE = os.environ.get("MICCONTROL_APO_CONFIG")
STATE_FILE = DATA_DIR / "settings.json"
LOG_FILE = DATA_DIR / "mic-control.log"
CODE_FILES = (Path(__file__).resolve(), APP_DIR / "index.html", APP_DIR / "chain.py", APP_DIR / "player.py")
SOUNDBOARD_FILES = (APP_DIR / 'soundboard.py', APP_DIR / 'soundboard' / 'bin' / 'MicSoundboard.dll')
PORT = 47820
URL = f"http://127.0.0.1:{PORT}/"
ALLOWED_HOSTS = {f"127.0.0.1:{PORT}", f"localhost:{PORT}"}
STATIC = {"/fonts/": APP_DIR / "fonts"}
PAGE_FILES = ("index.html", "workspace.css", "workspace.js", "guide.css", "guide.js", "live.js", "live.css", "call-check.js", "cable-preview.js", "cable-preview.css", "soundboard.js", "soundboard.css", "studio.js", "studio.css", "voice-history.js",
              "meter-engine.js", "meter-worklet.js", "tuner.js", "tuner.css", "tuner-worker.js",
              "voice-lab.js", "voice-lab.css", "voice-analysis.js", "voice-capture.js", "voice-worker.js")
PAGE_TYPES = {".js": "text/javascript", ".css": "text/css", ".html": "text/html"}
PAGES = {"/" + name: (name, PAGE_TYPES[Path(name).suffix] + "; charset=utf-8") for name in PAGE_FILES}
PAGES["/"] = PAGES["/index.html"]
PAGES["/player"] = ("player.html", "text/html; charset=utf-8")
MIME = {".woff2": "font/woff2", ".ttf": "font/ttf", ".svg": "image/svg+xml", ".png": "image/png"}
PLAYER_TITLE = "Sound Modes Player"
PLAYER_HOLD = 15  # seconds the live sound mode stays paused after the player's last "still playing"
LEVEL_HOLD = 20   # abandon an Auto level bypass if the window disappears during measurement
VOICE_HOLD = 30   # hard deadline, even if the browser stops sending requests
VOICE_MIN_SECONDS, VOICE_MAX_SECONDS = 0.4, 22
VOICE_BYTES_PER_SECOND = 48000 * 4  # mono float32 at 48 kHz, independent of the Windows device format
VOICE_HEADER_LIMIT = 48 * 1024
VOICE_SLOTS = threading.BoundedSemaphore(2)
VOICE_RENDER_TIMEOUT = 25  # backup for the renderer's own 22 s subprocess timeout

HKLM = winreg.HKEY_LOCAL_MACHINE
APO_KEY = r"SOFTWARE\EqualizerAPO"
CAPTURE_KEY = r"SOFTWARE\Microsoft\Windows\CurrentVersion\MMDevices\Audio\Capture"
RENDER_KEY = r"SOFTWARE\Microsoft\Windows\CurrentVersion\MMDevices\Audio\Render"
PKEY_ENDPOINT_NAME = "{a45c254e-df1c-4efd-8020-67d146a850e0},2"
PKEY_ADAPTER_NAME = "{b3f8fa53-0004-438e-9003-51a46e139bfc},6"
PKEY_DEVICE_FORMAT = "{f19f064d-082c-4e27-bc73-6882a1bb8e4c},0"  # shared-mode WAVEFORMATEX(TENSIBLE) blob

# config.txt gets managed blocks: one before the user's own lines that keeps them (e.g. a Peace
# headphone EQ set to "Device: all") off the mic, and after them one that pulls in the mic chain and one
# that pulls in the Sound modes for the outputs (post-mix, so they can never touch the mic).
MARK_BEGIN = "# >>> Mic Control"
MARK_END = "# <<< Mic Control"
MIC_SUBDIR = "MicControl"
INCLUDE_LINE = rf"Include: {MIC_SUBDIR}\mic.txt"
SOUND_INCLUDE_LINE = rf"Include: {MIC_SUBDIR}\sound.txt"
SOUND_SUBDIR = "sound"  # the sound modes' own plugin copies (see chain.SOUND_FILES)
MAX_PRESETS = 60
MAX_BODY = 262144  # the biggest real request (8 effects with every control) is ~20 KB
MAX_RESTORE = 4 << 20  # a backup file holds up to 120 presets
HISTORY_DAYS = 14      # daily copies of the settings kept in backups/
RELOAD_GAP = 0.3  # seconds between Equalizer APO reloads, at least
MONITOR_EXE = APP_DIR / "monitor" / "bin" / "MicMonitor.exe"
TRAY_EXE = APP_DIR / "tray" / "bin" / "MicTray.exe"
DESKTOP_EXE = APP_DIR / "MicControl.exe"
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"  # per-user "start with Windows" list
RUN_NAME = "MicControl"
CRASH_CHECK_EVERY = 15  # seconds between looks at the Windows crash log
UPDATE_SETTLE = 5       # seconds the app's own files must stay unchanged before updated code may take over
LOCK_STUCK_AFTER = 20   # seconds the settings may be held before the engine counts as hung and restarts
MONITOR_MODES = ("auto", "exclusive", "shared")
NO_WINDOW = 0x08000000  # CREATE_NO_WINDOW
MONITOR_ERRORS = {  # Windows audio errors the monitor can hit, in words
    "0x8007054F": "Windows can't open your audio interface right now (its driver is stuck). Unplug it and plug it back in, or restart the PC.",
    "0x88890004": "The mic or output went away (unplugged or switched off). It reconnects by itself when it's back.",
    "0x8889000A": "Another app has the output to itself. Pick another output or close that app.",
    "0x88890008": "That output doesn't accept this format. Pick Shared mode or another output.",
}


def log(msg):
    try:
        if LOG_FILE.exists() and LOG_FILE.stat().st_size > 1_000_000:  # keep one older log, never grow forever
            os.replace(LOG_FILE, LOG_FILE.with_suffix(".old.log"))
        with LOG_FILE.open("a", encoding="utf-8") as f:
            f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {msg}\n")
    except OSError:
        pass


def write_atomic(path, text, durable=False):
    """Replace a file in one step, so a reader never sees half of it. `durable` also pushes the bytes to the
    disk before the swap: after a power cut the file is the old one or the new one, never an empty one."""
    # The temp name carries the process id: two engines (or a test copy) can never trip over each other's file.
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    try:
        with open(tmp, "w", encoding="utf-8", errors="surrogateescape", newline="\r\n") as f:
            f.write(text)
            if durable:
                f.flush()
                os.fsync(f.fileno())
        # Equalizer APO re-reads its config the moment the folder changes, and while it has the file
        # open Windows refuses the replace. That lasts milliseconds, so retry for up to a second.
        for _ in range(40):
            try:
                os.replace(tmp, path)
                return
            except PermissionError:
                time.sleep(0.025)
        os.replace(tmp, path)
    finally:
        try:
            tmp.unlink(missing_ok=True)  # only still there when the write failed
        except OSError:
            pass


def read_settings_file(path):
    """Short sharing violations during sign-in must not trigger a rollback."""
    for delay in (.025, .075, .2, .4):
        try:
            return path.read_text(encoding="utf-8-sig")
        except PermissionError:
            time.sleep(delay)
    return path.read_text(encoding="utf-8-sig")


def has_saved_mix(data):
    """Allow partial legacy mixes, but don't mistake arbitrary JSON for a saved sound."""
    mix = data.get("applied") if isinstance(data, dict) else None
    if not isinstance(mix, dict) or not any(
            k != "version" and v is not None and (k in chain.DEFAULTS or k in ("reverb", "delay"))
            for k, v in mix.items()):
        return False
    if "gain" in mix and chain._clamp_number(mix["gain"], *chain.LIMITS["gain"]) is None:
        return False
    for channel in (mix, mix.get("guitar", {})):
        if not isinstance(channel, dict):
            return False
        if "mute" in channel and not isinstance(channel["mute"], bool):
            return False
    return True


def preserve_settings(path, target):
    shutil.copyfile(path, target)
    if path.read_bytes() != target.read_bytes():
        raise OSError("Settings changed during recovery. Retrying.")


def preserve_pending(path, pending):
    """Retry preserving a locked or damaged file before replacing its only copy."""
    if not pending or path not in pending:
        return
    try:
        path.stat()
    except FileNotFoundError:
        pass
    else:
        history_dir().mkdir(exist_ok=True)
        preserve_settings(path, history_dir() / f"{path.stem}-before-recovery-{time.time_ns()}.json")
    pending.remove(path)


def load_settings(pending=None):
    """Return the settings and a recovery reason, or False for an ordinary startup."""
    backup = STATE_FILE.with_name("settings.backup.json")  # the last settings.json that loaded fine
    if pending is None:
        pending = set()
    damaged = unavailable = False
    partial = {}
    for path in (STATE_FILE, backup):
        try:
            text = read_settings_file(path)
            data = json.loads(text)
            if not has_saved_mix(data):
                # Keep usable preferences and presets even when the mix itself
                # is missing. A complete backup still takes precedence.
                if isinstance(data, dict) and not partial:
                    partial = data
                raise ValueError("missing or damaged saved mix")
        except FileNotFoundError:
            continue
        except OSError as e:
            pending.add(path)
            unavailable = True
            log(f"couldn't read {path.name} at startup: {e}")
            continue
        except (ValueError, RecursionError) as e:
            damaged = True
            label = "backup-" if path == backup else ""
            broken = path.with_name(f"settings.broken-{label}{time.strftime('%Y%m%d-%H%M%S')}-{time.time_ns()}.json")
            try:
                preserve_settings(path, broken)
            except OSError:
                pending.add(path)
                log(f"{path.name} unreadable ({e}), will retry keeping a copy before overwriting")
            else:
                log(f"{path.name} unreadable ({e}), kept a copy as {broken.name}")
            continue
        if path == STATE_FILE:
            if not backup.exists():
                keep_backup(text)
            return data, False
        log("restored the settings from settings.backup.json")
        if "applied" not in partial and isinstance(partial.get("device"), str) and partial["device"]:
            # A legacy preferences-only file can still specify which device
            # receives this mix. Don't let it overwrite the backup's presets.
            data.update(device=partial["device"], deviceInfo=partial.get("deviceInfo"))
        return data, "locked" if unavailable else "backup"
    # Never resurrect an old setup after both files were intentionally removed.
    # On actual corruption, try the newest intact daily copy before using defaults.
    if damaged or unavailable:
        for path in sorted(history_dir().glob("settings-????-??-??.json"), reverse=True):
            try:
                data = json.loads(path.read_text(encoding="utf-8-sig"))
                if has_saved_mix(data):
                    log(f"restored the settings from {path.name}")
                    return data, "locked" if unavailable else "daily"
            except (OSError, ValueError, RecursionError):
                continue
        return partial, "locked" if unavailable else "damaged"
    return {}, False


def keep_backup(text, pending=None):
    """Keep a complete, recent recovery point even when the app runs for weeks between launches."""
    try:
        backup = STATE_FILE.with_name("settings.backup.json")
        if not MicControl.config_matches(backup, text):
            preserve_pending(backup, pending)
            write_atomic(backup, text, durable=True)
        return True
    except OSError as e:
        log(f"couldn't refresh the settings backup: {e}")  # the primary save already succeeded
        return False


def history_dir():
    return STATE_FILE.with_name("backups")


def keep_history():
    """One copy of the settings for every day they changed, as they were when that day began, for two weeks.
    "My sound was better last week" has an answer: Settings > Backup > Restore takes these files."""
    today = history_dir() / f"settings-{time.strftime('%Y-%m-%d')}.json"
    try:
        if today.exists() or not STATE_FILE.exists():
            return
        prior = json.loads(STATE_FILE.read_text(encoding="utf-8-sig"))
        if not has_saved_mix(prior):
            return
        history_dir().mkdir(exist_ok=True)
        shutil.copyfile(STATE_FILE, today)
        for old in sorted(history_dir().glob("settings-????-??-??.json"))[:-HISTORY_DAYS]:
            old.unlink()
    except (OSError, ValueError, RecursionError):
        pass  # a missing history copy must never stop a save


def same_plugin(src, dst):
    """Compare every byte, including same-size upgrades with preserved timestamps."""
    size = src.stat().st_size
    if not size:
        raise OSError("Empty plugin file")
    if not dst.exists() or dst.stat().st_size != size:
        return False
    with src.open("rb") as a, dst.open("rb") as b:
        while block := a.read(256 * 1024):
            if block != b.read(len(block)):
                return False
        return not b.read(1)


def install_plugin(src, dst):
    """Never truncate an existing audio plugin on a failed copy or a locked DLL."""
    if same_plugin(src, dst):
        return
    tmp = dst.with_name(f"{dst.name}.{os.getpid()}.tmp")
    try:
        shutil.copyfile(src, tmp)
        if not same_plugin(src, tmp):
            raise OSError("Incomplete plugin copy")
        os.replace(tmp, dst)
        log(f"installed {dst.name}")
    finally:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass


def compatible_smart_plugin(path):
    # The previous shipped Smart Gate 3 has the same parameter layout and delay.
    # Windows can keep it mapped through an upgrade. Never trust an unknown DLL.
    try:
        with path.open("rb") as stream:
            return hashlib.file_digest(stream, "sha256").hexdigest() == (
                "ef2822123d60c1d54d01d350b6eedb351af8acc91386b6b1ef424707c5d0f57a")
    except OSError:
        return False


_code_cache = {}


def code_version(path, stat=None):
    """Reuse fingerprints for at most a minute of active scanning, even with preserved timestamps."""
    try:
        stat = stat or path.stat()
        stamp = stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns, stat.st_ino
        now = time.monotonic()
        entry = _code_cache.get(path)
        if entry and entry[0] == stamp and 0 <= now - entry[1] < 60:
            return entry[2]
        if stat.st_size > 1 << 20:
            # Hash multi-megabyte native helpers in bounded chunks.
            with path.open("rb") as stream:
                version = hashlib.file_digest(stream, "sha1").hexdigest()[:12]
        else:
            version = hashlib.sha1(path.read_bytes()).hexdigest()[:12]
        _code_cache[path] = stamp, now, version
        return version
    except OSError:
        _code_cache.pop(path, None)
        return None


def app_versions(names):
    """On Windows a single directory enumeration supplies metadata for every app file."""
    try:
        with os.scandir(APP_DIR) as files:
            versions = {entry.name: code_version(APP_DIR / entry.name, entry.stat())
                        for entry in files if entry.name in names}
    except OSError:
        versions = {name: code_version(APP_DIR / name) for name in names}
    return "|".join(versions.get(name) or "-" for name in names)


def page_version():
    return hashlib.sha1(app_versions(PAGE_FILES).encode()).hexdigest()[:16]


class CodeWatch:
    """One Windows directory notification for the engine, helpers and Studio.

    Only the watchdog consumes the signal. Pings can reuse the last page version
    without touching the filesystem. Rescan on missed notifications or clock gaps.
    """
    def __init__(self, directory):
        self.handle = self.version = self.page = self.checked = None
        self.desktop_ready = desktop_available()
        self.interval = 60
        try:
            self.kernel = ctypes.WinDLL("kernel32")
            first = self.kernel.FindFirstChangeNotificationW
            first.restype = ctypes.c_void_p
            first.argtypes = (ctypes.c_wchar_p, ctypes.c_int, ctypes.c_uint32)
            # Include new files, renamed directories, size and last-write changes.
            handle = first(str(directory), True, 0x01 | 0x02 | 0x08 | 0x10)
            if handle and handle != ctypes.c_void_p(-1).value:
                self.handle = ctypes.c_void_p(handle)
        except (AttributeError, OSError):
            pass

    def changed(self):
        if not self.handle:
            return True
        result = self.kernel.WaitForSingleObject(self.handle, 0)
        if result == 258:  # WAIT_TIMEOUT
            return False
        # Rearm *before* reading so a second edit during a scan isn't missed.
        if result != 0 or not self.kernel.FindNextChangeNotification(self.handle):
            self.close()
        return True

    def poll(self, now):
        changed = self.changed()
        if (changed or self.checked is None or not 0 <= now - self.checked < self.interval
                or self.version is None or "-" in self.version):
            self.version = current_engine_version()
            self.page = page_version()
            self.desktop_ready = desktop_available()
            self.checked = now
            # Recheck timestamp-preserving copies after the fingerprint cache
            # expires. On a quiet disk keep a five-minute missed-event backstop.
            self.interval = 60 if changed else 300
        return self.version

    def close(self):
        if self.handle:
            self.kernel.FindCloseChangeNotification(self.handle)
            self.handle = None


def diagnostics():
    """Share only known fields. Logs, exceptions, device names and paths can identify a user."""
    return {"python": sys.version.split()[0], "engine": app.engine_version,
            "apoInstalled": bool(app.install_dir and app.config_dir),
            "monitorExe": MONITOR_EXE.exists(), "trayExe": TRAY_EXE.exists(), "tray": tray.alive(),
            "ffmpeg": bool(shutil.which("ffmpeg"))}


def key_mtime(subkey):
    """Last-write time of a registry key as a Unix timestamp, or None."""
    try:
        with winreg.OpenKey(HKLM, subkey) as k:
            filetime = winreg.QueryInfoKey(k)[2]
        return filetime / 10_000_000 - 11_644_473_600
    except OSError:
        return None


def boot_time():
    tick = ctypes.windll.kernel32.GetTickCount64
    tick.restype = ctypes.c_ulonglong
    return time.time() - tick() / 1000


def audio_service_pid():
    """Read the Windows Audio service identity, even if registry devices never changed.
    None means unobservable, 0 means known to be unavailable. Never control a service.
    """
    if APO_CONFIG_OVERRIDE or STATE_FILE.parent != APP_DIR or PORT != 47820:
        return None
    try:
        svc = ctypes.WinDLL("advapi32")
        handle, dword = ctypes.c_void_p, ctypes.c_uint32
        svc.OpenSCManagerW.restype = svc.OpenServiceW.restype = handle
        manager = svc.OpenSCManagerW(None, None, 1)  # SC_MANAGER_CONNECT
        if not manager:
            return None
        try:
            audio = svc.OpenServiceW(handle(manager), "Audiosrv", 4)  # SERVICE_QUERY_STATUS
            if not audio:
                return None
            try:
                # SERVICE_STATUS_PROCESS, all nine fields are DWORDs.
                status, needed = (dword * 9)(), dword()
                if svc.QueryServiceStatusEx(handle(audio), 0, status, ctypes.sizeof(status), ctypes.byref(needed)):
                    return (status[7] or None) if status[1] == 4 else 0  # SERVICE_RUNNING
            finally:
                svc.CloseServiceHandle(handle(audio))
        finally:
            svc.CloseServiceHandle(handle(manager))
    except (AttributeError, OSError):
        pass
    return None


def apo_paths():
    try:
        with winreg.OpenKey(HKLM, APO_KEY) as k:
            install = winreg.QueryValueEx(k, "InstallPath")[0]
            config = winreg.QueryValueEx(k, "ConfigPath")[0]
        return Path(install), Path(APO_CONFIG_OVERRIDE or config)
    except OSError:
        return None, Path(APO_CONFIG_OVERRIDE) if APO_CONFIG_OVERRIDE else None


def apo_device_ids():
    """Endpoint GUIDs that Equalizer APO's Device Selector has been attached to."""
    ids = set()
    try:
        with winreg.OpenKey(HKLM, APO_KEY + r"\Child APOs") as k:
            i = 0
            while True:
                try:
                    ids.add(winreg.EnumKey(k, i).lower())
                except OSError:
                    break
                i += 1
    except OSError:
        pass
    return ids


def capture_devices():
    devices = endpoints(CAPTURE_KEY)
    devices.sort(key=lambda d: (not d["apo"], d["name"].casefold(), d["adapter"].casefold()))
    return devices


def playback_devices():
    """Active outputs, with whether Equalizer APO is attached (only those get the Sound modes)."""
    devices = endpoints(RENDER_KEY)
    devices.sort(key=lambda d: (not d["apo"], d["adapter"].lower(), d["name"].lower()))
    return devices


def endpoints(key):
    attached = apo_device_ids()
    devices = []
    try:
        root = winreg.OpenKey(HKLM, key)
    except OSError:
        return devices
    with root:
        i = 0
        while True:
            try:
                guid = winreg.EnumKey(root, i)
            except OSError:
                break
            i += 1
            try:
                with winreg.OpenKey(root, guid) as dk:
                    state = winreg.QueryValueEx(dk, "DeviceState")[0]
                if state != 1:  # don't query formats for disconnected endpoints
                    continue
                with winreg.OpenKey(root, guid + r"\Properties") as pk:
                    name = winreg.QueryValueEx(pk, PKEY_ENDPOINT_NAME)[0]
                    adapter = winreg.QueryValueEx(pk, PKEY_ADAPTER_NAME)[0]
                    try:
                        # 8-byte property header, then WAVEFORMATEX: tag, channels, sample rate
                        blob = winreg.QueryValueEx(pk, PKEY_DEVICE_FORMAT)[0]
                        channels, rate = struct.unpack_from("<HI", blob, 10)
                    except (OSError, TypeError, struct.error):
                        channels, rate = None, None
            except OSError:
                continue
            gid = guid.lower()
            devices.append({"id": gid, "name": name, "adapter": re.sub(r"^\d+-\s*", "", adapter),
                            "apo": gid in attached, "apoKey": rf"{APO_KEY}\Child APOs\{guid}",
                            "channels": channels, "rate": rate})
    return devices


def device_pattern(dev):
    if not dev:
        return "MicControl-no-device-selected"
    # Equalizer APO matches when every word appears in the device name + connection name.
    return re.sub(r"[;\r\n]", " ", f"{dev['adapter']} {dev['name']}")


HOTKEY_MODS = ("ctrl", "alt", "shift", "win")
HOTKEY_KEY = re.compile(r"^(?:[a-z0-9]|f(?:[1-9]|1[0-9]|2[0-4])|pause|scrolllock|insert|home|end|pageup|pagedown)$")


def clean_hotkey(raw):
    """A global shortcut as "ctrl+alt+m" (modifiers in a fixed order), or None when it isn't a safe one.
    At least Ctrl, Alt or Win is required, so a shortcut can never swallow a plain letter while typing."""
    if not isinstance(raw, str):
        return None
    parts = [p.strip() for p in raw.lower().split("+") if p.strip()]
    mods = {p for p in parts if p in HOTKEY_MODS}
    keys = [p for p in parts if p not in HOTKEY_MODS]
    if len(keys) != 1 or not HOTKEY_KEY.match(keys[0]) or not mods & {"ctrl", "alt", "win"}:
        return None
    return "+".join([m for m in HOTKEY_MODS if m in mods] + keys)


def clean_level(raw):
    """What Auto level measured: {speech, noise, peak (dBFS), gain (dB), when}. None unless complete."""
    if not isinstance(raw, dict):
        return None
    out = {}
    for key, lo, hi in (("speech", -90, 0), ("noise", -120, 0), ("peak", -90, 6), ("gain", -12, 24)):
        v = chain._clamp_number(raw.get(key), lo, hi, precision=1)
        if v is None:
            return None
        out[key] = v
    out["when"] = str(raw.get("when") or time.strftime("%Y-%m-%d %H:%M"))[:16]
    return out


def clamp_volume(v, fallback=1.0):
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return fallback  # junk never jumps the volume up
    try:
        return min(1.5, max(0.0, float(v))) if math.isfinite(v) else fallback
    except OverflowError:
        return fallback


def headphone_output(device):
    name, adapter = device["name"].lower(), device["adapter"].lower()
    if any(word in name or word in adapter for word in
           ("virtual", "cable", "voicemeeter", "loopback", "stereo mix", "sonar", "audio relay", "vb-audio")):
        return False
    return name in ("headphones", "headset", "earphones", "earbuds") or (
        name == "speakers" and adapter in ("chat-audeze maxwell", "game-audeze maxwell",
                                           "usb-audeze maxwell game", "usb-audeze maxwell chat"))


class MonitorControls:
    """One pending volume per helper. Never wait for a full pipe under the mixer lock."""

    def __init__(self, pipe):
        self.wake = threading.Event()
        self.latest = None
        self.thread = threading.Thread(target=self._write, args=(pipe,), name="monitor-volume", daemon=True)
        self.thread.start()

    def post(self, volume):
        self.latest = volume
        self.wake.set()

    def _write(self, pipe):
        last = None
        try:
            while True:
                self.wake.wait()
                self.wake.clear()
                value = self.latest
                command = "q\n" if value is None else f"v {value:.3f}\n"
                if command != last:
                    pipe.write(command)
                    pipe.flush()
                    last = command
                if value is None:
                    return
        except (OSError, ValueError):
            pass  # A device reset or forced stop closes the old process's pipe.


class Monitor:
    """"Hear yourself": runs monitor/MicMonitor.exe, which plays the processed mic (what apps hear) to an
    output with the least delay Windows allows. It stops by itself if this process goes away (its stdin
    closes), and is restarted here if it ever dies while it should be on (e.g. a USB dropout)."""

    START_TIMEOUT = 15  # opening a driver can take longer than an ordinary callback
    STATUS_TIMEOUT = 6  # one status per second, even for a silent input
    STABLE_AFTER = 15
    # A local listen must not enter a chat cable. Don't ban ordinary headset
    # software just because its name includes "virtual" or "surround".
    RELAY_NAME = re.compile(
        r"\b(?:vb[ -]?(?:audio[ -]?)?(?:virtual[ -]?)?cable|virtual[ -](?:audio[ -])?cable|"
        r"cable(?:[ -][a-z])?(?: \d+ch)? (?:in(?:put)?|out(?:put)?)|voice[ -]?meeter|"
        r"loop[ -]?back|stereo mix|audio[ -]?relay)\b", re.IGNORECASE)
    RELAY_ERROR = "Select speakers or headphones in Settings. Chat cables and loopback outputs are blocked."

    def __init__(self, saved):
        saved = saved if isinstance(saved, dict) else {}
        self.output = str(saved.get("output") or "default")[:200]
        self.volume = clamp_volume(saved.get("volume", 1.0))
        self.mode = saved.get("mode") if saved.get("mode") in MONITOR_MODES else "auto"
        self.on = False
        self.proc = None
        self.controls = None
        # Never persist an open microphone, headphone preview or cable return.
        self.source, self.pinned, self.preview = "mic", None, None
        self.stopped_reason = None
        self.running_for = None   # (capture id, output id, exclusive) the running process was started with
        self.status = {}
        self.error = None
        self.failures = 0
        self.retry_at = 0
        self.started_at = self.last_status_at = None
        self.recoveries = 0
        self._recovering = False
        self.outputs = []
        self.outputs_at = None    # monotonic time of last refresh, None before first use
        self.enumerated_at = None  # full list (including names) vs a fast role-only refresh
        self.needs_enumeration = False
        self.relay_ids = frozenset()
        self.output_generation = 0
        self.listing = threading.Lock()  # one native enumeration even when multiple windows open
        self.lock = threading.Lock()

    def settings(self):
        return {"output": self.output, "volume": self.volume, "mode": self.mode}

    def list_outputs(self, max_age=10):
        """The outputs Windows has right now. Asking Windows means starting MicMonitor.exe, so the answer is
        cached and refreshed in the background: nothing that holds the settings ever waits for it (only the
        very first call does, once)."""
        if not MONITOR_EXE.exists():
            return self.outputs
        if max_age <= 0:
            # If another refresh is running it cannot consume this hotplug.
            self.needs_enumeration = True
        first = self.outputs_at is None
        if (first or self.needs_enumeration or time.monotonic() - self.outputs_at > max_age) and self.listing.acquire(blocking=first):
            if first and self.outputs_at is not None:  # finished while waiting for the first result
                self.listing.release()
            elif first:
                self._list()
            else:
                try:
                    threading.Thread(target=self._list, args=(max_age > 0,), daemon=True, name="list-outputs").start()
                except RuntimeError:
                    self.listing.release()
                    raise
        return self.outputs

    def _list(self, roles_only=False):
        try:
            roles_only = roles_only and not self.needs_enumeration
            self.needs_enumeration = False
            outputs = None
            # Hotplug, resume and a different output list force a full scan.
            # Keep a periodic full fallback even if Windows drops a notification.
            if (roles_only and self.enumerated_at is not None
                    and 0 <= time.monotonic() - self.enumerated_at < 120):
                try:
                    media, chat = mic_watch.default_outputs()
                    known = {o["id"] for o in self.outputs}
                    if media in known and (chat is None or chat in known):
                        outputs = [dict(o, default=o["id"] == media, comms=o["id"] == chat) for o in self.outputs]
                except (OSError, AttributeError):
                    pass  # Use the bounded native helper on older/unavailable Windows APIs.
            if outputs is None:
                out = subprocess.run([str(MONITOR_EXE), "--list"], capture_output=True, text=True, timeout=5,
                                     creationflags=NO_WINDOW).stdout
                found = json.loads(out)
                if not isinstance(found, list):
                    raise ValueError("Invalid output list")
                outputs = [o for o in found if isinstance(o, dict) and isinstance(o.get("id"), str)]
                self.enumerated_at = time.monotonic()
            if self.outputs != outputs:
                self.outputs = outputs
                self.output_generation += 1
        except (OSError, ValueError, subprocess.SubprocessError) as e:
            log(f"couldn't list outputs: {e}")
        finally:
            self.outputs_at = time.monotonic()
            self.listing.release()

    def identify_relays(self, devices):
        # Reuse the existing endpoint scan. The adapter can still identify a
        # virtual driver when a user has renamed its friendly endpoint.
        self.relay_ids = frozenset(
            "{0.0.0.00000000}." + d["id"].casefold() for d in devices
            if self.RELAY_NAME.search(d.get("adapter") or "") or self.RELAY_NAME.search(d.get("name") or ""))

    def is_relay(self, out):
        return bool(out and (out["id"].casefold() in self.relay_ids or self.RELAY_NAME.search(out.get("name") or "")))

    @staticmethod
    def selected(outputs, output):
        if output == "default":
            return next((o for o in outputs if o.get("default")), None)
        return next((o for o in outputs if o["id"] == output), None)

    def target(self, capture_guid):
        """Pin even the default to its checked ID. Never open the helper on an unresolved default."""
        out = self.selected(self.list_outputs(), self.output)
        if not out or not out["id"] or out["id"] == "default" or self.is_relay(out):
            return None
        if self.mode == "auto":  # exclusive only where it can't silence other apps: outputs Windows doesn't default to
            exclusive = not out.get("default") and not out.get("comms")
        else:
            exclusive = self.mode == "exclusive"
        return ("{0.0.1.00000000}." + capture_guid, out["id"], exclusive)

    def sync(self, capture_guid):
        """Start, stop or restart the process to match what's wanted. Called on changes and every second."""
        with self.lock:
            if self.source == "preview":
                return  # A separate Rust worker owns this stream. Never open the raw mic.
            if self.source == "cable":
                capture_guid = self.pinned[0]
            want = self.target(capture_guid) if self.on and capture_guid and MONITOR_EXE.exists() else None
            if self.on and not want and self.is_relay(self.selected(self.outputs, self.output)):
                # A Windows default switch to a chat cable ends the session.
                # Do not restart it later on an unreviewed output.
                self._shutdown("Monitoring stopped. " + self.RELAY_ERROR)
                return
            if want != self.running_for:
                self.failures, self.retry_at = 0, 0  # reconnect immediately on a route change
            if not self.on:
                self._recovering = False
                self.error = None
            elif not want:
                self._recovering = True
            alive = self.proc is not None and self.proc.poll() is None
            if alive and self.running_for == want:
                # WASAPI can stop returning from a driver call while its process stays alive.
                # A heartbeat measures helper health, never the loudness of a user's mic.
                last = self.last_status_at
                deadline = (self.started_at + self.START_TIMEOUT if last is None
                            else last + self.STATUS_TIMEOUT)
                if time.monotonic() >= deadline:
                    self._stop(force=True)
                    self._failed("Monitor stopped responding.")
                return
            if alive:
                self._stop()
            elif self.proc is not None:  # it exited on its own
                self._stop()
                if want and self.running_for == want:
                    self._failed(self.error or "Monitor exited unexpectedly.")
            if self.on and not MONITOR_EXE.exists():
                self.error = "The monitor program is missing (monitor\\bin\\MicMonitor.exe)."
            elif self.on and not capture_guid:
                self.error = "Monitoring paused. Waiting for the selected microphone and Windows processing."
            elif self.on and not want:
                self.error = "Monitoring paused. Reconnect the selected output or choose another one."
            if not want:
                self.running_for = None
            elif time.monotonic() >= self.retry_at:
                self._start(want)

    def reset_direct(self):
        """Discard an obsolete driver stream during a direct device or service change."""
        with self.lock:
            if self.source != "mic" or not self.on:
                return
            if self.proc is not None:
                self._stop(force=True)
            self.running_for = None
            self.failures, self.retry_at, self.error = 0, 0, None
            self._recovering = True

    def _failed(self, reason):
        self._recovering = True
        self.failures += 1
        delay = min(30, 2 ** min(self.failures - 1, 5))
        self.retry_at, self.error = time.monotonic() + delay, reason
        log(f"monitor stopped: {reason} Retrying in {delay} s.")

    def _start(self, want):
        cap, out, exclusive = want
        args = [str(MONITOR_EXE), "--capture", cap, "--render", out, "--volume", f"{self.volume:.3f}"]
        if exclusive:
            args.append("--exclusive")
        try:
            self.proc = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                         text=True, bufsize=1, creationflags=NO_WINDOW)
        except OSError as e:
            self.running_for = want
            self._failed(f"Couldn't start the monitor: {e}")
            return
        self.running_for, self.status, self.error = want, {}, None
        self.started_at, self.last_status_at, self.retry_at = time.monotonic(), None, 0
        threading.Thread(target=self._read, args=(self.proc,), daemon=True).start()

    def _read(self, proc):
        for line in proc.stdout:
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            if not isinstance(msg, dict):
                continue
            with self.lock:
                # A dying helper must never update the replacement's heartbeat or error.
                if proc is not self.proc:
                    return
                if "error" in msg:
                    err = str(msg["error"])
                    hint = next((h for code, h in MONITOR_ERRORS.items() if code in err), None)
                    self.error = hint or f"Monitor: {err}"
                elif (type(msg.get("latencyMs")) in (float, int) and msg["latencyMs"] >= 0
                      and all(not isinstance(v, float) or math.isfinite(v) for v in msg.values())):
                    self.status = msg
                    self.error = None
                    self.last_status_at = time.monotonic()
                    if self._recovering:
                        self.recoveries += 1
                        self._recovering = False
                    # One good block between crashes cannot defeat exponential backoff.
                    if self.last_status_at - self.started_at >= self.STABLE_AFTER:
                        self.failures = 0

    def _stop(self, force=False):
        proc = self.proc
        controls, self.controls = self.controls, None
        if controls is not None:
            controls.post(None)
        if proc and proc.poll() is None:
            if not force:
                try:
                    if controls is None:
                        # No volume command was issued. This is the only write
                        # on the pipe, so it cannot queue behind earlier edits.
                        proc.stdin.write("q\n")
                        proc.stdin.flush()
                    proc.wait(2)
                except (OSError, ValueError, subprocess.TimeoutExpired):
                    pass
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=1)
        self.proc, self.status = None, {}
        self.started_at = self.last_status_at = None

    def set_volume(self, v):
        with self.lock:
            self.volume = clamp_volume(v, self.volume)
            if self.proc and self.proc.poll() is None:
                try:
                    if self.controls is None:
                        self.controls = MonitorControls(self.proc.stdin)
                    self.controls.post(self.volume)
                except RuntimeError:
                    self._stop(force=True)
                    self._failed("Couldn't start the monitor volume controller.")

    def shutdown(self, reason=None):
        with self.lock:
            self._shutdown(reason)

    def _shutdown(self, reason):
        if self.preview is not None:
            self.preview.stop()
            self.preview = None
        self.source, self.pinned = "mic", None
        self.stopped_reason = reason
        self.on = False
        self._recovering = False
        self.failures, self.retry_at, self.error = 0, 0, None
        self._stop()
        self.running_for = None

    def activity(self):
        worker = self.preview
        if worker is not None:
            s = worker.status
            age = time.monotonic() - worker.last
            running = bool(worker.serial and not worker.done.is_set() and not s.get("ended")
                           and 0 <= age < 1 and s.get("cableFrames"))
            pending = worker.serial != worker.desired[0]
            stats = {"mode": "shared", "latencyMs": live_engine.path_delay(s),
                     "underruns": s.get("underruns", 0), "outputPeriodMs": s.get("outputPeriodMs", 0),
                     "muted": s.get("muted", False)} if running else {}
            return {"on": True, "source": "preview", "running": running, "status": stats,
                    "fresh": running, "ageMs": round(age * 1000) if worker.serial and age >= 0 else None,
                    "pending": pending, "error": None, "retryInMs": 0,
                    "failures": 0, "recoveries": 0}
        proc, last, status = self.proc, self.last_status_at, self.status
        alive = self.on and proc is not None and proc.poll() is None and proc is self.proc
        age = time.monotonic() - last if alive and last is not None else None
        fresh = age is not None and 0 <= age < self.STATUS_TIMEOUT and not self.error
        # A helper can be alive while opening a device or hung in a driver call.
        # Never show a frozen peak or old latency as a current measurement.
        visible = alive and not self.error and (age is None or fresh)
        return {"on": self.on, "source": self.source, "running": fresh, "status": status if visible else {},
                "fresh": fresh, "ageMs": round(age * 1000) if age is not None and age >= 0 else None,
                "pending": alive and not fresh and not self.error,
                "retryInMs": max(0, round((self.retry_at - time.monotonic()) * 1000)) if self.on and self.retry_at else 0,
                "failures": self.failures, "recoveries": self.recoveries,
                "error": self.error if self.on else self.stopped_reason}

    def public(self):
        return {**self.activity(), **self.settings(),
                "outputs": [dict(id=o["id"], name=o.get("name"), default=o.get("default"), comms=o.get("comms"),
                                 relay=self.is_relay(o)) for o in self.outputs]}


class TrayIcon:
    """The tray icon (tray/bin/MicTray.exe). While it runs, closing the window doesn't stop the engine:
    the sound keeps running, the monitor keeps playing, and the window comes back from the tray."""

    GIVE_UP_AFTER = 5  # exits in a row, each within a minute of starting

    def __init__(self):
        self.proc = None
        self.failures = 0
        self.stalls = 0
        self.retry_at = 0
        self.started_at = 0
        self.gave_up = False

    def alive(self):
        proc = self.proc
        return proc is not None and proc.poll() is None

    def problem(self):
        """In words, why there is no tray icon although there should be one (None when all is well)."""
        if not TRAY_EXE.exists():
            return "The tray icon program is missing (tray\\bin\\MicTray.exe)."
        if self.gave_up:
            return "The tray icon keeps closing right after it starts. Check the x64 .NET Desktop Runtime with setup.bat, then reopen Mic Control."
        return None

    def keep(self) -> bool:
        """Supervise the tray and keep the controller alive while it runs or awaits a retry."""
        if self.alive():
            return True
        if self.gave_up or not TRAY_EXE.exists():
            return False
        if ctypes.windll.user32.GetSystemMetrics(0x2000):  # SM_SHUTTINGDOWN: Windows is ending this session
            return False  # do not race Windows by recreating a tray process it just closed
        if time.monotonic() < self.retry_at:
            return True
        if self.proc is not None:
            # A tray icon that keeps dying is retried ever more slowly; one that ran fine for a while starts over.
            uptime = time.monotonic() - self.started_at
            code = self.proc.poll()
            # A reported stall proves that the runtime started. An extended
            # shell outage can span many launches. Retry at most once a minute
            # after the initial backoff, even if Windows recovers much later.
            stalled = code in (86, 87)
            if stalled:
                self.stalls = min(6, self.stalls + 1) if uptime < 60 else 1
                self.failures = 0
            else:
                self.failures = self.failures + 1 if uptime < 60 else 1
                self.stalls = 0
            self.proc = None
            if self.failures >= self.GIVE_UP_AFTER:
                # e.g. the .NET runtime is missing: Windows shows a dialog on every start, so stop asking for one
                self.gave_up = True
                log("the tray icon keeps exiting right after it starts; not trying again until Mic Control restarts "
                    "(is the .NET 9 Desktop Runtime installed? run setup.bat)")
                return False
            # A pump timeout is confined to the small tray process. Recreate
            # it promptly, without restarting the audio controller or touching APO.
            if not stalled or self.stalls > 1:
                delay = min(60, 2 ** (self.stalls or self.failures))
                self.retry_at = time.monotonic() + delay
                log(f"tray icon exited after {uptime:.1f} s (exit code {code}), retrying in {delay} s")
                return True
            cause = "message loop" if code == 86 else "popup"
            log(f"tray {cause} stalled after {uptime:.1f} s, restarting the icon and shortcut")
        self.started_at = time.monotonic()
        try:
            # it reads stdin until it closes, so it exits with this process, however this process ends
            self.proc = subprocess.Popen([str(TRAY_EXE), "--port", str(PORT)], stdin=subprocess.PIPE,
                                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=NO_WINDOW)
        except OSError as e:
            log(f"couldn't start the tray icon: {e}")
            self.retry_at = time.monotonic() + 60
        return True

    def stop(self):
        proc, self.proc = self.proc, None
        if proc and proc.poll() is None:
            try:
                proc.stdin.close()
                proc.wait(2)
            except (OSError, ValueError, subprocess.TimeoutExpired):
                proc.kill()


def autostart_command():
    pyw = Path(sys.executable).with_name("pythonw.exe")
    return f'"{pyw if pyw.exists() else sys.executable}" "{CODE_FILES[0]}" --no-window'


def autostart_value():
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
            return winreg.QueryValueEx(k, RUN_NAME)[0]
    except OSError:
        return None


def autostart_enabled():
    return bool(autostart_value())


def repair_autostart():
    """The login entry holds full paths. If the app folder was moved or Python was updated since it was written,
    it points at nothing and Mic Control silently stops starting with Windows: put it right."""
    value = autostart_value()
    if value and value != autostart_command():
        try:
            set_autostart(True)
            log("updated the start-with-Windows entry (the app or Python moved)")
        except OSError as e:
            log(f"couldn't update the start-with-Windows entry: {e}")


def set_autostart(on):
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
        if on:
            winreg.SetValueEx(k, RUN_NAME, 0, winreg.REG_SZ, autostart_command())
        else:
            try:
                winreg.DeleteValue(k, RUN_NAME)
            except FileNotFoundError:
                pass


def has_application_errors(query):
    """A native empty-result check avoids launching wevtutil on every idle poll.

    Only a confirmed empty query skips the full reader. Keep the existing bounded
    fallback for actual crash records, timeouts and systems without this API.
    """
    try:
        events = ctypes.WinDLL("wevtapi", use_last_error=True)
        events.EvtQuery.restype = ctypes.c_void_p
        result = events.EvtQuery(None, "Application", query, 0x201)  # ChannelPath | ReverseDirection
        if not result:
            return True
        handle = ctypes.c_void_p(result)
        try:
            event, count = ctypes.c_void_p(), ctypes.c_uint32()
            if not events.EvtNext(handle, 1, ctypes.byref(event), 100, 0, ctypes.byref(count)):
                return ctypes.get_last_error() != 259  # ERROR_NO_MORE_ITEMS
            if event:
                events.EvtClose(event)
            return True
        finally:
            events.EvtClose(handle)
    except (AttributeError, OSError):
        return True


def audio_crashes(since):
    """(epoch seconds, module) for audiodg crashes. None means the log could not be read."""
    minutes = max(1, int((time.time() - since) / 60) + 1)
    query = f"*[System[(EventID=1000) and TimeCreated[timediff(@SystemTime) <= {minutes * 60000}]]]"
    if not has_application_errors(query):
        return []
    try:
        # Structured event data keeps working with localized Windows installations.
        result = subprocess.run(["wevtutil", "qe", "Application", f"/q:{query}", "/f:xml", "/uni:true",
                                 "/rd:true", "/c:20"], capture_output=True, timeout=5, creationflags=NO_WINDOW)
        if result.returncode:
            return None
        raw = result.stdout
        encoding = "utf-16-le" if raw.startswith(b"\xff\xfe") or b"\x00" in raw[:8] else "utf-8"
        xml = raw.decode(encoding).lstrip("\ufeff")
        xml = re.sub(r"<\?xml[^?]*\?>", "", xml)
        events = ET.fromstring("<events>" + xml + "</events>")
    except (OSError, subprocess.SubprocessError, UnicodeError, ET.ParseError):
        return None
    found = []
    for event in events.findall(".//{*}Event"):
        stamp = event.find("{*}System/{*}TimeCreated")
        fields = event.findall("{*}EventData/{*}Data")
        data = {f.get("Name"): (f.text or "").strip() for f in fields}
        # Older Application Error records use unnamed fields in the same order.
        app_name = data.get("AppName") or (fields[0].text if fields else None)
        module = data.get("ModuleName") or (fields[3].text if len(fields) > 3 else None)
        if not module or stamp is None or Path(app_name or "").name.lower() != "audiodg.exe":
            continue
        try:
            t = datetime.fromisoformat(stamp.get("SystemTime", "").replace("Z", "+00:00")).timestamp()
        except (OSError, OverflowError, ValueError):
            continue
        if t > since:
            found.append((t, Path(module).name))
    return found


def signal_desktop(action):
    """Notify the local native window without blocking the audio watchdog."""
    return desktop_event(action)


def desktop_event(action, *, read_only=False):
    if PORT != 47820 or DATA_DIR != APP_DIR or "--port" in sys.argv:
        return False
    try:
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.OpenEventW.restype = ctypes.c_void_p
        k32.OpenEventW.argtypes = (ctypes.c_uint32, ctypes.c_bool, ctypes.c_wchar_p)
        h = k32.OpenEventW(0x00100000 if read_only else 2, False, f"Local\\MicControl.Desktop.{action}.47820")
        if not h:
            return False
        try:
            if read_only:
                return k32.WaitForSingleObject(ctypes.c_void_p(h), 0) == 0
            return bool(k32.SetEvent(ctypes.c_void_p(h)))
        finally:
            k32.CloseHandle(ctypes.c_void_p(h))
    except OSError:
        return False


def show_existing_window(wanted="Mic Control"):
    """Bring back the Mic Control (or player) window, also one hidden in the tray. False if there is none."""
    if wanted == "Mic Control" and signal_desktop("Show"):
        return True
    user32 = ctypes.windll.user32
    found = []
    proc = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

    def check(h, _):
        title, cls = ctypes.create_unicode_buffer(256), ctypes.create_unicode_buffer(256)
        user32.GetClassNameW(ctypes.c_void_p(h), cls, 256)
        if not cls.value.startswith("Chrome_WidgetWin"):
            return True  # do not send WM_GETTEXT to unrelated in-process helper windows
        user32.GetWindowTextW(ctypes.c_void_p(h), title, 256)
        if title.value == wanted:
            found.append(h)
            return False
        return True

    user32.EnumWindows(proc(check), None)
    if not found:
        return False
    h = ctypes.c_void_p(found[0])
    user32.ShowWindowAsync(h, 5)   # a hung browser must not block the engine
    user32.ShowWindowAsync(h, 9)
    user32.SetForegroundWindow(h)
    return True


class WatchedLock:
    """A lock that knows who holds it and since when, so a hang can be detected and located."""

    def __init__(self):
        self._lock = threading.Lock()
        self.owner = None
        self.since = 0.0

    def acquire(self, blocking=True, timeout=-1):
        ok = self._lock.acquire(blocking, timeout)
        if ok:
            self.owner, self.since = threading.current_thread(), time.monotonic()
        return ok

    def release(self):
        self.owner = None
        self._lock.release()

    __enter__ = acquire

    def __exit__(self, *exc):
        self.release()

    def locked(self):
        return self._lock.locked()

    def held_for(self):
        return time.monotonic() - self.since if self._lock.locked() else 0.0

    def holder_stack(self):
        owner = self.owner
        frame = sys._current_frames().get(owner.ident) if owner else None
        return "".join(traceback.format_stack(frame)) if frame else "(unknown)"


class RegistrySignal:
    """Read-only Windows notifications. A missing/inaccessible key falls back to periodic scans."""

    def __init__(self, path):
        self.key = self.event = None
        try:
            self.key = winreg.OpenKey(HKLM, path, 0, winreg.KEY_NOTIFY)
            self.kernel = ctypes.WinDLL("kernel32")
            self.kernel.CreateEventW.restype = ctypes.c_void_p
            self.notify = ctypes.WinDLL("advapi32").RegNotifyChangeKeyValue
            handle = self.kernel.CreateEventW(None, False, False, None)  # auto-reset
            if not handle:
                raise OSError("could not create endpoint event")
            self.event = ctypes.c_void_p(handle)
            self.arm()
        except (OSError, AttributeError):
            self.close()

    def arm(self):
        # Watch the subtree for key creation/deletion and value writes. The same watchdog
        # thread owns the asynchronous notification and rearms it before reading the devices.
        if self.notify(ctypes.c_void_p(int(self.key)), True, 0x01 | 0x04, self.event, True):
            self.close()

    def changed(self):
        if not self.event:
            return None
        result = self.kernel.WaitForSingleObject(self.event, 0)
        if result == 258:  # WAIT_TIMEOUT
            return False
        if result != 0:
            self.close()
            return None
        self.arm()
        return True

    def close(self):
        if self.key is not None:
            self.key.Close()
            self.key = None
        if self.event:
            self.kernel.CloseHandle(self.event)
            self.event = None


class LevelLease(NamedTuple):
    expires: float
    previous: bool
    token: str | None
    device: dict | None
    settings: dict


class VoiceLease(NamedTuple):
    token: str
    expires: float
    previous: bool
    device: dict
    route: str


@contextmanager
def board_guard(timeout=0):
    """Serialize routing changes without queuing the mixer behind optional audio I/O."""
    instance = board
    if instance is not None and not instance.lock.acquire(timeout=timeout):
        raise ValueError("Soundboard is busy. Retry after the current operation finishes.")
    try:
        if instance is not None:
            instance.reap()
        yield instance
    finally:
        if instance is not None:
            instance.lock.release()


class MixChanged(ValueError):
    """A Studio edit was based on a mix another client has already replaced."""


class MicControl:
    def __init__(self):
        self.lock = WatchedLock()
        self.lib = chain.Library()
        self._preserve_settings = set()
        data, restored = load_settings(self._preserve_settings)
        self.live = live_engine.Engine(data.get("live") if isinstance(data.get("live"), dict) else {})
        # Carry forward a previous Smart Gate choice just once. After migration
        # direct microphone settings are independent of optional cable profiles.
        self.lib.direct_smart = data.get("directSmartGate", self.live.smart or self.live.adaptive) is True
        self.lib.smart_installed = False
        # shown once in the window, then dismissed
        self.notice = {
            "backup": "Mic Control restored the settings backup. Check the mix and unmute when ready.",
            "daily": "Mic Control restored a daily copy. Check the mix and unmute when ready.",
            "locked": "Settings were unavailable at startup. Check your mix before unmuting.",
            "damaged": "Mic Control could not recover a complete mix. Check your settings before unmuting.",
        }.get(restored)
        self.applied = chain.sanitize(data.get("applied"), self.lib)
        if restored:
            # Even settings.backup.json may predate a mute if the last backup
            # failed. Only a normal startup can trust the saved mute switches.
            self.applied["mute"] = True
            self.applied["guitar"]["mute"] = True
        self.current = copy.deepcopy(self.applied)
        self.builtin = chain.builtin_presets(self.lib)
        self.builtin_guitar = chain.builtin_guitar_presets(self.lib)
        saved_presets = data.get("presets") if isinstance(data.get("presets"), dict) else {}
        self.presets = {str(k)[:40]: chain.sanitize(v, self.lib) for k, v in list(saved_presets.items())[:MAX_PRESETS]
                        if str(k)[:40] not in self.builtin}
        self.guitar_presets = {}
        saved_guitar = data.get("guitarPresets") if isinstance(data.get("guitarPresets"), dict) else {}
        for k, v in list(saved_guitar.items())[:MAX_PRESETS]:
            if str(k)[:40] not in self.builtin_guitar:
                self.guitar_presets[str(k)[:40]] = chain.sanitize({"route": "guitar", "guitar": v}, self.lib)["guitar"]
        self.device_id = data.get("device") if isinstance(data.get("device"), str) else None
        # name/adapter of the chosen mic, kept so a brief USB dropout doesn't turn the config into "no device"
        info = data.get("deviceInfo")
        self.device_info = info if (isinstance(info, dict) and info.get("id") == self.device_id
            and (self.device_id is not None or info.get("needsSelection") is True)
            and all(isinstance(info.get(k), str) for k in ("name", "adapter"))) else None
        self.monitor = Monitor(data.get("monitor"))
        # crash guard: plugins that crashed the audio service, switched off until the user turns them back on
        guard = data.get("crashGuard") if isinstance(data.get("crashGuard"), dict) else {}
        self.crashed = {pid: str(v)[:40] for pid, v in guard.items() if self.lib.effect_name(pid)}
        self.lib.disabled = set(self.crashed)
        self.crash_checked = time.time()
        self.crashes_seen = set()  # (time, module) already handled: the log is read with a few seconds of overlap
        self.crash_cooldown = {}   # module -> when it was last acted on
        self._pending_recovery_save = False
        self._pending_backup = None
        # The off-switch (Settings > Equalizer APO > Disconnect): config.txt no longer pulls Mic Control in, so
        # mic and outputs are untouched in every app, and the self-repair leaves it that way until Reconnect.
        # "Disconnect and quit" means off while the app is closed: the next start connects it again. Disconnect in
        # Settings stays until Reconnect.
        self.reconnect_on_start = False
        self.detached = data.get("detached") is True and data.get("reconnectOnStart") is not True
        if data.get("detached") is True and not self.detached:
            log("connecting the mic again (it was disconnected by Disconnect and quit)")
        # global shortcut that mutes the mic from any app (registered by the tray icon), e.g. "ctrl+alt+m"
        self.mute_hotkey = clean_hotkey(data.get("muteHotkey")) or ""
        self.hotkey_ok = None      # None = not registered yet, True/False = what the tray reported
        # Auto level: what the last voice check measured (shown in the app; None = never checked)
        self.level = clean_level(data.get("level"))
        # Sound modes: one mode for every output Equalizer APO is attached to; kept on when the app closes
        self.sound = chain.sound_mode(data.get("soundMode"))
        # Preserve a previously active output mode. A stored clip library alone
        # is never consent to start global hotkeys or audio routing.
        features = data.get("features") if isinstance(data.get("features"), dict) else {}
        self.features = {"sound": features.get("sound", self.sound != "off") is True,
                         "soundboard": features.get("soundboard") is True}
        if not self.features["sound"]:
            self.sound = "off"
        self.sound_crash = data.get("soundCrash") if isinstance(data.get("soundCrash"), str) else None
        self.last_sound_text = None
        self.outputs = []
        self.player_holds = {}  # per-window expiry for pausing the live mode while a player is active
        self.level_hold = None   # exclusive, short-lived dry input for Auto level
        self.level_result = None  # only the latest successful take is eligible for review
        self.level_tokens = deque(maxlen=32)  # a cancelled request may arrive before its start
        self.voice_hold = None  # transient only, never saved or exported
        self.bypass = False
        self.mic_error = self.sound_error = self.config_error = None
        self.last_text = None   # what mic.txt holds now; identical writes are skipped
        self._live_mixer = None  # switch values confirmed on disk, even while a write is in flight
        self.last_write = -RELOAD_GAP
        self.flush_timer = None
        self.install_dir, self.config_dir = apo_paths()
        self.devices = []
        self.last_ping = None
        self.last_window = None  # a tray ping alone does not need an active device browser
        self.last_player = None
        self._generation = int.from_bytes(os.urandom(8), "big")  # different even after an engine restart
        # A mixer switch can change twice between two clicks. Keep a separate
        # stamp so unrelated gain previews never block a valid unmute.
        self._switch_generation = self._generation
        self._preset_cache = None
        self._environment = None
        self.closing_at = None
        self.restart_requested = False
        self.update_problem = None  # why updated code on disk was not switched to (shown in the window)
        self.quit_requested = False
        self.retiring = False
        self.engine_version = current_engine_version()
        self.code_watch = None
        self._other_inputs = set()
        self._service_pid = None
        self._service_probe = 0
        self._direct_lost_at = None
        self._direct = dict(status="setup", interruptions=0, recoveries=0, lastReason="", lastRecoveryMs=None)
        self.voice_history = mic_watch.History(STATE_FILE.with_name("voice-history.json"))
        self.mic_watch = mic_watch.MicWatch(self.watched_mic, log)  # started by main(): the real app only
        self.input_change = None    # Windows changed the mic's format while the app ran (shown until dismissed)
        self._voice = None          # last advice from the level meter
        # "It's fine like this": the shortfall the user accepted. Speak up again only when it gets clearly worse.
        self.quiet_ok = chain._clamp_number(data.get("quietOk"), 0, 60, precision=1)
        self.refresh_devices(recovering=bool(restored))
        if self.device_info and self.device_id is None:
            self.notice = "Several inputs match the restored microphone. Select one in Settings before unmuting."

    # ----- devices -------------------------------------------------------
    def watched_mic(self):
        """The input whose Windows level meter is worth reading, or None. Called from the watcher's thread:
        plain reads only, never the settings lock."""
        return self.device_id if (self.device_id and not self.live.active and not self.applied["mute"]
                                  and self.mic_connected()) else None

    def voice_advice(self):
        """Is the voice reaching the app at the level the sound is built for? None until enough speech was heard."""
        s = self.applied
        if not self.watched_mic() or not s["enabled"]:
            self._voice = None
            return None
        estimate, clipping = self.mic_watch.read()
        if estimate and self.level and estimate["speech"] < self.level["speech"] - mic_watch.UNLIKELY:
            estimate = None
        was = bool(self._voice and self._voice["status"] == "quiet")
        advice = mic_watch.advice(estimate, s["gain"], chain.LEVEL_TARGET, clipping, was)
        if advice and advice["status"] != (self._voice or {}).get("status", "ok"):
            log(f"mic level: {advice['status']} (voice {advice['speech']} dB, peak {advice['peak']} dB, boost {s['gain']:g} dB, suggested {advice['boost']})")
        self._voice = advice
        if advice and advice["status"] == "quiet":
            advice["dismissed"] = self.quiet_ok is not None and advice["short"] < self.quiet_ok + 4
        return advice

    def note_voice(self, now=None):
        """Keep a point of the voice level now and then while the user talks (called by the watchdog)."""
        if not self.watched_mic():
            return
        heard, dev = self.mic_watch.heard(), self.device()
        if not heard or not dev or (self.level and heard["speech"] < self.level["speech"] - mic_watch.UNLIKELY):
            return
        now = time.time() if now is None else now
        if self.voice_history.due(dev["id"], heard["speech"], now) and self.voice_history.add(
                t=round(now), gain=self.applied["gain"], source="live", device=dev["id"], channels=dev["channels"], **heard):
            self.save_history()

    def note_level(self, level, device, channels=None):
        try:
            t = time.mktime(time.strptime(level["when"], "%Y-%m-%d %H:%M"))
        except (ValueError, OverflowError):
            return False
        return self.voice_history.add(t=t, speech=level["speech"], room=level["noise"], gain=level["gain"], source="auto", device=device, channels=channels)

    def save_history(self):
        try:
            write_atomic(self.voice_history.path, self.voice_history.text())
        except OSError as e:
            log(f"couldn't save the voice level history: {e}")  # the next point tries again

    def recover_history(self):
        """First start with a history: earlier Auto level results are still in the daily settings copies."""
        if self.voice_history.path.exists():
            return
        found = False
        for path in [*sorted(history_dir().glob("settings-????-??-??.json")), STATE_FILE]:
            try:
                data = json.loads(path.read_text(encoding="utf-8-sig"))
                level, device = clean_level(data.get("level")), data.get("device")
            except (OSError, ValueError, AttributeError, RecursionError):
                continue
            if level and isinstance(device, str):
                found = self.note_level(level, device) or found
        if found:
            self.save_history()

    # ----- quick changes from the tray and the Overview ------------------
    def commit_sound(self, current, applied):
        """Make a sound live and save it in one step. If Windows or the disk refuses, everything stays as it was."""
        self.release_measurement(write=False)
        previous = self.current, self.applied, self.bypass, self.level_hold
        self.current, self.applied, self.bypass, self.level_hold = current, applied, False, None
        try:
            self.write_mic(now=True)
            if self.mic_error or self.config_error:
                raise ValueError(self.mic_error or self.config_error)
            self.save()
        except (OSError, ValueError):
            self.current, self.applied, self.bypass, self.level_hold = previous
            self.write_mic(now=True)
            raise

    def use_preset(self, name, builtin):
        """Switch the voice preset. Routing, mute and guitar stay, and so does the boost when the preset would drop
        it by 6 dB or more: a quick switch in the middle of a game must never cost the start of a sentence."""
        settings = (self.builtin if builtin else self.presets).get(name)
        if settings is None:
            raise ValueError("That preset is gone.")
        if self.current != self.applied:
            raise ValueError("Studio has unsaved changes. Apply or revert them first.")
        now = self.current
        new = chain.sanitize(copy.deepcopy(settings), self.lib)
        keep = builtin or now["gain"] - new["gain"] >= 6
        if keep:
            new["gain"], new["gate"]["thresh"] = now["gain"], now["gate"]["thresh"]
        new.update(route=now["route"], mute=now["mute"], enabled=True, guitar=copy.deepcopy(now["guitar"]))
        self.commit_sound(new, copy.deepcopy(new))
        log(f"preset: {name}" + (" (boost kept)" if keep and not builtin else ""))

    def active_preset(self, current=None, presets=None):
        """The preset the current sound came from, or None. Built-ins leave boost and gate threshold to the user."""
        def tone(s, level):
            t = {k: v for k, v in s.items() if k not in ("route", "enabled", "mute", "guitar", "version")}
            if not level:
                t.pop("gain", None)
                t["gate"] = {k: v for k, v in s["gate"].items() if k != "thresh"}
            return t
        current = self.current if current is None else current
        saved = sorted((self.presets if presets is None else presets).items())
        exact, loose = tone(current, True), tone(current, False)
        return (next((n for n, s in saved if tone(s, True) == exact), None)
                or next((n for n, s in self.builtin.items() if tone(s, False) == loose), None)
                or next((n for n, s in saved if tone(s, False) == loose), None))

    def preset_status(self):
        # A tray poll used to rebuild and compare every nested tone twice.
        # Mixer edits and preset saves publish new objects. Pin both references
        # so a lock-free ping can never cache the result for a different edit.
        current, presets, gen = self.current, self.presets, self._generation
        cached = self._preset_cache
        if cached is None or cached[0] is not current or cached[1] is not presets or cached[2] != gen:
            cached = (current, presets, gen, self.active_preset(current, presets), tuple(sorted(presets)))
            self._preset_cache = cached
        return {"voicePreset": cached[3],
                "voicePresets": [{"name": n, "builtin": True} for n in self.builtin]
                + [{"name": n, "builtin": False} for n in cached[4]]}

    def publish_direct(self, reason=""):
        """Publish immutable snapshots under the settings lock. Counts describe route loss,
        not audio glitches. Deliberate stops never start or finish an outage timer.
        """
        dev = self.device()
        if self.live.active:
            status = "cable"
        elif self.detached:
            status = "detached"
        elif reason or self._service_pid == 0:
            status, reason = "recovering", reason or "Waiting for Windows Audio."
        elif not dev:
            status, reason = "disconnected", "Waiting for the selected microphone."
        elif not self.config_dir or not dev["apo"] or (self._environment and self._environment[0]):
            status, reason = "setup", "Check microphone setup in Windows."
        elif not self.mic_connected():
            status, reason = "recovering", "Reconnecting microphone effects."
        else:
            status = "healthy"
        old = self._direct
        if status == old["status"] and (not reason or reason == old["lastReason"]):
            return
        new = dict(old, status=status)
        if status in ("detached", "cable"):
            self._direct_lost_at = None
            self._service_pid, self._service_probe = None, 0
        elif status == "healthy":
            if self._direct_lost_at is not None:
                new["recoveries"] += 1
                new["lastRecoveryMs"] = max(0, round((time.monotonic() - self._direct_lost_at) * 1000))
                self._direct_lost_at = None
        else:
            new["lastReason"] = reason
            if old["status"] == "healthy":
                new["interruptions"] += 1
                self._direct_lost_at = time.monotonic()
        self._direct = new
        self._generation += 1

    def poll_devices(self, now, changed, *, resumed=False):
        """A hotplug wakes the next watchdog tick. Recheck periodically even if Windows misses one."""
        active = self.last_window is not None and now - self.last_window < 12
        direct = not self.detached and not self.live.active
        monitoring = getattr(self.monitor, "on", False)
        service_changed = False
        if direct and (resumed or now >= self._service_probe or now < self._service_probe - 5):
            pid = audio_service_pid()
            previous_pid = self._service_pid
            self._service_probe = now + (1 if pid == 0 or monitoring or self._service_pid == 0 else 5)
            if pid is not None:
                self._service_pid = pid
                service_changed = pid != previous_pid and (previous_pid is not None or pid == 0)
                if service_changed:
                    self.publish_direct("Windows Audio restarted." if pid else "Waiting for Windows Audio.")
        if direct and self._service_pid == 0:
            if monitoring:
                self.monitor.sync(None)
            self.check_voice()
            self.release_level()
            return
        waiting = ((direct and self.device_id and not self.device())
                   or (self.live.active and not self.live.worker))
        interval = 2 if waiting or monitoring else 3 if active and changed is None else 15
        if service_changed or resumed:
            changed = True
            if direct:
                # Temporary bypass must not outlive a capture or auto-level session.
                self.release_measurement(write=False)
                self.level_result = None
                self.write_mic(now=True)
                # An audio service restart and a late USB device form one outage.
                # Confirm recovery only after re-enumerating the selected endpoint.
                self.heal(publish=False)
                if monitoring and (service_changed or not self.monitor.activity()["fresh"]):
                    self.monitor.reset_direct()
        if not changed and 0 <= now - self._last_scan < interval:
            return
        previous, old_input = self.outputs, self.device()
        self.refresh_devices()
        # Even a tray-only session needs fresh mic status on unplug, replug or APO changes.
        self._environment = self.connection_state()
        self.publish_direct()
        if active or monitoring:
            # The native helper also reports the Windows default and chat roles. Check those
            # occasionally even when the list itself is stable, and immediately on replug.
            max_age = 3 if changed else 10
            self.monitor.list_outputs(max_age=0 if self.outputs != previous or service_changed or resumed else max_age)
        if direct and monitoring and old_input == self.device() and (service_changed or resumed or not self.mic_connected()):
            self.monitor.sync(self.device_id if self.mic_connected() else None)

    def _recover_input(self):
        """An old backup cannot tell us which physical mic was muted most recently."""
        if not self.config_dir:
            return
        if not self.is_hooked():
            if not self.capture_attached():
                self.detached = True  # Never reconnect an explicitly disconnected input from a stale copy.
            return
        self.detached = False  # Keep a verified connection. Unhooking it would remove software mute.
        try:
            with self.mic_file.open(encoding="utf-8-sig") as stream:
                header = [stream.readline(2048).rstrip("\r\n") for _ in range(4)]
        except (OSError, UnicodeError):
            return
        if (header[0] != "# Written by Mic Control. Changes made here by hand are overwritten."
                or header[1] != "Stage: capture" or header[3] != "Channel: all"):
            return
        matches = [d for d in self.devices if header[2] == f"Device: {device_pattern(d)}"]
        if not matches:
            return
        if len(matches) == 1:
            if self.device_id != matches[0]["id"]:
                self.device_id, self.device_info = matches[0]["id"], None
        else:
            # Keep the exact existing selector muted. Don't claim an endpoint
            # or silently switch to a twin if the other one is unplugged.
            self.device_id = None
            self.device_info = dict(id=None, name=matches[0]["name"], adapter=matches[0]["adapter"],
                                    rate=None, needsSelection=True)

    def refresh_devices(self, *, recovering=False):
        old = self.device()
        old_route = self.device_id if old else None
        devices, outputs = capture_devices(), playback_devices()
        self._last_scan = time.monotonic()
        if devices != self.devices or outputs != self.outputs:
            if outputs != self.outputs:
                self.monitor.needs_enumeration = True
                self.monitor.identify_relays(outputs)
            self.devices, self.outputs = devices, outputs
            self._generation += 1
        if recovering:
            self._recover_input()
        previous = self.device_info
        if not self.device_id and not self.device_info and self.devices:
            self.device_id = self.devices[0]["id"]  # First run: prefer an input attached to Equalizer APO.
        elif self.device_id and self.device_info and not self.device():
            # Windows gives a mic a new id when its driver is reinstalled or it moves to another USB port. The
            # saved one is gone but exactly one connected mic has its name: that is the same mic, follow it.
            same = [d for d in self.devices if (d["name"], d["adapter"]) == (self.device_info["name"], self.device_info["adapter"])]
            if len(same) > 1:
                self._other_inputs.update(d["id"] for d in same)
            if len(same) == 1 and same[0]["id"] not in self._other_inputs:
                self.device_id = same[0]["id"]
                log(f"the saved microphone has a new Windows id; following it ({same[0]['name']}, {same[0]['adapter']})")
        dev = self.device()
        if old != dev:
            # Even an unplug and replug with the same endpoint ID must
            # invalidate a held key or a pending microphone confirmation.
            self._switch_generation += 1
        if old and old["id"] != (dev or {}).get("id"):
            self.mic_watch.reset()
            self._voice = self.input_change = None
        if dev:
            # A simultaneously visible twin cannot become our microphone after
            # unplugging the selected one, even when it now has the only matching name.
            self._other_inputs.update(d["id"] for d in self.devices if d["id"] != self.device_id
                                      and (d["name"], d["adapter"]) == (dev["name"], dev["adapter"]))
        if old and dev and old["id"] == dev["id"] and (old["channels"], old["rate"]) != (dev["channels"], dev["rate"]) \
                and None not in (old["channels"], old["rate"], dev["channels"], dev["rate"]):
            show = lambda d: f"{d['channels']} channel{'' if d['channels'] == 1 else 's'}, {d['rate'] / 1000:g} kHz"
            self.input_change = {"from": show(old), "to": show(dev)}
            self.voice_history.events.append({"t": time.time(), "kind": "format", "text": f"{show(old)} to {show(dev)}", "device": dev["id"]})
            self.save_history()
            self.mic_watch.reset()  # merging two inputs into one can halve the voice: listen afresh
            log(f"Windows changed the mic format: {show(old)} -> {show(dev)}")
        self.config_device()
        if self.live.active:
            self.live.check_route(self)
        if self.voice_hold and dev != self.voice_hold.device:
            # Unplug, endpoint reassignment, APO removal or format change invalidates this take.
            self.release_voice()
        if old != dev:
            self.level_result = None
            self.release_level()
        if self.device_info != previous:
            # A first plug-in or a renamed endpoint also changes the Device: selector in mic.txt.
            # At cold start, leave the first write to adopt_existing() / startup().
            if self.last_text is not None:
                self.write_mic(now=True)
            if self.last_text is not None or previous:
                self._save_recovery()
        route = self.device_id if self.device() else None
        if old != dev and getattr(self.monitor, "on", False) and self.monitor.source == "mic":
            # Same GUID with different format or effect registration requires a fresh stream.
            self._environment = self.connection_state()
            if old_route == route and old and (old["channels"], old["rate"]) != (dev["channels"], dev["rate"]):
                self.monitor.reset_direct()
            self.monitor.sync(route if self.mic_connected() else None)

    def device(self):
        return next((d for d in self.devices if d["id"] == self.device_id), None)

    def config_device(self):
        """Device to write into mic.txt: the live one, or the last known one while it's briefly missing."""
        dev = self.device()
        if dev:
            self.device_info = {k: dev[k] for k in ("id", "name", "adapter", "rate")}
            return dev
        return self.device_info

    # ----- Equalizer APO config ------------------------------------------
    @property
    def error(self):
        # A successful mic write must not erase a failed sound-mode or config.txt write.
        return self.mic_error or self.config_error or self.sound_error

    @property
    def mic_file(self):
        return self.config_dir / MIC_SUBDIR / "mic.txt" if self.config_dir else None

    @property
    def plugin_dir(self):
        return self.config_dir / MIC_SUBDIR / "plugins" if self.config_dir else None

    @property
    def sound_file(self):
        return self.config_dir / MIC_SUBDIR / "sound.txt" if self.config_dir else None

    @property
    def sound_plugin_dir(self):
        return self.config_dir / MIC_SUBDIR / SOUND_SUBDIR if self.config_dir else None

    def sound_plugins_ok(self):
        d = self.sound_plugin_dir
        return bool(d) and all((d / dst).exists() for pid, dst in chain.SOUND_FILES.items() if chain.sound_source(self.lib, pid))

    def install_sound_plugins(self):
        """The Sound modes load their own renamed copies, so a crash report names them and never the mic's."""
        target = self.sound_plugin_dir
        if not target or not self.features["sound"]:
            return
        target.mkdir(parents=True, exist_ok=True)
        for pid, name in chain.SOUND_FILES.items():
            source = chain.sound_source(self.lib, pid)
            if not source:
                continue
            src, dst = APP_DIR / "plugins" / source, target / name
            if not src.exists():
                continue
            try:
                install_plugin(src, dst)
            except OSError as e:
                log(f"couldn't update {dst.name} yet: {e}")

    def plugins_ok(self):
        d = self.plugin_dir
        return bool(d) and all((d / f).exists() for f in self.lib.files)  # every installed plugin got copied

    def install_plugins(self):
        """Copy the bundled plugins next to mic.txt (the audio service can't read the user profile)."""
        target = self.plugin_dir
        if not target:
            return
        target.mkdir(parents=True, exist_ok=True)
        self.lib.smart_installed = False
        for src in (APP_DIR / "plugins").glob("*.dll"):
            dst = target / src.name
            try:
                install_plugin(src, dst)
                if src.name == chain.SMART_DLL:
                    self.lib.smart_installed = True
            except OSError as e:
                if src.name != chain.SMART_DLL:
                    log(f"couldn't update {dst.name} yet: {e}")
                elif compatible_smart_plugin(dst):
                    self.lib.smart_installed = True
                    log(f"keeping the compatible Smart Gate until Windows releases it: {e}")
                else:
                    log(f"Smart Gate unavailable, using the original microphone chain: {e}")

    def managed_include(self, line):
        """Recognize our two exact paths even after an editor reformats the line.

        A different folder with the same trailing name can be another user's
        filter. Never delete it just because the last path components match.
        """
        key, _, value = line.partition(":")
        if key.strip().casefold() != "include":
            return None
        value = value.strip().strip('"')
        if not value:
            return None
        target = Path(value)
        if target.is_absolute() and self.config_dir:
            try:
                target = target.relative_to(self.config_dir)
            except ValueError:
                return None
        if target == Path(MIC_SUBDIR, "mic.txt"):
            return INCLUDE_LINE
        if target == Path(MIC_SUBDIR, "sound.txt"):
            return SOUND_INCLUDE_LINE
        return None

    def capture_attached(self):
        """Even a partial Mic Control include would double-process a Rust input."""
        if not self.config_dir:
            return False
        try:
            _, cfg = self.config_text(self.config_dir / "config.txt")
        except OSError:
            return True
        selector = INCLUDE_LINE.split(":", 1)[1].strip().casefold()
        for line in cfg.splitlines():
            key, _, path = line.strip().partition(":")
            if key.strip().casefold() == "include" and path.strip().strip('"').replace("/", "\\").casefold().endswith(selector):
                return True
        return False

    def is_hooked(self):
        if not self.config_dir:
            return False
        try:
            text = (self.config_dir / "config.txt").read_text(encoding="utf-8-sig", errors="replace")
        except OSError:
            return False
        active = [(self.managed_include(line) or line.strip()).lower() for line in text.splitlines()
                  if line.strip() and not line.lstrip().startswith("#")]
        # An include in the wrong stage is a disconnected chain even though its text survived.
        for include, stage in ((INCLUDE_LINE, "capture"), (SOUND_INCLUDE_LINE, "post-mix")):
            if active.count(include.lower()) != 1:
                return False
            i = active.index(include.lower())
            if i < 2 or active[i-2:i] != ["device: all", "stage: " + stage]:
                return False
        return True

    def hook(self):
        """Insert the managed blocks into config.txt, keeping everything else the user has."""
        if not self.config_dir:
            return
        cfg = self.config_dir / "config.txt"
        bom, text = self.config_text(cfg)
        backup = self.config_dir / "config.txt.before-mic-control"
        if not backup.exists() and cfg.exists():
            shutil.copyfile(cfg, backup)
        body = self.own_lines(text)
        head = [f"{MARK_BEGIN}: keep the lines below off the mic >>>", "Stage: post-mix", f"{MARK_END} <<<"]
        tail = [f"{MARK_BEGIN}: mic chain >>>", "Device: all", "Stage: capture", INCLUDE_LINE, f"{MARK_END} <<<",
                f"{MARK_BEGIN}: sound modes for your outputs >>>", "Device: all", "Stage: post-mix", SOUND_INCLUDE_LINE,
                f"{MARK_END} <<<"]
        out = "\n".join(head) + "\n" + (body + "\n" if body else "") + "\n".join(tail) + "\n"
        if out == text:
            return  # already in place: writing it again would make Equalizer APO restart every plugin for nothing
        write_atomic(cfg, bom + out)
        log("hooked config.txt")

    @staticmethod
    def config_text(cfg):
        """Preserve the user's UTF-8 signature and any legacy single-byte text in comments or paths."""
        text = cfg.read_text(encoding="utf-8", errors="surrogateescape") if cfg.exists() else ""
        if "\0" in text:
            raise OSError("Unsupported config.txt encoding. Save it as UTF-8 before reconnecting.")
        return ("\ufeff", text[1:]) if text.startswith("\ufeff") else ("", text)

    def own_lines(self, text):
        """config.txt without Mic Control's blocks: the lines the user (or Peace) put there."""
        kept, start = [], None
        for line in text.splitlines():
            marker = line.strip()
            if marker.startswith(MARK_BEGIN + ":") and marker.endswith(">>>"):
                start = len(kept)
            elif marker == f"{MARK_END} <<<":
                # Keep user EQ even inside a damaged block. Only strip our routing lines when
                # the block is complete. An orphaned include must not survive Disconnect.
                if start is not None:
                    kept[start:] = [s for s in kept[start:] if s.strip() not in ("Device: all", "Stage: capture", "Stage: post-mix")]
                start = None
            elif not self.managed_include(marker):
                kept.append(line)
        return "\n".join(kept).strip("\n")

    def unhook(self):
        """The off-switch: take Mic Control's blocks out of config.txt, leaving the user's own lines as they are.
        Mic and outputs are then untouched in every app, until hook() puts the blocks back."""
        if not self.config_dir:
            return
        cfg = self.config_dir / "config.txt"
        bom, text = self.config_text(cfg)
        body = self.own_lines(text)
        out = body + "\n" if body else ""
        if out != text:
            write_atomic(cfg, bom + out)
            log("disconnected from Equalizer APO: config.txt no longer pulls in Mic Control")

    def monitor_route(self, source):
        """Return pinned endpoint IDs. Never fall back to raw mic, speakers or the default."""
        m = self.monitor
        expected = "cable" if self.live.active else "preview" if self.detached else "mic"
        if source != expected:
            raise ValueError("Audio route changed. Check the new monitor source and try again.")
        if source == "mic":
            if not self.mic_connected():
                raise ValueError("Connect Equalizer APO or disconnect it to preview through Rust.")
            return None
        if self.voice_hold or self.level_hold or self.bypass or self.live.checks.busy:
            raise ValueError("Finish measurements and bypass before monitoring.")
        out = next((o for o in self.outputs if "{0.0.0.00000000}." + o["id"] == m.output.lower()), None)
        if not out or not headphone_output(out):
            raise ValueError("In Settings, select your physical headphones under Monitor. Default and virtual outputs are blocked.")
        if out["rate"] != 48000 or out["channels"] not in (1, 2):
            raise ValueError("Set your headphones to 48 kHz mono or stereo in Windows.")
        if source == "cable":
            inputs = [d for d in self.devices if d["name"].lower() == "cable output"
                      and d["adapter"].lower() == "vb-audio virtual cable"]
            if len(inputs) != 1 or inputs[0]["rate"] != 48000 or inputs[0]["channels"] not in (1, 2):
                raise ValueError("Monitor needs one 48 kHz CABLE Output recording device.")
            if not self.live.worker or self.live.stop_pending or self.live.missing_since is not None or self.live.worker.done.is_set():
                raise ValueError("Wait for Rust Live to reconnect before monitoring the cable.")
            return inputs[0]["id"], out["id"], "cable"
        dev = self.device()
        if not dev or live_engine.cable(dev) or dev["rate"] != 48000:
            raise ValueError("Choose a physical 48 kHz mic for headphone preview.")
        channel = live_engine.route(self.audible())
        if channel not in ("in1", "in2", "mix") or (channel != "in1" and (dev["channels"] or 0) < 2):
            raise ValueError("Mute Guitar and choose a valid mic input for headphone preview.")
        if self.capture_attached():
            raise ValueError("Equalizer APO is still processing this mic. Reconnect it before monitoring.")
        return dev["id"], out["id"], channel

    def sync_listening(self, start=None, update=False):
        """Called under the app lock. Private listening must never become a cable broadcast."""
        m = self.monitor
        if start is None and (not m.on or m.source == "mic"):
            return
        try:
            source = start if start is not None else m.source
            pins = self.monitor_route(source)
            if source == "cable":
                info = self.live.public(self)
                if info["pulse"].get("link") in ("stale", "waiting", "starting", None) or info.get("error"):
                    raise ValueError("Wait for a fresh Rust Live signal before monitoring CABLE Output.")
            if start is None and pins != m.pinned:
                raise ValueError("Monitor devices changed. Check your headphones and restart Monitor.")
            if source == "preview":
                w = m.preview
                if w is not None:
                    failure = w.failure(time.monotonic())
                    if failure or w.status.get("rejected") == w.desired[0]:
                        raise ValueError(failure or "Preview could not load the edited effects. Check your mix.")
                if w is None or update:
                    l = self.live
                    cfg = live_engine.graph(self.audible(), self.lib, l.smart, l.adaptive, l.distance, l.focus)
                    if w is None:
                        m.preview = live_engine.Worker(*pins, cfg, self.current["mute"], listen_volume=m.volume)
                    else:
                        w.update(cfg, self.current["mute"])
                if m.preview.listen_volume != m.volume:
                    m.preview.listen_volume = m.volume
                    m.preview.wake.set()
            if start is not None:
                m.source, m.pinned, m.on = source, pins, True
                m.failures, m.retry_at, m.error, m.stopped_reason = 0, 0, None, None
        except (OSError, ValueError) as exc:
            m.shutdown(str(exc))
            if start is not None:
                raise

    def set_detached(self, detached, until_start=False):
        """A failed disconnect must not disable self-repair, or vice versa."""
        if detached:
            # A concurrent chat start must see either an attached mic or the
            # completed disconnect. Never drop APO mute under a live sender.
            with board_guard() as source:
                if source is not None and source.route_input:
                    raise ValueError("Choose Disconnect chat in Soundboard before disconnecting the microphone.")
                return self._set_detached(True, until_start)
        return self._set_detached(False, until_start)

    def _set_detached(self, detached, until_start):
        if not self.config_dir:
            raise ValueError("Equalizer APO is not installed.")
        self.release_measurement()
        if detached:
            # Stop monitoring before removing the processing that enforces mute.
            self.monitor.shutdown()
            self.unhook()
        else:
            if self.monitor.source != "mic":
                self.monitor.shutdown()
            # Have both chains ready before reconnecting the user's config to them.
            self.install_plugins()
            self.install_sound_plugins()
            self.last_text = self.last_sound_text = None
            self.adopt_existing()
            self.write_mic(now=True)
            self.write_sound()
            if self.mic_error or self.sound_error:
                raise ValueError(self.mic_error or self.sound_error)
            self.hook()
        self.config_error = None
        try:
            self.save_changes(detached=detached, reconnect_on_start=bool(detached and until_start))
        except OSError:
            if self.detached != detached:
                self.unhook() if self.detached else self.hook()
            raise

    @staticmethod
    def config_matches(path, expected):
        """Verify managed files without trusting a stale cache or loading an oversized replacement."""
        if expected is None:
            return False
        try:
            with path.open(encoding="utf-8") as stream:
                return stream.read(len(expected) + 1) == expected
        except (FileNotFoundError, UnicodeError):
            return False

    def adopt_existing(self):
        """Starting the app must not interrupt the sound. Every write makes Equalizer APO restart all plugins
        (a short gap in every app), so when the files already hold exactly what would be written now, they
        count as written."""
        try:
            if self.mic_file:
                text = chain.render(self.audible(), self.lib, device_pattern(self.config_device()), self.plugin_dir, self.bypass)
                if self.config_matches(self.mic_file, text):
                    self.last_text = text
            if self.sound_file:
                text = chain.render_sound(self.lib, "off" if self.held else self.sound, self.sound_plugin_dir)
                if self.config_matches(self.sound_file, text):
                    self.last_sound_text = text
        except Exception:  # noqa: BLE001 - then the normal write happens and reports whatever is wrong
            pass

    def audible(self):
        """Keep protected drafts out of all audio writes, including a mute or repair."""
        return self.applied if self.live.protected else self.current

    def write_mic(self, now=False):
        """Write mic.txt. Every write makes Equalizer APO restart every plugin (a tiny audible gap, and
        each restart is a chance for a plugin to misbehave inside the audio service), so identical
        writes are skipped and changes closer together than RELOAD_GAP are merged into one trailing
        write. `now` skips the wait: mutes, closing, repairs."""
        if self.monitor.source == "preview":
            self.sync_listening(update=True)
        if self.live.active:
            self.live.sync(self)
            self._live_mixer = self.mixer_switches()
            self.mic_error = None
            return
        if not self.mic_file:
            self.mic_error = "Equalizer APO is not installed."
            return
        try:
            # A burst of slider events needs one final config. Wait before
            # rendering so intermediate steps don't rebuild (or load) VST state.
            wait = self.last_write + RELOAD_GAP - time.monotonic()
            if wait > 0 and not now and self.last_text is not None and not self.mic_error:
                if not self.flush_timer:
                    self.flush_timer = threading.Timer(wait, self._flush)
                    self.flush_timer.daemon = True
                    self.flush_timer.start()
                return
            if self.flush_timer:
                self.flush_timer.cancel()
                self.flush_timer = None
            text = chain.render(self.audible(), self.lib, device_pattern(self.config_device()), self.plugin_dir, self.bypass)
            while self.lib.failures:
                log("plugin state failed, using its defaults: " + self.lib.failures.pop())
            if text == self.last_text and self.config_matches(self.mic_file, text):
                self._live_mixer = self.mixer_switches()
                self.mic_error = None
                return
            self.mic_file.parent.mkdir(parents=True, exist_ok=True)
            write_atomic(self.mic_file, text)
            self.last_text, self.last_write = text, time.monotonic()
            self._live_mixer = self.mixer_switches()
            self.mic_error = None
        except Exception as e:  # noqa: BLE001 - surface any failure in the app instead of dying
            self.mic_error = f"Couldn't write the mic config: {e}"
            log(self.mic_error + "\n" + traceback.format_exc())

    def write_sound(self):
        """Write sound.txt for the current Sound mode (identical writes skipped: each one reloads every plugin)."""
        if not self.sound_file:
            return
        try:
            text = chain.render_sound(self.lib, "off" if self.held else self.sound, self.sound_plugin_dir)
            while self.lib.failures:
                log("plugin state failed, using its defaults: " + self.lib.failures.pop())
            if text == self.last_sound_text and self.config_matches(self.sound_file, text):
                self.sound_error = None
                return
            wait = self.last_write + RELOAD_GAP - time.monotonic()
            if wait > 0:
                time.sleep(wait)  # rare (a mode click), so simply keep reloads apart
            self.sound_file.parent.mkdir(parents=True, exist_ok=True)
            write_atomic(self.sound_file, text)
            self.last_sound_text, self.last_write = text, time.monotonic()
            self.sound_error = None
        except Exception as e:  # noqa: BLE001 - surface any failure in the app instead of dying
            self.sound_error = f"Couldn't write the sound mode: {e}"
            log(self.sound_error + "\n" + traceback.format_exc())

    @property
    def held(self):
        return bool(self.player_holds)

    def hold_sound(self, on, session="legacy"):
        """While the player plays, the live sound mode pauses: the player's versions are already processed."""
        if not isinstance(session, str) or not 1 <= len(session) <= 100:
            raise ValueError("Invalid player session.")
        was_held = self.held
        if on:
            self.player_holds[session] = time.monotonic() + PLAYER_HOLD
        else:
            self.player_holds.pop(session, None)
        if was_held != self.held or self.sound_error:
            self.write_sound()
            if self.sound_error:
                if on:
                    self.player_holds.pop(session, None)
                raise ValueError(self.sound_error)

    def release_level(self, *, write=True):
        """Restore processing before a new action can take ownership of the mic."""
        hold, self.level_hold = self.level_hold, None
        if hold is None:
            return False
        self.bypass = hold.previous
        if write:
            self.write_mic(now=True)
        return True

    def release_measurement(self, *, write=True):
        # The two temporary owners are mutually exclusive.
        return self.release_voice(write=write) or self.release_level(write=write)

    @staticmethod
    def level_token(body):
        if "levelToken" not in body:
            return None  # compatibility with the original single-window client
        token = body["levelToken"]
        if not isinstance(token, str) or not re.fullmatch(r"[A-Za-z0-9_-]{24,96}", token):
            raise ValueError("Invalid Auto level session. Start a new measurement.")
        return token

    def begin_level(self, body):
        token = self.level_token(body)
        self.check_hold()
        if self.voice_hold:
            raise ValueError("Finish the Voice Lab recording before starting Auto level.")
        if self.level_hold:
            raise ValueError("Auto level is already measuring. Finish or close that measurement first.")
        if token is not None:
            if token in self.level_tokens:
                raise ValueError("This Auto level measurement has ended. Start a new one.")
            self.refresh_devices()
            self._environment = self.connection_state()
            if body.get("deviceId") != self.device_id or not self.mic_connected():
                raise ValueError("The selected microphone changed or disconnected. Check your input.")
            if self.current["mute"] or (self.current["route"] == "guitar" and not self.current["guitar"]["mute"]):
                raise ValueError("Unmute the microphone and mute the guitar before measuring.")
            if self.monitor.on or self.monitor.activity()["running"]:
                raise ValueError("Turn off monitoring before measuring.")
            self.level_tokens.append(token)
        self.level_result = None
        self.level_hold = LevelLease(time.monotonic() + LEVEL_HOLD, self.bypass, token,
                                     copy.deepcopy(self.device()), copy.deepcopy(self.current))
        self.bypass = True
        self.write_mic(now=True)
        if self.mic_error or self.config_error:
            error = self.mic_error or self.config_error
            self.release_level()
            raise ValueError(error)
        return self.snapshot()

    def end_level(self, body):
        token = self.level_token(body)
        hold = self.level_hold
        if not hold or hold.token != token:
            if token and token not in self.level_tokens:
                self.level_tokens.append(token)
            return dict(self.snapshot(), levelRestored=False)
        try:
            if token is not None:
                self.refresh_devices()
                self._environment = self.connection_state()
            valid = (self.level_hold is hold and time.monotonic() < hold.expires and self.bypass
                     and self.current == hold.settings and self.device() == hold.device
                     and (token is None or self.mic_connected()))
        finally:
            # A failed device check, unplug or timeout must not strand bypass.
            self.release_level()
        if self.mic_error or self.config_error:
            raise ValueError(self.mic_error or self.config_error)
        if valid and token is not None:
            self.level_result = hold._replace(expires=time.monotonic() + 600)
        return dict(self.snapshot(), levelRestored=valid)

    def validate_level(self, body):
        token = self.level_token(body)
        if self.level_hold or self.voice_hold:
            raise ValueError("Finish the active measurement first.")
        if token is not None:
            finished = self.level_result
            if not finished or token != finished.token or time.monotonic() >= finished.expires:
                raise ValueError("This Auto level result expired or was replaced. Measure again.")
            self.refresh_devices()
            self._environment = self.connection_state()
            if (self.level_result is not finished or body.get("deviceId") != self.device_id
                    or finished.device != self.device() or finished.settings != self.current or not self.mic_connected()):
                raise ValueError("The microphone or mix changed. Measure again for this input.")
        elif "deviceId" in body and body["deviceId"] != self.device_id:
            raise ValueError("The selected microphone changed. Check your input.")

    def release_voice(self, *, write=True):
        """Give up this temporary bypass before another action takes ownership of the mic.
        A mixer action can combine the restore with its own immediate write, especially for mute."""
        hold, self.voice_hold = self.voice_hold, None
        if hold is None:
            return False
        if self.bypass and self.level_hold is None:
            self.bypass = hold.previous
            if write:
                self.write_mic(now=True)
        return True

    def check_voice(self):
        hold = self.voice_hold
        if hold and (time.monotonic() >= hold.expires or not self.bypass or self.level_hold is not None
                     or not self.mic_connected() or self.device() != hold.device or self.current["route"] != hold.route
                     or self.current["mute"] or self.monitor.on
                     or (hold.route == "guitar" and not self.current["guitar"]["mute"])):
            self.release_voice()

    def begin_voice(self, body):
        duration, requested = body.get("duration"), body.get("deviceId")
        if type(duration) not in (int, float) or not VOICE_MIN_SECONDS <= duration <= VOICE_MAX_SECONDS:
            raise ValueError("Choose a recording length between 0.4 and 22 seconds.")
        if not isinstance(requested, str) or not requested or requested != self.device_id:
            raise ValueError("The selected microphone changed. Check your input and try again.")
        self.check_hold()
        if self.voice_hold:
            raise ValueError("Voice Lab is already recording in another window.")
        if self.level_hold:
            raise ValueError("Finish Auto level before recording a voice sample.")
        if self.quit_requested or self.restart_requested:
            raise ValueError("Mic Control is closing. Reopen it before recording.")
        self.refresh_devices()
        self._environment = self.connection_state()
        if self.device_id != requested or not self.mic_connected():
            raise ValueError("Connect the selected microphone to Equalizer APO before recording.")
        if self.current["mute"]:
            raise ValueError("Unmute the microphone before recording.")
        if self.monitor.on or self.monitor.activity()["running"]:
            raise ValueError("Turn off live monitoring before recording.")
        if self.current["route"] == "guitar" and not self.current["guitar"]["mute"]:
            raise ValueError("Mute the guitar or turn it off before recording.")
        previous, token = self.bypass, secrets.token_urlsafe(24)
        self.bypass = True
        self.write_mic(now=True)
        if self.mic_error:
            self.bypass = previous
            raise ValueError(self.mic_error)
        self.voice_hold = VoiceLease(token, time.monotonic() + VOICE_HOLD, previous,
                                     dict(self.device()), self.current["route"])
        return {"token": token, "previousBypass": previous}

    def end_voice(self, body):
        token, hold = body.get("token"), self.voice_hold
        restored = False
        if hold and isinstance(token, str) and token.isascii() and secrets.compare_digest(token, hold.token):
            # Do not certify a take recorded across an unplug or a damaged config. Always release
            # this lease, even when Windows cannot enumerate the device at the end of the take.
            try:
                self.refresh_devices()
                self._environment = self.connection_state()
                self.check_voice()
            finally:
                restored = self.release_voice() and not self.mic_error
        rate = (self.device() or {}).get("rate") or 48000
        return {"restored": restored, "bypass": self.bypass,
                "latency": 0 if self.bypass else chain.chain_latency_ms(self.audible(), self.lib, rate),
                "guitarLatency": 0 if self.bypass else chain.guitar_latency_ms(self.audible(), self.lib, rate)}

    def check_hold(self):
        now = time.monotonic()
        self.check_voice()
        if self.held:
            self.player_holds = {k: t for k, t in self.player_holds.items() if t > now}
            if not self.held:
                self.write_sound()
        if self.level_hold and now >= self.level_hold.expires:
            self.release_level()
        if self.level_result and now >= self.level_result.expires:
            self.level_result = None

    def change_feature(self, body):
        with ExitStack() as guards:
            # A status poll or initial device load can still be finishing when
            # the switch is clicked. Allow it to finish outside the mixer lock.
            reserved = (guards.enter_context(board_guard(timeout=1))
                        if body.get("feature") == "soundboard" else None)
            with self.lock:
                if self.retiring or self.quit_requested:
                    raise ValueError("Mic Control is closing. Try again after it starts.")
                stop = None
                if body.get("feature") == "soundboard" and body.get("on") != self.features["soundboard"]:
                    instance = reserved if reserved is board else guards.enter_context(board_guard())
                    if instance is not None and body.get("on") is False:
                        if instance.record_id:
                            raise ValueError("Save or discard the Soundboard recording before switching it off.")
                        stop = instance
                self.set_feature(body)
            # A slow helper exit must never hold up the mute shortcut. Keep the
            # board lock until its handles are closed, including against re-enable.
            if stop is not None:
                stop.close()
            with self.lock:
                return self.snapshot()

    def set_feature(self, body):
        key, on = body.get("feature"), body.get("on")
        if (set(body) != {"feature", "on"} or not isinstance(key, str)
                or key not in self.features or type(on) is not bool):
            raise ValueError("Choose Soundboard or Sound modes and set it on or off.")
        if self.features[key] == on:
            return
        updated = {**self.features, key: on}
        if key == "soundboard":
            if on and not (APP_DIR / "soundboard/bin/MicSoundboard.exe").is_file():
                raise ValueError("Soundboard helper missing. Extract the full ZIP and rerun setup.bat.")
            self.save_changes(features=updated)
            return
        if not on and self.held:
            raise ValueError("Stop playback in the Sound Modes Player before turning Sound modes off.")
        if not on and (player_loading.locked() or (players is not None and players.busy())):
            raise ValueError("Finish or cancel the current Player import before turning Sound modes off.")
        previous = self.features
        self.features = updated
        try:
            if on:
                self.install_sound_plugins()
                self.save()
            else:
                self.set_sound("off")  # persist both changes only after the live output is off
        except (OSError, ValueError):
            self.features = previous
            raise

    def set_sound(self, mode, *, crash=False):
        mode = chain.sound_mode(mode)
        previous = self.sound
        self.sound = mode
        self.write_sound()
        if self.sound_error and not crash:
            self.sound = previous
            raise ValueError(self.sound_error)
        try:
            self.save()
        except OSError:
            if not crash:  # never re-enable a plugin that crashed the audio service
                self.sound = previous
                self.write_sound()
            raise
        if mode != previous:
            log(f"sound mode {previous} -> {mode}")

    def find_crashes(self):
        """New crashes of the Windows audio service. Reading the Windows log can take a moment, so this runs
        without the settings lock; the log is read with a few seconds of overlap and repeats are dropped."""
        now = time.time()
        since = max(self.crash_checked, now - 300)
        crashes = audio_crashes(since - 5)
        if crashes is None:
            return []  # keep the watermark so the next poll retries this interval
        self.crash_checked = now
        fresh = []
        for crash in crashes:
            module = crash[1].lower()
            # the same crash read again, or the same module again within two minutes (a crash loop, or an event
            # whose time couldn't be read): acting once is enough
            if crash in self.crashes_seen or time.monotonic() - self.crash_cooldown.get(module, -1e9) < 120:
                continue
            self.crash_cooldown[module] = time.monotonic()
            fresh.append(crash)
        self.crashes_seen = {c for c in self.crashes_seen if c[0] > since - 60} | set(fresh)
        return fresh

    def check_crashes(self, crashes=None):
        """Crash guard: if a bundled plugin crashed the Windows audio service, switch it off so the sound
        can't keep breaking; the rest of the chain keeps working. Called every CRASH_CHECK_EVERY seconds."""
        mic_changed = sound_changed = False
        for when, module in self.find_crashes() if crashes is None else crashes:
            if module.lower() in {f.lower() for f in chain.SOUND_FILES.values()}:
                log(f"Windows audio crashed in {module} (Sound modes); switching the sound mode off")
                self.sound_crash = time.strftime("%Y-%m-%d %H:%M", time.localtime(when))
                self.sound = "off"
                sound_changed = True
                continue
            pid = self.lib.pid_for_file(module)
            log(f"Windows audio crashed in {module} at {time.strftime('%H:%M:%S', time.localtime(when))}"
                + (f"; switching {pid} off" if pid and pid not in self.crashed else ""))
            if pid and pid not in self.crashed:
                self.crashed[pid] = time.strftime("%Y-%m-%d %H:%M", time.localtime(when))
                mic_changed = True
        # Act on the complete batch before persisting it. A locked settings file must
        # never leave the next faulting plugin active or cause repeated APO reloads.
        if mic_changed:
            self.lib.disabled = set(self.crashed)
            self.release_measurement(write=False)
            self.write_mic(now=True)
        if sound_changed:
            self.write_sound()
        if mic_changed or sound_changed:
            self._generation += 1
            self._save_recovery()

    def _save_recovery(self):
        try:
            self.save()
        except OSError as e:
            if not self._pending_recovery_save:
                log(f"Couldn't save recovered audio settings yet, retrying: {e}")
            self._pending_recovery_save = True

    def _flush(self):
        with self.lock:
            # A cancelled callback may already have been waiting on the lock.
            # It must not clear a newer timer or force another premature reload.
            thread = threading.current_thread()
            if isinstance(thread, threading.Timer) and thread is not self.flush_timer:
                return
            self.flush_timer = None
            self.write_mic(now=True)  # renders whatever is current by now: the latest change wins

    def heal(self, *, publish=True):
        """Fix what other programs break: Peace or the Equalizer APO editor rewriting config.txt,
        a plugin file deleted, mic.txt removed. Runs every few seconds; cheap when all is fine."""
        if self._pending_recovery_save:
            self._save_recovery()
        elif self._pending_backup is not None and keep_backup(self._pending_backup, self._preserve_settings):
            self._pending_backup = None
        if not self.config_dir or self.detached:  # disconnected on purpose: nothing to keep in place
            return
        try:
            needs_hook = not self.is_hooked()
            if needs_hook or not self.config_matches(self.mic_file, self.last_text):
                if self._direct["status"] == "healthy":
                    self.publish_direct("Restoring microphone configuration.")
                self.release_measurement()
            if not self.plugins_ok():
                log("plugins missing, reinstalling")
                self.install_plugins()
                # Restart the inserts once a missing file is actually back. While
                # a driver still holds it, only write if the fallback mix changed.
                if self.plugins_ok():
                    self.last_text = None
                else:
                    self.write_mic(now=True)
            if self.features["sound"] and not self.sound_plugins_ok():
                log("sound mode plugins missing, reinstalling")
                self.install_sound_plugins()
                if self.sound_plugins_ok():
                    self.last_sound_text = None
            if not self.config_matches(self.sound_file, self.last_sound_text):
                self.last_sound_text = None
            if self.last_sound_text is None or self.sound_error:
                self.write_sound()
            if not self.config_matches(self.mic_file, self.last_text):
                self.last_text = None
            if self.last_text is None or self.mic_error or self._live_mixer is None:
                self.write_mic(now=True)
            if needs_hook and not (self.mic_error or self.sound_error):
                log("config.txt lost the mic chain (another program rewrote it), reconnecting")
                self.hook()
                self._environment = self.connection_state()
            self.config_error = None
        except OSError as e:
            self.config_error = f"Couldn't repair Equalizer APO's config: {e}"
            log(self.config_error)
        if publish:
            self.publish_direct()

    def save(self):
        data = {"applied": self.applied, "presets": self.presets, "guitarPresets": self.guitar_presets,
                "device": self.device_id, "deviceInfo": self.device_info, "monitor": self.monitor.settings(),
                "crashGuard": self.crashed, "soundMode": self.sound, "soundCrash": self.sound_crash,
                "muteHotkey": self.mute_hotkey, "level": self.level, "detached": self.detached,
                "reconnectOnStart": self.reconnect_on_start, "quietOk": self.quiet_ok,
                "directSmartGate": self.lib.direct_smart, "features": self.features}
        if self.live.protected or self.live.smart or self.live.adaptive or self.live.distance or self.live.focus:
            data["live"] = self.live.settings()
        text = json.dumps(data, indent=1)
        if not self.config_matches(STATE_FILE, text):
            # A valid, newer primary may become readable after startup. Keep
            # an exact copy before saving the fallback or any subsequent edits.
            if STATE_FILE in self._preserve_settings:
                preserve_pending(STATE_FILE, self._preserve_settings)
                self.notice = "The original settings are in Daily copies. Review the mix before unmuting."
            keep_history()
            write_atomic(STATE_FILE, text, durable=True)
        self._preserve_settings.discard(STATE_FILE)
        self._pending_recovery_save = False
        self._generation += 1
        self._pending_backup = None if keep_backup(text, self._preserve_settings) else text

    def save_changes(self, **changes):
        """Commit settings together. A refused change must not sneak into a later unrelated save."""
        previous = {name: getattr(self, name) for name in changes}
        for name, value in changes.items():
            setattr(self, name, value)
        try:
            self.save()
        except OSError:
            for name, value in previous.items():
                setattr(self, name, value)
            raise

    def export(self):
        """Everything worth keeping, as one file the user can save and restore (also on another PC)."""
        return {"app": "Mic Control", "format": 1, "saved": time.strftime("%Y-%m-%d %H:%M"),
                "applied": self.applied, "presets": self.presets, "guitarPresets": self.guitar_presets}

    def prepare_restore(self, data):
        """Inspect one backup without changing the current mix, presets or audio."""
        if not isinstance(data, dict) or not (data.get("app") == "Mic Control" or isinstance(data.get("applied"), dict)):
            raise ValueError("That isn't a Mic Control backup file.")
        additions, replacements = [], []
        skipped = identical = 0
        incoming = {"presets": {}, "guitarPresets": {}}
        capacity = True
        for key, saved, builtin in (("presets", self.presets, self.builtin),
                                    ("guitarPresets", self.guitar_presets, self.builtin_guitar)):
            source = data.get(key) if isinstance(data.get(key), dict) else {}
            seen = set()
            for name, settings in source.items():
                name = str(name).strip()[:40]
                if not name or name in builtin or not isinstance(settings, dict):
                    skipped += 1
                    continue
                if name in seen:
                    raise ValueError("Two presets in this backup would have the same name. Rename one before importing.")
                seen.add(name)
                if len(seen) > MAX_PRESETS:
                    raise ValueError("This file contains too many presets.")
                sound = (chain.sanitize({"route": "guitar", "guitar": settings}, self.lib)["guitar"]
                         if key == "guitarPresets" else chain.sanitize(settings, self.lib))
                if saved.get(name) == sound:
                    identical += 1
                    continue
                incoming[key][name] = sound
                label = ("Guitar" if key == "guitarPresets" else "Mic") + " · " + name
                (replacements if name in saved else additions).append(label)
            capacity &= len(saved.keys() | seen) <= MAX_PRESETS
        new = None
        if isinstance(data.get("applied"), dict) and data["applied"]:
            new = chain.sanitize(data["applied"], self.lib)
            # The backup must never unmute a channel or enable Guitar input.
            new["mute"], new["route"] = self.current["mute"], self.current["route"]
            new["guitar"]["mute"], new["guitar"]["on"] = self.current["guitar"]["mute"], self.current["route"] == "guitar"
            if new["route"] != "guitar" and data["applied"].get("route") in ("in1", "in2", "mix", "stereo"):
                new["route"] = data["applied"]["route"]
        if new is None and not (additions or replacements or identical):
            raise ValueError("No usable sound or presets were found in that backup.")
        info = {"additions": additions, "replacements": replacements, "identical": identical,
                "skipped": skipped, "capacity": capacity, "mix": None if new is None else {
                    "gain": new["gain"], "route": new["route"], "enabled": new["enabled"],
                    "changed": new != self.current}}
        return info, incoming, new

    def restore(self, data, *, preview=True, add=True, replace=False):
        """Import only the selected presets. The chosen sound remains an unapplied preview."""
        if any(type(flag) is not bool for flag in (preview, add, replace)):
            raise ValueError("Select which parts of the backup to restore.")
        info, incoming, new = self.prepare_restore(data)
        if add and not info["capacity"]:
            raise ValueError("There isn't room for all new presets. Deselect them or delete a few first.")
        stores = {"presets": dict(self.presets), "guitarPresets": dict(self.guitar_presets)}
        count = 0
        for key, presets in incoming.items():
            for name, settings in presets.items():
                existing = name in stores[key]
                if (existing and replace) or (not existing and add):
                    stores[key][name] = settings
                    count += 1
        if not preview or new == self.current:
            new = None
        if new is None and not count:
            return 0
        if new is not None:
            self.release_measurement()
        previous = self.current, self.bypass, self.level_hold
        if new is not None:
            self.current, self.bypass, self.level_hold = new, False, None
            self.write_mic(now=True)
            if self.config_dir and self.mic_error:  # restoring saved presets also works before APO is installed
                self.current, self.bypass, self.level_hold = previous
                raise ValueError(self.mic_error)
        try:
            self.save_changes(presets=stores["presets"], guitar_presets=stores["guitarPresets"])
        except OSError:
            if self.current is not previous[0]:
                self.current, self.bypass, self.level_hold = previous
                self.write_mic(now=True)
            raise
        return count

    def sweep_temp_files(self):
        """Half-written files an engine left behind when it was killed mid-write (power cut, hard kill)."""
        folders = [STATE_FILE.parent] + ([self.config_dir, self.config_dir / MIC_SUBDIR] if self.config_dir else [])
        for folder in folders:
            try:
                for f in folder.glob("*.tmp"):
                    if re.fullmatch(r"(settings(?:\.backup)?\.json|mic\.txt|sound\.txt|config\.txt)(\.\d+)?\.tmp", f.name) \
                            and time.time() - f.stat().st_mtime > 60:
                        f.unlink()
            except OSError:
                pass

    def startup(self):
        with self.lock:
            self.sweep_temp_files()
            if self.lib.load_error:
                log(f"the plugin catalog (plugins\\catalog.json) can't be read, so no plugin effects are available: {self.lib.load_error}")
            if self.config_dir:
                try:
                    self.install_plugins()
                    self.install_sound_plugins()
                    if self.detached:
                        self.unhook()
                except OSError as e:
                    self.config_error = f"Couldn't update Equalizer APO's config folder: {e}"
                    log(self.config_error)
            self.adopt_existing()
            self.write_mic(now=True)
            self.write_sound()
            # During a reconnect the old files might still contain an unmuted
            # chain. Only make them audible once both replacements are ready.
            if self.config_dir and not (self.detached or self.config_error or self.mic_error or self.sound_error):
                try:
                    self.hook()
                except OSError as e:
                    self.config_error = f"Couldn't reconnect Equalizer APO: {e}"
                    log(self.config_error)
            self.recover_history()  # before save(): that may rotate the oldest daily copy away
            # A temporary sharing violation or a full disk shouldn't take the
            # controls offline. Retry migrated settings with the watchdog.
            self._save_recovery()
            self._environment = self.connection_state()
            self.publish_direct()

    def finalize(self):
        """Drop any preview that was never applied."""
        with self.lock:
            self.monitor.shutdown()
            self.live.stop()
            # The last slider move may return exactly to the applied value while the previous
            # preview is still on disk. Cancelling its trailing write must not strand that sound.
            self.voice_hold = None
            pending = self.flush_timer is not None
            if pending:
                self.flush_timer.cancel()
                self.flush_timer = None
            if pending or self.current != self.applied or self.bypass or self.mic_error:
                self.current = copy.deepcopy(self.applied)
                self.bypass, self.level_hold = False, None
                self.write_mic(now=True)
                log("reverted unapplied preview on exit")
            if self.held or self.sound_error:
                self.player_holds.clear()
                self.write_sound()
            if self._pending_recovery_save:
                self._save_recovery()

    # ----- API -------------------------------------------------------------
    def connection_state(self):
        """Occasional external checks, never run by a ping."""
        def restart_needed(device):
            changed = key_mtime(device["apoKey"]) if device and device["apo"] else None
            return changed is not None and changed > boot_time()

        # A deleted/truncated mic.txt cannot implement a mute, even with both includes intact.
        if self.mic_file and self.last_text:
            try:
                if not self.config_matches(self.mic_file, self.last_text):
                    self._live_mixer = None
            except OSError:
                self._live_mixer = None
        return (restart_needed(self.device()), tuple(map(restart_needed, self.outputs)),
                autostart_enabled(), self.is_hooked(), self.plugins_ok(), self.sound_plugins_ok(),
                tray.problem() if use_tray else None)

    def mic_connected(self):
        """Cached prerequisites for a live mute. Bypass and missing effects do not disable routing."""
        dev = self.device()
        if self.detached or self._service_pid == 0 or not dev or not dev["apo"] or not self._environment:
            return False
        restart, _, _, hooked, *_ = self._environment
        return bool(hooked and not restart and self.last_text and self._live_mixer is not None
                    and not (self.mic_error or self.config_error))

    def mixer_switches(self):
        return self.current["mute"], self.current["route"] == "guitar", self.current["guitar"]["mute"]

    def mixer_status(self):
        # Pings are deliberately lock-free. Never report a pending mute before the file was replaced.
        muted, guitar_on, guitar_mute = self.mixer_switches() if self.live.active else (self._live_mixer or self.mixer_switches())
        return {"micConnected": self.mic_connected(), "muted": muted, "guitarOn": guitar_on, "guitarMute": guitar_mute}

    def smart_active(self):
        dev = self.device()
        return bool(self.mic_connected() and not self.live.active and dev and dev.get("rate") == 48000
                    and chain.SMART_DLL in (self.last_text or ""))

    def processing_delay(self):
        """Read the current mix without a scan, live DLL probing or any audio I/O."""
        with self.lock:
            if self.live.active:
                return {"mode": "cable"}
            dev = self.device()
            if not dev or not self.mic_connected():
                return {"mode": "offline"}
            s = self.audible()
            if self.bypass or not s["enabled"]:
                return {"mode": "bypass"}
            rate = dev.get("rate")
            if not rate:
                return {"mode": "unknown"}
            result = dict(mode="direct", rate=rate, preview=s != self.applied,
                          smart=self.smart_active(), voice=chain.delay_breakdown(s, self.lib, rate))
            if s["route"] == "guitar" and not s["guitar"]["mute"] and (dev.get("channels") or 0) >= 2:
                result["guitar"] = chain.delay_breakdown(s, self.lib, rate, guitar=True)
            return result

    def revision(self):
        # Saves, previews and device changes advance the generation. The remaining independent
        # switches can change without saving. Live monitor counters travel in each ping instead.
        return format(hash((self._generation, self._environment, self.notice, self.update_problem,
                            self.error, self.mic_connected(), self.smart_active(), self.lib.smart_installed, self.bypass, bool(self.voice_hold), bool(self.level_hold), self.held, self.sound, self.sound_crash,
                            self.hotkey_ok, self.mute_hotkey, self.detached, self.device_id,
                            self.live.active, self.live.protected, self.live.smart, self.live.adaptive, self.live.distance, self.live.focus,
                            self.current["mute"], self.current["guitar"]["mute"], self.current["route"],
                            tray.alive(), tray.gave_up, self.monitor.on, self.monitor.source, self.monitor.stopped_reason, self.monitor.output_generation)), "x")

    def page_version(self):
        watch = self.code_watch
        return (watch and watch.page) or page_version()

    def ping(self, window=False, player=False, *, client=None):
        self.last_ping = time.monotonic()
        if window:
            self.last_window = self.last_ping
        if player:
            self.last_player = self.last_ping
        # Native clients don't reload web assets. Studio and Overview get the full
        # preset list with their state snapshot. Keep unqualified pings compatible.
        tray_client = client == "tray"
        monitor = self.monitor.activity()
        if tray_client:
            # Meter samples and a continuously changing sample age must not
            # invalidate the tray's byte-comparison fast path every two seconds.
            monitor = {"on": monitor["on"], "running": monitor["running"],
                       "status": {"latencyMs": monitor["status"].get("latencyMs")}}
            preview = self.current != self.applied
            audible = self.audible()
            files = self.code_watch
            mini = files.desktop_ready if files is not None else desktop_available()
        return {"ok": True, "quitting": self.quit_requested, "engine": self.engine_version, "revision": self.revision(),
                **({} if client in ("tray", "desktop") else {"page": self.page_version()}),
                **({"switchId": str(self._switch_generation)} if client == "studio" else {}),
                **self.mixer_status(), "live": self.live.public(self, tray=tray_client), "detached": self.detached, "tray": tray.alive(),
                "directHealth": self._direct.copy(), "voice": self.voice_advice(), "inputChange": self.input_change,
                **({} if client in ("studio", "desktop") else self.preset_status()),
                "voiceMeasuring": bool(self.voice_hold), "levelMeasuring": bool(self.level_hold),
                **({"inputGain": audible["gain"], "preview": preview,
                    "protectedDraft": bool(preview and self.live.protected), "effectsOff": not audible["enabled"],
                    "presetReady": not self.live.protected and not preview,
                    "miniAvailable": mini} if tray_client else {}),
                "soundLatency": chain.sound_latency_ms(self.lib, self.sound),
                "soundMode": self.sound, "soundEnabled": self.features["sound"],
                "soundHeld": self.held, "apoError": self.error, "bypass": self.bypass,
                "muteHotkey": self.mute_hotkey, "hotkeyOk": self.hotkey_ok, "monitor": monitor}

    def optional_busy(self, *, retire=False):
        """Called with the mixer lock. Close admission atomically with the final check."""
        if player_loading.locked() or board_loading.locked() or (players is not None and players.busy()):
            return True
        try:
            with board_guard() as source:
                if source is not None and (source.record_id or source.route_input or source.chat_active):
                    return True
                if retire:
                    self.retiring = True
                return False
        except ValueError:  # A command is in progress. The next tick will retry.
            return True

    def ready_to_restart(self, candidate, *, retire=False):
        if self.quit_requested or self.retiring or self.live.active or self.live.checks.busy:
            return False
        if not self.restart_requested and (not candidate or self.live.protected or self.current != self.applied
                or self.bypass or self.held or self.level_hold or self.voice_hold
                or getattr(self.monitor, "source", "mic") == "preview"):
            return False
        return not self.optional_busy(retire=retire)

    def window_closed(self, now):
        # A hidden player checks in every 45 seconds. Closing the mixer must not shut it down
        # before the next heartbeat, even without a tray icon or active playback.
        player_active = self.last_player is not None and now - self.last_player < 90
        return (self.closing_at is not None and now - self.closing_at > 4
                and (self.last_ping or 0) < self.closing_at and not player_active)

    def snapshot(self, refresh=False):
        if refresh:
            self.refresh_devices()
            self.monitor.list_outputs()
        dev = self.device()
        self._environment = self.connection_state()
        self.publish_direct()
        restart_needed, output_restarts, autostart, hooked, plugins, sound_plugins, tray_problem = self._environment
        presets = [{"name": n, "builtin": True, "settings": s} for n, s in self.builtin.items()]
        presets += [{"name": n, "builtin": False, "settings": s} for n, s in sorted(self.presets.items())]
        gpresets = [{"name": n, "builtin": True, "settings": g} for n, g in self.builtin_guitar.items()]
        gpresets += [{"name": n, "builtin": False, "settings": g} for n, g in sorted(self.guitar_presets.items())]
        outputs = []
        for o, restart in zip(self.outputs, output_restarts):
            outputs.append({"id": o["id"], "name": o["name"], "adapter": o["adapter"], "apo": o["apo"],
                            "channels": o["channels"], "restartNeeded": restart})
        return {
            "revision": self.revision(),
            "switchId": str(self._switch_generation),
            "checkedApply": True,
            "features": self.features.copy(),
            "directHealth": self._direct.copy(),
            "live": self.live.public(self),
            "engine": self.engine_version,
            "notice": self.notice,
            "hotkeys": {"mute": self.mute_hotkey, "ok": self.hotkey_ok, "tray": tray.alive()},
            "trayProblem": tray_problem,
            "updateProblem": self.update_problem,
            "level": self.level,
            "voice": self.voice_advice(),
            "inputChange": self.input_change,
            **self.preset_status(),
            "levelTarget": chain.LEVEL_TARGET,
            "voiceReference": bool(voice_reference_size()),
            "sound": {"mode": self.sound, "held": self.held, "modes": chain.sound_public(), "outputs": outputs,
                      "crash": self.sound_crash if self.features["sound"] else None,
                      "latency": chain.sound_latency_ms(self.lib, self.sound), "plugins": sound_plugins},
            "page": self.page_version(),
            "current": self.current,
            "applied": self.applied,
            "dirty": self.current != self.applied,
            "bypass": self.bypass,
            "voiceMeasuring": bool(self.voice_hold), "levelMeasuring": bool(self.level_hold),
            "latency": 0 if self.bypass else chain.chain_latency_ms(self.audible(), self.lib, (dev or {}).get("rate") or 48000),
            "guitarLatency": 0 if self.bypass else chain.guitar_latency_ms(self.audible(), self.lib, (dev or {}).get("rate") or 48000),
            "monitor": self.monitor.public(),
            "autostart": autostart,
            "crashGuard": [{"id": pid, "name": self.lib.effect_name(pid), "when": when} for pid, when in self.crashed.items()],
            "tray": tray.alive(),
            "presets": presets,
            "guitarPresets": gpresets,
            "devices": [{k: d[k] for k in ("id", "name", "adapter", "apo", "channels", "rate")} for d in self.devices],
            "deviceId": self.device_id,
            "inputNeedsSelection": bool(self.device_id is None and self.device_info),
            "apo": {
                "installed": self.config_dir is not None,
                "onDevice": bool(dev and dev["apo"]),
                "micConnected": self.mic_connected(),
                "smartGate": self.lib.direct_smart,
                "smartAvailable": self.lib.smart_ready(),
                "smartActive": self.smart_active(),
                "restartNeeded": restart_needed,
                "hooked": hooked,
                "detached": self.detached,
                "plugins": plugins,
                "missingPlugins": sorted(({p["file"] for p in self.lib.plugins.values()} | {chain.GATE_DLL, chain.COMP_DLL}) - self.lib.files),
                "error": self.error,
            },
        }

    def preview_settings(self, raw):
        """Normalize a Studio mix while preserving the independent hardware switches."""
        if not isinstance(raw, dict):
            raise ValueError("Settings must be an object.")
        new = chain.sanitize(raw, self.lib)
        new["mute"] = self.current["mute"]
        new["guitar"]["mute"] = self.current["guitar"]["mute"]
        if "guitar" in (new["route"], self.current["route"]):
            new["route"] = self.current["route"]
        new["guitar"]["on"] = new["route"] == "guitar"
        return new

    def handle(self, path, body):
        if path == '/api/open-window':
            # Window messaging can hang inside another app. Never hold the audio/settings lock.
            page = body.get("page", "")
            if page not in ("", "voice-check", "mini"):
                raise ValueError("Choose a known Mic Control view.")

            def reveal():
                if page:
                    open_window(page)
                elif not show_existing_window():
                    open_window()
            threading.Thread(target=reveal, daemon=True, name='show-window').start()
            return {'ok': True}
        if path == "/api/feature":
            return self.change_feature(body)
        with self.lock:
            if path == "/api/bypass" and body.get("autoLevelEnd") is True:
                return self.end_level(body)
            if path == "/api/voice/end":
                # A late browser cleanup after Quit must still acknowledge an
                # already-released lease without changing the restored sound.
                return self.end_voice(body)
            if self.retiring or self.quit_requested:
                raise ValueError("Mic Control is closing. Try again after it starts.")
            # A stale click must never unmute a new input or overwrite a newer
            # gain edit. Explicit mute is always allowed through this guard.
            if path == "/api/mixer" and body.get("micMute") == "toggle":
                body = dict(body, micMute=not self.current["mute"])  # legacy clients
            if (path in ("/api/preview", "/api/apply", "/api/revert", "/api/restore", "/api/restore/inspect")
                    and "expectedDeviceId" in body
                    and body["expectedDeviceId"] != self.device_id):
                raise MixChanged("The selected microphone changed in another window. Review your input and edits.")
            changing_input = path == "/api/mixer" and (body.get("micMute") is False
                             or body.get("guitarMute") is False or "guitarOn" in body)
            if (path in ("/api/boost", "/api/presets/use", "/api/monitor", "/api/sound", "/api/quit", "/api/disconnect-and-quit",
                         "/api/hook", "/api/detach", "/api/restore")
                    or changing_input):
                if changing_input and "expectedSwitchId" in body and body["expectedSwitchId"] != str(self._switch_generation):
                    raise ValueError("The input switches changed. Review them and try again.")
                if "expectedRevision" in body and body["expectedRevision"] != self.revision():
                    raise ValueError("Settings changed since you opened this control. Review the mix and retry.")
                if "deviceId" in body and body["deviceId"] != self.device_id:
                    raise ValueError("The selected microphone changed. Check your input and retry.")
                if path == "/api/mixer" and "expectedCable" in body and body["expectedCable"] is not self.live.active:
                    raise ValueError("The microphone route changed. Check the new route before unmuting.")
                unmute = changing_input and body.get("micMute") is False and any(
                    k in body for k in ("expectedRevision", "expectedCable", "deviceId", "expectedSwitchId"))
                if unmute and not self.live.active and (not self.mic_connected()
                        or self._direct["status"] in ("disconnected", "recovering")):
                    # Saving an unmute during an outage could expose the mic on reconnect.
                    raise ValueError("Wait for the selected microphone to reconnect before unmuting.")
                if unmute and self.live.active:
                    live = self.live.public(self)
                    if (not live["running"] or live["mutePending"] or live["reconnectSec"] is not None
                            or live["pulse"].get("link") != "muted" or live["status"].get("muted") is not True):
                        raise ValueError("Wait for the cable to confirm mute before unmuting.")
            if path in ("/api/sound", "/api/open-player", "/api/player/listen") and not self.features["sound"]:
                raise ValueError("Enable Sound modes in Studio > Settings first.")
            if path == "/api/direct-gate":
                if set(body) != {"on"} or type(body["on"]) is not bool:
                    raise ValueError("Choose Smart Gate on or off.")
                if self.live.active or self.detached or not self.mic_connected():
                    raise ValueError("Connect your Windows microphone to change Smart Gate.")
                if self.live.protected or self.current != self.applied or self.bypass or self.voice_hold or self.level_hold:
                    raise ValueError("Finish editing or measuring and turn off protected mode first.")
                if body["on"] and not self.lib.smart_ready():
                    raise ValueError("Smart Gate is unavailable. Check your microphone plugins.")
                previous = self.lib.direct_smart
                if previous != body["on"]:
                    self.lib.direct_smart = body["on"]
                    try:
                        self.write_mic(now=True)
                        if self.mic_error:
                            raise ValueError(self.mic_error)
                        self.save()
                    except (OSError, ValueError):
                        self.lib.direct_smart = previous
                        self.write_mic(now=True)
                        raise
                return self.snapshot()
            if path == "/api/live/game":
                return self.live.game_check(body)
            if path == "/api/live/check":
                self.live.checks.begin(self, STATE_FILE, body)
                return self.live.checks.public()
            if path == "/api/live":
                if body == {"start": False} and self.monitor.source == "cable":
                    self.monitor.shutdown()
                if body.get("start") is True and board is not None:
                    # Serialize both microphone senders to avoid double voice or a mute bypass.
                    with board_guard():
                        if board.route_input:
                            raise ValueError("Turn off the Soundboard microphone before starting Rust Live.")
                        self.live.change(self, body)
                else:
                    self.live.change(self, body)
                self.sync_listening(update=True)
                return self.snapshot()
            if path in ("/api/quit", "/api/disconnect-and-quit", "/api/detach"):
                if path != "/api/detach" and (body.get("fromTray") is True or body.get("fromDesktop") is True):
                    if self.current != self.applied and body.get("discardPreview") is not True:
                        raise ValueError("Studio has unsaved changes. Apply or revert them first.")
                    if self.voice_hold or self.level_hold:
                        raise ValueError("Finish or cancel the measurement before quitting.")
                    if body.get("discardTake") is not True and desktop_event("Take", read_only=True):
                        raise ValueError("A recording is still open in Studio. Save it or confirm quitting again.")
                if self.monitor.source != "mic":
                    self.monitor.shutdown()
                self.live.stop()
            if self.live.active and (
                    path in ("/api/bypass", "/api/level", "/api/device", "/api/hook", "/api/restore",
                             "/api/restart", "/api/voice/begin", "/api/crash-guard/clear", "/api/boost", "/api/presets/use")
                    or (path == "/api/mixer" and ("guitarOn" in body or "guitarMute" in body))):
                raise ValueError("Stop Rust Live before changing this control.")
            if self.live.protected and path in ("/api/bypass", "/api/level", "/api/voice/begin", "/api/restore", "/api/boost", "/api/presets/use"):
                raise ValueError("Turn off protected mode before changing this control.")
            if path == "/api/voice/begin":
                return self.begin_voice(body)
            if path == "/api/preview":
                new = self.preview_settings(body.get("settings"))
                if (new != self.current and "expectedSettings" in body
                        and self.preview_settings(body["expectedSettings"]) != self.current):
                    # A lost response may send the same preview twice. A different
                    # client changing the mix in the meantime must win over a retry.
                    raise MixChanged("The mix changed in another window. Review it before previewing.")
                if self.live.active:
                    if new["route"] != self.current["route"]:
                        raise ValueError("Stop Rust Live before switching inputs.")
                    live_engine.graph(new, self.lib, self.live.smart, self.live.adaptive, self.live.distance, self.live.focus)
                if new != self.current:
                    self._generation += 1
                ended_voice = self.release_voice(write=False)
                self.current = new
                self.bypass, self.level_hold = False, None
                self.write_mic(now=ended_voice)
                return {**self.mixer_status(), "switchId": str(self._switch_generation), "live": self.live.public(self),
                        "dirty": self.current != self.applied, "error": self.mic_error or self.config_error,
                        "latency": chain.chain_latency_ms(self.audible(), self.lib, (self.device() or {}).get("rate") or 48000),
                        "guitarLatency": chain.guitar_latency_ms(self.audible(), self.lib, (self.device() or {}).get("rate") or 48000)}
            if path == "/api/apply":
                # Check and commit under the same lock. Another window can send a
                # preview between Studio's final slider response and this request.
                if "expectedSettings" in body and self.preview_settings(body["expectedSettings"]) != self.current:
                    raise MixChanged("The mix changed in another window. Review it before applying.")
                reason = self.live.rejection()
                if reason:
                    raise ValueError(reason)
                self.release_voice(write=False)
                self.bypass, self.level_hold = False, None
                previous = self.applied
                self.applied = copy.deepcopy(self.current)
                try:
                    self.write_mic(now=True)
                    if self.mic_error or self.config_error:
                        raise ValueError(self.mic_error or self.config_error)
                    self.save()
                except (OSError, ValueError):
                    self.applied = previous
                    if self.live.protected:
                        self.write_mic(now=True)
                    raise
            elif path in ("/api/revert", "/api/bypass"):
                if (path == "/api/revert" and "expectedSettings" in body
                        and self.preview_settings(body["expectedSettings"]) != self.current):
                    raise MixChanged("The mix changed in another window. Review it before reverting.")
                if path == "/api/bypass":
                    if not isinstance(body.get("on"), bool):
                        raise ValueError("Choose whether to bypass the effects.")
                    if body.get("autoLevel") is True:
                        if not body["on"]:
                            raise ValueError("Choose a valid Auto level action.")
                        return self.begin_level(body)
                self.release_voice(write=False)
                before = self.current, self.bypass, self.level_hold
                if path == "/api/revert":
                    if self.current != self.applied:
                        self._generation += 1
                    self.current = copy.deepcopy(self.applied)
                    self.bypass, self.level_hold = False, None
                else:
                    self.level_hold = None
                    self.bypass = body["on"]
                self.write_mic(now=True)
                if self.mic_error:
                    self.current, self.bypass, self.level_hold = before
                    raise ValueError(self.mic_error)
            elif path == "/api/mixer":
                # Mute buttons and the guitar switch act like hardware switches: live and saved at once,
                # in both the previewed and the applied sound, without touching other unapplied edits.
                switches = {"micMute", "guitarMute", "guitarOn"}.intersection(body)
                if not switches or not all(isinstance(body[k], bool) for k in switches):
                    raise ValueError("Choose a mute or guitar switch and set it on or off.")
                self.release_measurement(write=False)
                previous = self.current, self.applied
                self.current, self.applied = copy.deepcopy(previous)
                for s in (self.current, self.applied):
                    if "micMute" in body:
                        s["mute"] = bool(body["micMute"])
                    if "guitarMute" in body:
                        s["guitar"]["mute"] = bool(body["guitarMute"])
                    if "guitarOn" in body and (body["guitarOn"] or s["route"] == "guitar"):
                        on = bool(body["guitarOn"])
                        s["guitar"]["on"] = on
                        s["route"] = "guitar" if on else "in1"
                self.write_mic(now=True)
                self._switch_generation += 1
                if self.mic_error:
                    self.current, self.applied = previous
                    raise ValueError(self.mic_error)
                try:
                    self.save()
                except OSError as e:
                    # Never unmute a successfully muted channel because saving failed. Roll
                    # everything else (including an attempted unmute) back to the prior route.
                    live = self.current, self.applied
                    self.current, self.applied = copy.deepcopy(previous)
                    for state in (self.current, self.applied):
                        if body.get("micMute"):
                            state["mute"] = True
                        if body.get("guitarMute"):
                            state["guitar"]["mute"] = True
                    self.write_mic(now=True)
                    if self.mic_error:
                        self.current, self.applied = live
                        raise ValueError(f"Check your mic. The live switch couldn't be saved or reversed: {e}") from e
                    if body.get("micMute") or body.get("guitarMute"):
                        self._pending_recovery_save = True
                        raise ValueError(f"Muted live but couldn't save the change: {e}") from e
                    raise
            elif path == "/api/device":
                # The selected device is the one whose APO receives mute. Keep
                # that selection stable through both ends of a chat start.
                with board_guard() as source:
                    if source is not None and source.route_input and body.get("id") != self.device_id:
                        raise ValueError("Choose Disconnect chat in Soundboard before switching microphones.")
                    self.refresh_devices()
                    # Refresh can rebind the selected mic. Recheck under the lock
                    # before removing the old device's only Windows mute.
                    if "expectedDeviceId" in body and body["expectedDeviceId"] != self.device_id:
                        raise MixChanged("The selected microphone changed. Review the inputs and try again.")
                    if "expectedSwitchId" in body and body["expectedSwitchId"] != str(self._switch_generation):
                        raise MixChanged("The input switches changed. Review the microphone and try again.")
                    if "expectedSettings" in body and self.preview_settings(body["expectedSettings"]) != self.current:
                        raise MixChanged("The mix changed in another window. Review it before switching microphones.")
                    muted, guitar, guitar_muted = self.mixer_switches()
                    if ((self.device_id or self.device_info) and body.get("id") != self.device_id and not self.detached
                            and (muted or (guitar and guitar_muted))
                            and (body.get("releaseMute") is not True or "expectedDeviceId" not in body
                                 or "expectedSwitchId" not in body)):
                        raise ValueError("Mute yourself in calls first. Switching can unmute the previous input. Confirm in Settings.")
                    if any(d["id"] == body.get("id") for d in self.devices):
                        self.release_measurement(write=False)
                        self.level_result = None
                        previous = self.device_id, self.device_info
                        self.device_id = body["id"]
                        self.write_mic(now=True)
                        if self.mic_error:
                            self.device_id, self.device_info = previous
                            raise ValueError(self.mic_error)
                        try:
                            self.save()
                        except OSError:
                            self.device_id, self.device_info = previous
                            self.write_mic(now=True)
                            raise
                        self._environment = self.connection_state()
                        if previous[0] != self.device_id:
                            self._switch_generation += 1
                            self.mic_watch.reset()
                            self._voice = self.input_change = None
                        self.monitor.sync(self.device_id if self.mic_connected() else None)
                    else:
                        raise ValueError("That microphone is no longer connected. Choose another input.")
            elif path == "/api/monitor":
                m = self.monitor
                if "on" in body and not isinstance(body["on"], bool):
                    raise ValueError("Choose whether to turn monitoring on or off.")
                if "output" in body and (not isinstance(body["output"], str) or not body["output"] or len(body["output"]) > 200):
                    raise ValueError("Choose a valid monitor output.")
                if "mode" in body and body["mode"] not in MONITOR_MODES:
                    raise ValueError("Choose a valid monitor mode.")
                if "source" in body and body["source"] not in ("mic", "preview", "cable"):
                    raise ValueError("Choose a valid monitor source.")
                if body.get("on") and m.on and body.get("source", m.source) != m.source:
                    raise ValueError("Stop Monitor before changing the source.")
                if m.on and m.source != "mic" and body.get("output", m.output) != m.output:
                    raise ValueError("Stop Monitor before changing headphones.")
                if body.get("on") and not m.on:
                    self.refresh_devices()
                    self._environment = self.connection_state()
                if "output" in body or body.get("on"):
                    requested = body.get("output", m.output)
                    out = m.selected(m.outputs, requested)
                    if requested.casefold() in m.relay_ids or m.is_relay(out):
                        raise ValueError(m.RELAY_ERROR)
                    if body.get("on") and "expectedSink" in body and (not out or out["id"] != body["expectedSink"]):
                        raise ValueError("The output changed or is unavailable. Choose headphones in Settings and try again.")
                if body.get("on") and self.release_measurement() and self.mic_error:
                    raise ValueError(self.mic_error)
                # The watchdog can also call sync(). Keep the old live route until the save succeeds.
                with m.lock:
                    previous = m.settings()
                    if "output" in body:
                        m.output = str(body["output"] or "default")[:200]
                    if body.get("mode") in MONITOR_MODES:
                        m.mode = body["mode"]
                    if "volume" in body:
                        m.volume = clamp_volume(body["volume"], m.volume)
                    if m.settings() != previous:
                        try:
                            self.save()
                        except OSError:
                            m.output, m.mode, m.volume = previous["output"], previous["mode"], previous["volume"]
                            raise
                if body.get("on") is False:
                    m.shutdown()
                elif body.get("on") and not m.on:
                    self.sync_listening(start=body.get("source", "mic"))
                else:
                    self.sync_listening()
                if m.volume != previous["volume"]:
                    m.set_volume(m.volume)
                m.sync(self.device_id if self.mic_connected() else None)
                return {"monitor": m.public()}
            elif path in ("/api/presets/save", "/api/presets/delete", "/api/presets/rename"):
                guitar = body.get("kind") == "guitar"
                store = dict(self.guitar_presets if guitar else self.presets)
                builtin = self.builtin_guitar if guitar else self.builtin
                name = body.get("name")
                if not isinstance(name, str) or not name.strip():
                    raise ValueError("Pick a different preset name.")
                if "expectedPreset" in body:
                    expected_name = name.strip()[:40] if path == "/api/presets/save" else name
                    if expected_name not in store or store[expected_name] != body["expectedPreset"]:
                        raise ValueError("That preset changed in another window. Review the latest version first.")
                if path == "/api/presets/save":
                    if not isinstance(body.get("settings"), dict):
                        raise ValueError("Settings must be an object.")
                    name = name.strip()[:40]
                    if not isinstance(body.get("createOnly", False), bool):
                        raise ValueError("Choose whether to create a new preset.")
                    # Make the duplicate check and save atomic across windows, after applying
                    # the same name limit as normal saves. Explicit overwrite still works.
                    if body.get("createOnly") and (name in store or name in builtin):
                        raise ValueError("A preset with that name already exists. Choose another name.")
                    if name in builtin:
                        raise ValueError("Pick a different preset name.")
                    if name not in store and len(store) >= MAX_PRESETS:
                        raise ValueError("That's a lot of presets. Delete a few first.")
                    settings = chain.sanitize(body["settings"], self.lib)
                    store[name] = settings["guitar"] if guitar else settings
                elif path == "/api/presets/delete":
                    store.pop(name, None)
                else:
                    new = body["to"].strip()[:40] if isinstance(body.get("to"), str) else ""
                    if name not in store:
                        raise ValueError("That preset is gone.")
                    if not new or (new != name and (new in store or new in builtin)):
                        raise ValueError("Pick a different preset name.")
                    store = {(new if k == name else k): v for k, v in store.items()}
                if guitar:
                    self.save_changes(guitar_presets=store)
                else:
                    self.save_changes(presets=store)
            elif path in ("/api/restore", "/api/restore/inspect"):
                if "expectedSettings" in body and self.preview_settings(body["expectedSettings"]) != self.current:
                    raise MixChanged("The mix changed in another window. Review it before restoring.")
                if path == "/api/restore/inspect":
                    return dict(self.prepare_restore(body.get("data"))[0], revision=self.revision())
                if body.get("replacePresets") and "expectedRevision" not in body:
                    raise ValueError("Review the backup before replacing presets.")
                count = self.restore(body.get("data"), preview=body.get("previewSound", True),
                                     add=body.get("addPresets", True), replace=body.get("replacePresets", False))
                return dict(self.snapshot(), restored=count)
            elif path == "/api/hotkey":
                raw = body.get("mute")
                combo = "" if raw in ("", None) else clean_hotkey(raw)
                if combo is None:
                    raise ValueError("Use Ctrl, Alt or Win together with a letter, a digit or an F key.")
                if combo and re.fullmatch(r"ctrl\+alt\+[0-9]", combo):
                    raise ValueError("Ctrl + Alt + 0-9 belong to the soundboard. Pick another shortcut.")
                if combo != self.mute_hotkey:
                    self.save_changes(mute_hotkey=combo, hotkey_ok=None)
            elif path == "/api/hotkey/status":  # the tray icon reports whether Windows gave it the shortcut
                if body.get("combo") == self.mute_hotkey and isinstance(body.get("ok"), bool):
                    self.hotkey_ok = body["ok"]
                return {"ok": True}
            elif path == "/api/level":
                self.validate_level(body)
                level = clean_level(body)
                if level is None:
                    raise ValueError("Incomplete level measurement.")
                self.save_changes(level=level, quiet_ok=None, input_change=None)
                self.level_result = None
                if self.device() and self.note_level(dict(level, gain=self.applied["gain"]), self.device_id, self.device()["channels"]):
                    self.save_history()
                self.mic_watch.reset()
            elif path == "/api/boost":
                # Like the mute button: live and saved at once, without touching other unapplied edits.
                gain = chain._clamp_number(body.get("gain"), *chain.LIMITS["gain"])
                if gain is None:
                    raise ValueError("Choose a boost between -12 and +24 dB.")
                current, applied = copy.deepcopy(self.current), copy.deepcopy(self.applied)
                current["gain"] = applied["gain"] = gain
                self.commit_sound(current, applied)
                log(f"boost set to {gain:g} dB")
            elif path == "/api/presets/use":
                self.use_preset(str(body.get("name", "")), body.get("builtin") is True)
            elif path == "/api/voice-level/dismiss":
                if not self._voice or self._voice["status"] != "quiet":
                    return self.snapshot()
                self.save_changes(quiet_ok=max(0.0, self._voice["short"]))
            elif path == "/api/notice/clear":
                if self.input_change:
                    self._generation += 1
                self.notice = self.input_change = None
            elif path in ("/api/hook", "/api/detach"):
                self.set_detached(path == "/api/detach")
            elif path == "/api/open-backups":
                history_dir().mkdir(exist_ok=True)
                os.startfile(str(history_dir()))
                return {"ok": True}
            elif path == "/api/open-setup":
                if not self.install_dir:
                    raise ValueError("Equalizer APO is not installed.")
                # Equalizer APO's Qt apps find their qt\platforms plugins relative to the working directory.
                os.startfile(str(self.install_dir / "DeviceSelector.exe"), cwd=str(self.install_dir))
            elif path == "/api/open-sound-settings":
                subprocess.Popen(["control.exe", "mmsys.cpl,,1"])  # Sound panel, Recording tab
            elif path == "/api/closing":
                self.closing_at = time.monotonic()
                return {"ok": True}
            elif path == "/api/restart":
                if self.optional_busy():
                    raise ValueError("Finish the recording, chat route or Player import before restarting.")
                self.release_measurement()
                self.restart_requested = True
                return {"ok": True}
            elif path == "/api/crash-guard/clear":
                pid = body.get("id")
                if not isinstance(pid, str) or pid not in self.crashed:
                    raise ValueError("Choose a disabled effect.")
                self.release_measurement(write=False)
                previous = self.crashed
                self.crashed = {k: v for k, v in previous.items() if k != pid}
                self.lib.disabled = set(self.crashed)
                try:
                    self.write_mic(now=True)
                    if self.mic_error:
                        raise ValueError(self.mic_error)
                    self.save()
                except (OSError, ValueError):
                    self.crashed = previous
                    self.lib.disabled = set(previous)
                    if not self.mic_error:
                        self.write_mic(now=True)
                    raise
                log(f"{pid} turned back on")
            elif path == "/api/sound":
                if not isinstance(body.get("mode"), str) or body["mode"] not in chain.SOUND_MODES:
                    raise ValueError("Unknown sound mode.")
                self.set_sound(body["mode"])
            elif path == "/api/player/listen":
                if not isinstance(body.get("on"), bool):
                    raise ValueError("Choose whether to pause live sound modes.")
                self.hold_sound(body["on"], body.get("session", "legacy"))
                return {"held": self.held, "mode": self.sound}
            elif path == "/api/open-player":
                threading.Thread(target=lambda: show_existing_window(PLAYER_TITLE) or open_window("player"), daemon=True).start()
                return {"ok": True}
            elif path == "/api/sound/clear-crash":
                self.save_changes(sound_crash=None)
            elif path in ("/api/quit", "/api/disconnect-and-quit"):
                # The regular quit keeps the last saved chain active in Windows.
                # Only the explicit, confirmed tray action requests a persistent disconnect.
                self.release_measurement()
                if path == "/api/disconnect-and-quit":
                    self.set_detached(True, until_start=True)
                self.quit_requested = True
                return {"ok": True}
            elif path == "/api/autostart":
                if not isinstance(body.get("on"), bool):
                    raise ValueError("Choose whether to start with Windows.")
                set_autostart(body["on"])
                self._generation += 1
                return {"autostart": autostart_enabled()}
            else:
                return None
            return self.snapshot(refresh=path in ("/api/device", "/api/hook", "/api/sound"))


app = None
board = None
board_loading = threading.Lock()
player_loading = threading.Lock()
server = None


def voice_settings(encoded):
    """Accept voice controls only. Device routing, plugin paths and crash policy are local."""
    if not encoded or len(encoded) > VOICE_HEADER_LIMIT:
        raise ValueError("Missing or oversized Voice Lab settings.")
    try:
        raw = json.loads(base64.b64decode(encoded, validate=True).decode("utf-8"))
        if not isinstance(raw, dict):
            raise ValueError
        # The take is already mono. A saved guitar mix, microphone mute or a connected
        # hardware switch must never change the take or the live routing.
        return chain.sanitize(dict(raw, route="in1", mute=False, guitar={}), app.lib)
    except (ValueError, TypeError, OverflowError, RecursionError):
        raise ValueError("Invalid Voice Lab settings.") from None


def soundboard_mic():
    """WASAPI capture ID for the processed input. Never substitute a default mic."""
    selected = app.device_id
    if (not selected or app.live.active or app.detached or app._direct["status"] != "healthy"
            or not app.mic_connected() or selected != app.device_id):
        return None
    return "{0.0.1.00000000}." + selected.casefold()


def protect_soundboard_mic():
    """A lost APO hook or reassigned endpoint must not leave a raw mic in chat.
    Never wait on Soundboard I/O from the watchdog, mixer or global shortcut.
    """
    source = board
    endpoint = source.route_input if source is not None else None
    if (not endpoint or source.disconnecting or endpoint.casefold() == soundboard_mic()
            or not source.lock.acquire(blocking=False)):
        return
    try:
        if not source.route_input or source.disconnecting:
            return
        route_id = source.route_id
        source.disconnecting = True

        def disconnect():
            with source.lock:
                try:
                    if (board is source and source.route_id == route_id and source.route_input
                            and source.route_input.casefold() != soundboard_mic()):
                        source.disconnect_unsafe()
                finally:
                    source.disconnecting = False

        try:
            threading.Thread(target=disconnect, name="soundboard-disconnect", daemon=True).start()
        except RuntimeError:
            source.disconnecting = False
            raise
    finally:
        source.lock.release()


def soundboard_action(action, body):
    global board
    if board is None:
        # Parsing/recovering a large library can involve many disk reads.
        # Only the first caller does it, without ever queuing mute behind it.
        with board_loading:
            if board is None:
                if app.retiring or app.quit_requested:
                    raise ValueError("Mic Control is closing. Try again after it starts.")
                if not app.features["soundboard"]:
                    raise ValueError("Enable Soundboard in Studio > Settings first.")
                board = soundboard.Soundboard(APP_DIR, DATA_DIR)
    # Serialize with disable, including requests queued in another window.
    # Do not hold the engine lock during decoding or native device calls.
    with board.lock:
        if app.retiring or app.quit_requested:
            raise ValueError("Mic Control is closing. Try again after it starts.")
        if not app.features["soundboard"]:
            raise ValueError("Enable Soundboard in Studio > Settings first.")
        mic_start = action == "route" and body.get("on") and body.get("mic")
        if mic_start:
            if app.live.active:
                raise ValueError("Rust Live already sends the mic. Choose clips only or stop Rust Live.")
            # A device change that started before this optional worker was
            # created could not reserve board.lock. Never reverse lock order.
            if app.lock.locked():
                raise ValueError("Microphone settings are changing. Check the input and try again.")
            controlled = soundboard_mic()
            if not controlled:
                raise ValueError("Reconnect the Windows microphone in Settings or choose clips only.")
            if not isinstance(body.get("input"), str) or body["input"].casefold() != controlled:
                raise ValueError("Use the microphone selected in Settings so Mic Control mute applies to chat.")
        if action == "_state":
            result = board.snapshot(refresh=body["refresh"])
        elif action == "_upload":
            result = board.add_file(body["filename"], body["blob"])
        elif action != "waveform":
            result = board.handle(action, body)
        if action != "waveform":
            if isinstance(result, dict) and isinstance(result.get("status"), dict):
                controlled = soundboard_mic()
                if mic_start and controlled != body["input"].casefold():
                    board.disconnect_unsafe()
                    raise ValueError("The microphone changed while connecting. Check Settings and try again.")
                result["status"]["controlledInput"] = controlled
                if result["status"].get("mic"):
                    result["status"]["micMuted"] = bool(controlled and board.route_input
                                                         and board.route_input.casefold() == controlled
                                                         and app.mixer_status()["muted"])
            return result
    return board.waveform(body.get("id"))


def active_player(guards=None):
    global players
    if players is None:
        with player_loading:
            if players is None:
                with app.lock:
                    if app.retiring or app.quit_requested:
                        raise ValueError("Mic Control is closing. Try again after it starts.")
                    if not app.features["sound"]:
                        raise ValueError("Enable Sound modes in Studio > Settings first.")
                # The library can contain hundreds of clips. The reservation
                # protects startup from disable and restart while reading them.
                players = player.Player(APP_DIR, DATA_DIR, log)
                if app.retiring or app.quit_requested:
                    players.close()
                    raise ValueError("Mic Control is closing. Try again after it starts.")
    with app.lock:
        if app.retiring or app.quit_requested:
            raise ValueError("Mic Control is closing. Try again after it starts.")
        if not app.features["sound"]:
            raise ValueError("Enable Sound modes in Studio > Settings first.")
        return guards.enter_context(players.operation()) if guards is not None else players


def player_action(action, body):
    with ExitStack() as guards:
        # Reserve the operation before allowing a concurrent feature switch.
        # Probing, rendering and the file picker run outside the mixer lock.
        return active_player(guards).handle(action, body)


def voice_reference_size():
    """Report availability only. The state response never contains audio or paths."""
    folder = STATE_FILE.parent / ".voice-reference"
    try:
        dry = folder / "input.f32"
        approved = folder / "approved.f32"
        if not dry.is_file() or not approved.is_file():
            return 0
        size = dry.stat().st_size
        if (size % 4 or not VOICE_MIN_SECONDS * VOICE_BYTES_PER_SECOND <= size <=
                VOICE_MAX_SECONDS * VOICE_BYTES_PER_SECOND or approved.stat().st_size != size):
            return 0
        return size
    except OSError:
        return 0


class Handler(BaseHTTPRequestHandler):
    timeout = 15
    # Reuse loopback connections for the desktop, tray and web views. Otherwise
    # every meter update creates a new TCP socket and a new Python thread.
    protocol_version = "HTTP/1.1"
    disable_nagle_algorithm = True

    def log_message(self, *args):
        pass

    def handle(self):
        try:
            super().handle()
        except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError):
            pass  # closing a window can reset an idle keep-alive connection

    def _send(self, code, payload, ctype="application/json", cache=False, headers=None):
        data = payload if isinstance(payload, bytes) else json.dumps(payload, separators=(",", ":")).encode()
        try:
            self._headers(code, ctype, len(data), cache, headers)
            self.wfile.write(data)
        except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError):
            # A closing window can drop the response after its action completed.
            self.close_connection = True

    def _headers(self, code, ctype, length, cache, headers=None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(length))
        if self.close_connection:
            self.send_header("Connection", "close")
        self.send_header("Cache-Control", "max-age=86400" if cache else "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        self.end_headers()

    def _stream_clip(self, path, versioned):
        """Pin the opened render and cap each simultaneous FLAC transfer to a 64 KiB buffer."""
        try:
            stream = path.open("rb")
        except FileNotFoundError:
            return self._send(404, {"error": "not found"})
        with stream:
            self._headers(200, "audio/flac", os.fstat(stream.fileno()).st_size, versioned)
            try:
                shutil.copyfileobj(stream, self.wfile, length=64 * 1024)
            except OSError:
                # A second response after headers would corrupt the FLAC. Close the connection
                # instead so a short transfer is detected by its declared Content-Length.
                self.close_connection = True

    def _trusted(self):
        # Only answer our own page: blocks other websites and DNS-rebinding tricks.
        if self.headers.get("Host") not in ALLOWED_HOSTS:
            return False
        origin = self.headers.get("Origin")
        return origin is None or origin.rstrip("/") in {f"http://{h}" for h in ALLOWED_HOSTS}

    def do_GET(self):
        if self.headers.get_all("Transfer-Encoding") or self.headers.get_all("Content-Length", []) not in ([], ["0"]):
            self.close_connection = True
            return self._send(400, {"error": "GET requests cannot have a body."})
        if not self._trusted():
            self.close_connection = True
            return self._send(403, {"error": "forbidden"})
        try:
            self._get(urlsplit(self.path))
        except (BrokenPipeError, ConnectionError):
            pass  # the window went away mid-answer
        except (ValueError, OSError) as e:
            self._send(400, {"error": str(e)[:300]})
        except Exception:  # noqa: BLE001 - one bad request must never take a thread down silently
            log(traceback.format_exc())
            self._send(500, {"error": "Internal error, see mic-control.log"})

    def _get(self, url):
        path = url.path
        if path == "/player" and not app.features["sound"]:
            return self._send(200, b'Enable Sound modes in Studio > Settings, then reopen the player.', "text/plain")
        if path in PAGES:
            name, ctype = PAGES[path]
            return self._send(200, (APP_DIR / name).read_bytes(), ctype)
        if path == "/api/live/status":
            # No device scan, settings snapshot or filesystem work on a UI tick.
            with app.lock:
                snapshot = app.live.public(app) if app.live.active else {"active": False}
            return self._send(200, snapshot)
        if path == "/api/ping":
            query = parse_qs(url.query)
            return self._send(200, app.ping(window=query.get("window") == ["1"], player=query.get("player") == ["1"],
                                            client=query.get("client", [None])[0]))
        if path == "/api/state":
            # Even the first, synchronous Windows enumeration must never delay a
            # concurrent mute or mixer command by holding the settings lock.
            app.monitor.list_outputs()
            with app.lock:
                app.last_window = time.monotonic()
                # Preserve explicit refreshes but merge an initial load with a just-completed scan.
                if not 0 <= app.last_window - app._last_scan < 0.5:
                    app.refresh_devices()
                    if app.monitor.needs_enumeration and app.monitor.outputs_at is not None:
                        app.monitor.list_outputs()  # background refresh after a change while hidden
                state = app.snapshot()
            return self._send(200, state)  # sent after the lock is released: a slow reader can't hold the settings
        if path == "/api/processing-delay":
            return self._send(200, app.processing_delay())
        if path == "/api/voice-history":
            with app.lock:
                history = app.voice_history.public(app.device_id, chain.LEVEL_TARGET)
            return self._send(200, history)
        if path == "/api/soundboard/state":
            return self._send(200, soundboard_action("_state", {"refresh": "refresh=1" in url.query}))
        if path == "/api/player/state":
            instance = active_player()
            app.last_player = time.monotonic()
            return self._send(200, instance.state())
        if path == "/api/catalog":
            return self._send(200, app.lib.public())
        if path == "/api/export":  # the backup file ("Back up" in Settings)
            with app.lock:
                data = app.export()
            return self._send(200, json.dumps(data, indent=1).encode(), "application/json",
                              headers={"Content-Disposition": f'attachment; filename="mic-control-backup-{time.strftime("%Y%m%d")}.json"'})
        if path == "/api/diagnostics":
            return self._send(200, diagnostics())
        if path == "/api/debug/threads":  # lock-free: what every engine thread is doing right now
            frames = sys._current_frames()
            dump = {t.name: "".join(traceback.format_stack(frames[t.ident])[-6:]) for t in threading.enumerate() if t.ident in frames}
            return self._send(200, {"lockHeld": app.lock.locked(), "threads": dump})
        m = re.match(r"^/player/clip/([0-9a-f]{12})/([a-z]+)\.flac$", path)
        if m:
            revision = parse_qs(url.query, keep_blank_values=True).get("rev", [None])[0]
            f = active_player().file(m.group(1), m.group(2), revision)
            return self._stream_clip(f, bool(revision)) if f else self._send(404, {"error": "not found"})
        for prefix, folder in STATIC.items():
            if path.startswith(prefix):
                f = folder / Path(path[len(prefix):]).name  # no folders, no ".."
                if f.is_file():
                    return self._send(200, f.read_bytes(), MIME.get(f.suffix, "application/octet-stream"), cache=True)
                break
        self._send(404, {"error": "not found"})

    def _voice_render(self, length):
        """In-memory preview of a local take, independent of any live recording lease."""
        if length % 4 or not VOICE_MIN_SECONDS * VOICE_BYTES_PER_SECOND <= length <= VOICE_MAX_SECONDS * VOICE_BYTES_PER_SECOND:
            self.close_connection = True
            return self._send(413 if length > VOICE_MAX_SECONDS * VOICE_BYTES_PER_SECOND else 400,
                              {"error": "Choose a 0.4 to 22 second mono take at 48 kHz."})
        if (self.headers.get("Transfer-Encoding") or len(self.headers.get_all("Content-Length", [])) != 1
                or len(self.headers.get_all("X-Voice-Settings", [])) != 1):
            self.close_connection = True
            raise ValueError("Send one Voice Lab settings header and a fixed-length float32 take.")
        # Bound uploads as well as workers. A timed-out worker keeps its slot until it exits.
        slots = VOICE_SLOTS
        if not slots.acquire(blocking=False):
            self.close_connection = True
            return self._send(429, {"error": "Two voice previews are already running. Try again shortly."},
                              headers={"Retry-After": "1"})
        started = False
        try:
            settings = voice_settings(self.headers["X-Voice-Settings"])
            deadline = time.monotonic() + self.timeout
            parts, remaining = [], length
            while remaining:
                if time.monotonic() >= deadline:
                    raise TimeoutError
                chunk = self.rfile.read1(min(remaining, 128 * 1024))
                if not chunk:
                    raise ValueError("The voice sample was interrupted.")
                parts.append(chunk)
                remaining -= len(chunk)
            samples = b"".join(parts)
            parts.clear()
            if not all(map(math.isfinite, memoryview(samples).cast("f"))):
                raise ValueError("The voice sample contains invalid numbers.")

            # Snapshot only the local device rate and crash guard. No audio, plugin work,
            # network reads or response writes may hold the state lock.
            if not app.lock.acquire(timeout=2):
                return self._send(503, {"error": "The audio settings are busy. Try again shortly."})
            try:
                rate = (app.device() or {}).get("rate") or 48000
                disabled = sorted(app.lib.disabled)
                direct_smart = app.lib.direct_smart and app.lib.smart_ready()
                native = self.headers.get("X-Mic-Engine") == "rust"
                smart = native and getattr(getattr(app, "live", None), "smart", False)
                distance = native and getattr(getattr(app, "live", None), "distance", False)
                profile = self.headers.get("X-Mic-Profile", "current")
                if profile not in ("current", "standard", "adaptive", "focus") or len(self.headers.get_all("X-Mic-Profile", [])) > 1:
                    raise ValueError("Invalid Rust Live profile.")
                if not native and profile != "current":
                    raise ValueError("Voice profiles require Rust Live.")
                if profile == "current":
                    adaptive = native and getattr(getattr(app, "live", None), "adaptive", False)
                    focus = adaptive and getattr(app.live, "focus", False)
                else:
                    adaptive = profile in ("adaptive", "focus")
                    focus = profile == "focus"
                    if focus and settings["denoise"]["model"] == "df3":
                        raise ValueError("Neural Focus requires RNNoise.")
                    if focus and not (settings["enabled"] and settings["denoise"]["on"]):
                        raise ValueError("Enable noise suppression to preview Neural Focus.")
            finally:
                app.lock.release()

            done, result = threading.Event(), {}

            def process():
                try:
                    if native:
                        result["audio"], result["warnings"] = live_engine.preview(
                            samples, settings, disabled, smart, adaptive=adaptive, distance=distance, focus=focus)
                    else:
                        import voice_render
                        result["audio"], result["warnings"] = voice_render.render(
                            samples, settings, disabled, rate=rate, direct_smart=direct_smart)
                except ValueError as error:
                    result["error"] = str(error)[:200]
                except Exception:  # Avoid putting take data or renderer internals in the log.
                    result["error"] = "The local preview failed. Try again with fewer effects."
                finally:
                    slots.release()
                    done.set()

            threading.Thread(target=process, name="voice-preview", daemon=True).start()
            started = True
        except TimeoutError:
            self.close_connection = True
            return self._send(408, {"error": "The voice sample took too long to arrive."})
        except (ValueError, OSError):
            self.close_connection = True
            raise
        finally:
            if not started:
                slots.release()

        if not done.wait(VOICE_RENDER_TIMEOUT):
            return self._send(504, {"error": "Voice preview timed out. Try a shorter take or fewer effects."})
        if "error" in result:
            raise ValueError(result["error"])
        audio, warnings = result["audio"], result["warnings"]
        if (not isinstance(audio, bytes) or len(audio) != length or not isinstance(warnings, list)
                or not all(isinstance(item, str) for item in warnings)):
            raise ValueError("The preview returned incomplete audio.")
        encoded = base64.b64encode(json.dumps(warnings, ensure_ascii=False).encode("utf-8")).decode("ascii")
        if len(encoded) > VOICE_HEADER_LIMIT:
            raise ValueError("Too many preview warnings. Try fewer effects.")
        return self._send(200, audio, "application/octet-stream", headers={"X-Voice-Warnings": encoded})

    def _voice_reference(self):
        # Only an explicit, same-origin Voice Lab request can load these two
        # fixed files. Do not put them on the static server or read user paths.
        origin = self.headers.get("Origin")
        if origin != f"http://{self.headers.get('Host')}" or self.headers.get("Sec-Fetch-Site") != "same-origin":
            return self._send(403, {"error": "Open the saved take from Voice Lab."})
        slots = VOICE_SLOTS
        if not slots.acquire(blocking=False):
            return self._send(429, {"error": "Finish the current comparison first."})
        try:
            size = voice_reference_size()
            if not size:
                return self._send(404, {"error": "Saved take unavailable. Open a dry audio file instead."})
            pair = []
            for name in ("input.f32", "approved.f32"):
                with (STATE_FILE.parent / ".voice-reference" / name).open("rb") as stream:
                    data = stream.read(size + 1)
                if len(data) != size:
                    raise ValueError("Incomplete saved take.")
                pair.append(data)
            return self._send(200, b"".join(pair), "application/octet-stream",
                              headers={"Cross-Origin-Resource-Policy": "same-origin"})
        except OSError:
            return self._send(404, {"error": "Could not read the saved take."})
        finally:
            slots.release()

    def do_POST(self):
        if not self._trusted() or self.headers.get("X-Mic-Control") != "1":
            self.close_connection = True
            return self._send(403, {"error": "forbidden"})
        # Refuse ambiguous framing before running any action. Do not interpret
        # unread bytes from an interrupted/rejected request as a second command.
        sizes = self.headers.get_all("Content-Length", [])
        if self.headers.get_all("Transfer-Encoding") or len(sizes) > 1 or (sizes and not re.fullmatch("[0-9]+", sizes[0])):
            self.close_connection = True
            return self._send(400, {"error": "Send a single fixed-length request."})
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = -1
        upload = urlsplit(self.path).path == '/api/soundboard/import'
        voice = self.path == "/api/voice/render"
        limit = (VOICE_MAX_SECONDS * VOICE_BYTES_PER_SECOND if voice else soundboard.MAX_UPLOAD if upload
                 else MAX_RESTORE if self.path in ("/api/restore", "/api/restore/inspect") else MAX_BODY)
        if not 0 <= length <= limit:
            self.close_connection = True  # don't read megabytes of junk; drop the connection after answering
            return self._send(413, {"error": "Request too large."})
        try:
            if self.path == "/api/voice/reference":
                if length:
                    self.close_connection = True
                    return self._send(400, {"error": "Expected an empty request."})
                return self._voice_reference()
            if voice:
                return self._voice_render(length)
            if upload:
                filename = parse_qs(urlsplit(self.path).query).get('name', ['clip.wav'])[0]
                blob = self.rfile.read(length)
                if len(blob) != length:
                    raise ValueError('Upload was interrupted.')
                return self._send(200, soundboard_action("_upload", {"filename": filename, "blob": blob}))
            raw = self.rfile.read(length) if length else b""
            if len(raw) != length:
                raise ValueError("Request was interrupted.")
            body = json.loads(raw) if raw else {}
            if not isinstance(body, dict):
                raise ValueError("Request must be a JSON object.")
            if self.path.startswith('/api/soundboard/'):
                action = self.path.removeprefix('/api/soundboard/')
                if action.startswith("_"):
                    raise ValueError("Unknown Soundboard command.")
                result = soundboard_action(action, body)
            elif self.path.startswith('/api/player/') and self.path != '/api/player/listen':
                result = player_action(self.path.removeprefix('/api/player/'), body)
            else:
                result = app.handle(self.path, body)
        except (ValueError, KeyError, OSError, RecursionError, TypeError) as e:
            self.close_connection = True
            problem = {"error": str(e)[:200]}
            if isinstance(e, MixChanged):
                problem["code"] = "mix_changed"
            return self._send(400, problem)
        except Exception:  # noqa: BLE001
            self.close_connection = True
            log(traceback.format_exc())
            return self._send(500, {"error": "Internal error, see mic-control.log"})
        if result is None:
            return self._send(404, {"error": "not found"})
        self._send(200, result)


restart_after_shutdown = False
monitor_was_on = False
players = None
tray = TrayIcon()
use_tray = False


def current_engine_version():
    names = (CODE_FILES[0].name, CODE_FILES[2].name, CODE_FILES[3].name, SOUNDBOARD_FILES[0].name, "voice_render.py", "live_engine.py", "mic_watch.py")
    # A standalone tray/monitor upgrade also requires a clean handover. Optional helpers
    # may be absent on a minimal install, so their absence must not prevent Python updates.
    native = [code_version(path.with_suffix(".dll")) or "absent" for path in (TRAY_EXE, MONITOR_EXE)]
    native.append(code_version(live_engine.EXE) or "absent")
    return "|".join([app_versions(names), code_version(SOUNDBOARD_FILES[1]) or "-", *native])


class UpdateWatch:
    """Decides when updated code on disk may take over from the running engine. Files that are still being
    written (a new version unzipped over the old one, an editor saving one file after another) are waited
    out, and a version that failed its start check is not tried again."""

    def __init__(self, running):
        self.running, self.seen, self.since, self.rejected = running, None, 0.0, set()

    def ready(self, version, now):
        """The version to switch to, or None. `version` is what is on disk at `now` (monotonic seconds)."""
        if version == self.running or "-" in version or version in self.rejected:
            self.seen = None
            return None
        if version != self.seen:  # changed (again): the wait starts over
            self.seen, self.since = version, now
            return None
        return version if now - self.since >= UPDATE_SETTLE else None

    def reject(self, version):
        self.rejected.add(version)
        self.seen = None


def preflight():
    """Start the code that is on disk now in a throwaway process, on a copy of the settings, and see whether it
    comes up: everything imports, the settings load and save, the configs render. Returns None when it does,
    otherwise what went wrong. An engine must never hand over to code that can't start (half-copied files, a
    broken update): that would leave no engine at all, no tray icon and no window."""
    import tempfile
    try:
        with tempfile.TemporaryDirectory(prefix="miccontrol-check-") as tmp:
            home, apo = Path(tmp) / "home", Path(tmp) / "apo"
            home.mkdir()
            apo.mkdir()
            if STATE_FILE.exists():
                shutil.copyfile(STATE_FILE, home / "settings.json")
            env = dict(os.environ, MICCONTROL_HOME=str(home), MICCONTROL_APO_CONFIG=str(apo))
            run = subprocess.run([sys.executable, str(CODE_FILES[0]), "--selfcheck", "--no-window"], env=env, cwd=str(APP_DIR),
                                 capture_output=True, text=True, errors="replace", timeout=90, creationflags=NO_WINDOW)
            if run.returncode == 0:
                return None
            try:  # what the new code wrote down about its own failure
                said = [line for line in (home / "mic-control.log").read_text(encoding="utf-8", errors="replace").splitlines() if line.strip()]
            except OSError:
                said = []
            said = said or [line for line in (run.stderr or run.stdout or "").splitlines() if line.strip()]
            return (said[-1].strip() if said else f"exit code {run.returncode}")[:300]
    except (OSError, subprocess.SubprocessError) as e:
        return str(e)[:300]


def selfcheck():
    """`--selfcheck`: does this code come up? Loads everything the engine loads at start and does what it
    does, on throwaway folders (see preflight). Exit code 0 means yes."""
    global app, board, players
    if not os.environ.get("MICCONTROL_HOME") or not APO_CONFIG_OVERRIDE:
        raise SystemExit("--selfcheck needs MICCONTROL_HOME and MICCONTROL_APO_CONFIG: it must never touch the real setup")
    board = soundboard.Soundboard(APP_DIR, DATA_DIR)
    players = player.Player(APP_DIR, DATA_DIR, log)
    app = MicControl()
    with app.lock:
        app.hook()
        app.adopt_existing()
        app.write_mic(now=True)
        app.write_sound()
        app.save()
        json.dumps(app.snapshot(refresh=True))
        json.dumps(app.export())
        if app.error:
            raise RuntimeError(app.error)
    board.close()
    players.close()


def watch_windows_devices():
    # The thread that arms a Windows registry notification must stay alive to receive it.
    signals = []
    files = CodeWatch(APP_DIR)
    try:
        app.code_watch = files
        if not APO_CONFIG_OVERRIDE and not os.environ.get("MICCONTROL_HOME"):
            for path in (CAPTURE_KEY, RENDER_KEY, APO_KEY):
                signals.append(RegistrySignal(path))
        watchdog(signals)
    finally:
        app.code_watch = None
        files.close()
        for signal in signals:
            signal.close()


def watchdog(signals=()):
    """Shut down once the window is gone (closed, or silent for a long time), and restart into the new
    code when it has been updated - once its files have settled and it has shown that it starts, right away
    if nothing is unapplied, otherwise when asked."""
    global restart_after_shutdown
    last_tick, ticks, problems = time.monotonic(), 0, 0
    crashes = []
    updates = UpdateWatch(app.engine_version)
    resume_pending = False
    while True:
        time.sleep(1)
        now = time.monotonic()
        ticks += 1
        if now - last_tick > 10:
            resume_pending = True  # carry wake events across a busy settings lock
            if app.last_ping:
                app.last_ping = now  # give the window time to wake up and ping again
        last_tick = now
        if app.quit_requested:  # first, and outside everything that could fail: Quit always quits
            signal_desktop("Quit")
            log("quit requested")
            server.shutdown()
            return
        restart = False
        try:
            # Tray retries can outlast the window's close grace period. A second process
            # poll here can also see a new exit before the supervisor gets to handle it.
            background = ((use_tray and tray.keep())
                          or app.held or player_loading.locked() or (players is not None and players.busy()))
            silent = app.last_ping and now - app.last_ping > 180 and not background
            # Keep the regular Windows monitor responsive even if settings are
            # busy. Cable and preview routes need both session and endpoint checks.
            if not resume_pending and getattr(app.monitor, "source", "mic") == "mic":
                app.monitor.sync(app.device_id if app.device_id and app.mic_connected() else None)
            closed = not background and app.window_closed(now)
            # reading the Windows crash log can take a moment: do it before taking the settings lock
            if not crashes and ticks % CRASH_CHECK_EVERY == 0:
                crashes = app.find_crashes()
            # File scans and hashing large native helpers don't need the settings
            # lock. A slow disk should never delay the global mute shortcut.
            files = app.code_watch
            version = files.poll(now) if files else current_engine_version()
            if app.lock.acquire(timeout=5):
                try:
                    # find_crashes() advances the event cursor. Carry the batch across
                    # busy ticks and quarantine faulty plugins before attempting repair.
                    if crashes:
                        app.check_crashes(crashes)
                        crashes = []
                    events = [signal.changed() for signal in signals]
                    changed = True if any(events) else None if not events or None in events else False
                    app.poll_devices(now, changed, resumed=resume_pending)
                    resume_pending = False
                    app.live.tick(app)
                    if getattr(app.monitor, "source", "mic") != "mic":
                        app.sync_listening()
                        if app.monitor.source == "cable":
                            app.monitor.sync(None)
                    if ticks % 5 == 0:
                        app.heal()
                    app.check_hold()
                    if ticks % 20 == 0:
                        app.note_voice()
                    app.publish_direct()
                    candidate = updates.ready(version, time.monotonic())
                    restart = app.ready_to_restart(candidate)
                finally:
                    app.lock.release()
                protect_soundboard_mic()
            if restart:  # outside the lock: the check takes a few seconds
                problem = preflight()
                if problem:
                    log(f"the updated code on disk doesn't start, so the running engine stays: {problem}")
                    updates.reject(version)
                    app.update_problem, app.restart_requested, restart = problem, False, False
                else:
                    app.update_problem = None
                    # During preflight another app window can start editing, or the update can change again.
                    _code_cache.clear()  # revalidate the actual contents before handing over
                    unchanged = current_engine_version() == version
                    with app.lock:
                        restart = unchanged and app.ready_to_restart(candidate, retire=True)
        except Exception:  # noqa: BLE001 - the watchdog must outlive anything: it repairs, restarts and quits
            problems += 1
            if problems <= 5 or problems % 300 == 0:  # the same failure every second must not flood the log
                log("watchdog problem (carrying on):\n" + traceback.format_exc())
            continue
        if restart:
            log("restarting into the updated engine")
            restart_after_shutdown = True
        if closed or silent or restart:
            server.shutdown()
            return


def stall_guard():
    """Its own thread, so it works even when the watchdog is the one that hangs: if something holds the
    settings for too long, the window can't load anymore. Record where (to fix it), then hand over to a
    fresh engine. The sound itself is unaffected, it runs in Windows. No clean shutdown: that would need
    the very lock that is stuck."""
    global monitor_was_on
    while True:
        time.sleep(2)
        stuck = app.lock.held_for()
        # A background update check can occupy the watchdog for longer than a recording.
        # Backstop the same lease deadline independently, without blocking the stall detector.
        hold = app.voice_hold or app.level_hold
        if hold and time.monotonic() >= hold.expires and app.lock.acquire(blocking=False):
            try:
                if app.voice_hold:
                    app.check_voice()
                if app.level_hold and time.monotonic() >= app.level_hold.expires:
                    app.release_level()
            finally:
                app.lock.release()
        if stuck > LOCK_STUCK_AFTER:
            monitor_was_on = app.monitor.on and app.monitor.source == "mic" and not app.detached  # keep hearing yourself across the restart
            log(f"engine stuck for {stuck:.0f} s, restarting. Where it hangs:\n{app.lock.holder_stack()}")
            spawn_replacement()
            os._exit(3)


def spawn_replacement():
    """Start a fresh copy of the engine that takes over once this process has exited."""
    args = [sys.executable, str(CODE_FILES[0]), "--no-window", "--wait-pid", str(os.getpid())]
    if "--port" in sys.argv:
        args += ["--port", str(PORT)]
    args.extend(flag for flag in ("--no-tray", "--tray") if flag in sys.argv)
    if monitor_was_on:
        args.append("--monitor-on")  # keep hearing yourself across the update
    subprocess.Popen(args, cwd=str(APP_DIR), creationflags=NO_WINDOW, close_fds=True)


def wait_for_pid(pid, timeout=15):
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.OpenProcess.restype = ctypes.c_void_p
    handle = k32.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
    if handle:
        try:
            k32.WaitForSingleObject(ctypes.c_void_p(handle), int(timeout * 1000))
        finally:
            k32.CloseHandle(ctypes.c_void_p(handle))


def already_running():
    try:
        req = Request(URL + "api/ping", headers={"Host": f"127.0.0.1:{PORT}"})
        with urlopen(req, timeout=0.5) as r:
            return r.status == 200
    except OSError:
        return False


_instance = None  # the mutex handle: held for as long as this process lives


def claim_instance():
    """True when this is the only engine on this port. A named Windows mutex decides it: two engines started
    in the same instant (a double-click, autostart racing the desktop shortcut) can both find the port free,
    and Windows would even let both listen on it. The mutex goes away by itself when the process ends."""
    global _instance
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateMutexW.restype = ctypes.c_void_p
    k32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_bool, ctypes.c_wchar_p]
    handle = k32.CreateMutexW(None, False, f"Local\\MicControl-engine-{PORT}")
    if not handle:
        return True  # Windows wouldn't say: the port still decides
    if ctypes.get_last_error() == 183:  # ERROR_ALREADY_EXISTS
        k32.CloseHandle(ctypes.c_void_p(handle))
        return False
    _instance = handle
    return True


def reveal(which=""):
    """Ask the engine that is already running to bring its window back (maybe hidden in the tray)."""
    try:
        urlopen(Request(URL + ("api/open-player" if which else "api/open-window"), data=b"{}", method="POST",
                        headers={"Host": f"127.0.0.1:{PORT}", "X-Mic-Control": "1"}), timeout=2).close()
    except OSError:
        open_window(which)


class Server(ThreadingHTTPServer):
    daemon_threads = True         # a hanging request can never keep the engine from exiting
    request_queue_size = 32      # Studio assets, native overview and tray can all connect at startup
    allow_reuse_address = False   # on Windows "reuse" would let a second program listen on our port

    def server_bind(self):
        import socket
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


def listen():
    """Our port. An engine that is being replaced may need a moment to let go of it."""
    for attempt in range(40):
        try:
            return Server(("127.0.0.1", PORT), Handler)
        except OSError as e:
            if attempt == 39:
                raise OSError(f"Port {PORT} on this PC is taken by another program, so the Mic Control window "
                              f"can't connect to its engine ({e}). Close that program, or restart the PC.") from e
            time.sleep(0.25)


def fatal(error):
    """The engine couldn't start. It runs without a console (pythonw), so without this it would just vanish:
    write down why, and tell the person who started it. Your sound itself is unaffected, it runs in Windows."""
    log(f"{'engine error' if server else 'could not start'}: {error}\n{traceback.format_exc()}")
    if server is None and "--no-window" not in sys.argv and "--selfcheck" not in sys.argv:  # started by hand, never got going: someone is waiting
        ctypes.windll.user32.MessageBoxW(None, f"Mic Control couldn't start.\n\n{error}\n\nDetails are in mic-control.log, "
                                               "in the Mic Control folder.", "Mic Control", 0x10)


def desktop_available():
    return (PORT == 47820 and DATA_DIR == APP_DIR and "--port" not in sys.argv
            and "--browser" not in sys.argv and DESKTOP_EXE.is_file())


def open_window(page=""):
    # Only the main production window uses the native host. Isolated tests,
    # the independent player and the explicit browser fallback stay separate.
    actions = {"": ("Show", ""), "voice-check": ("Check", "--check-voice"), "mini": ("Mini", "--mini")}
    if page in actions and desktop_available():
        try:
            action, option = actions[page]
            if not signal_desktop(action):
                args = [str(DESKTOP_EXE), "--attached"]
                if option:
                    args.append(option)
                subprocess.Popen(args, cwd=APP_DIR)
            return
        except OSError as exc:
            log(f"Desktop window unavailable, opening Studio in browser: {exc}")
    if page == "voice-check":
        page = "#voice-check"
    elif page == "mini":
        page = ""
    size = "--window-size=1240,820" if page == "player" else "--window-size=1320,900"
    candidates = [
        r"%ProgramFiles%\Google\Chrome\Application\chrome.exe",
        r"%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe",
        r"%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe",
        r"%ProgramFiles%\Microsoft\Edge\Application\msedge.exe",
    ]
    for exe in candidates:
        path = os.path.expandvars(exe)
        if os.path.exists(path):
            subprocess.Popen([path, f"--app={URL}{page}", size, "--no-first-run",
                              "--no-default-browser-check"])
            return
    webbrowser.open(URL + page)


def main():
    global app, board, players, server, PORT, URL, ALLOWED_HOSTS, monitor_was_on, use_tray
    # Native helpers target .NET 9. Use the next installed major (e.g. 10 LTS)
    # if 9 is absent, including when launched by the Windows startup entry.
    os.environ.setdefault("DOTNET_ROLL_FORWARD", "Major")
    if "--port" in sys.argv:  # for running a second copy side by side, e.g. while testing
        PORT = int(sys.argv[sys.argv.index("--port") + 1])
        URL = f"http://127.0.0.1:{PORT}/"
        ALLOWED_HOSTS = {f"127.0.0.1:{PORT}", f"localhost:{PORT}"}
    which = "player" if "--player" in sys.argv else ""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    if "--selfcheck" in sys.argv:
        return selfcheck()
    if "--wait-pid" in sys.argv:  # taking over from an engine that is restarting
        wait_for_pid(int(sys.argv[sys.argv.index("--wait-pid") + 1]))
    elif already_running():
        return open_window(which) if "--browser" in sys.argv else reveal(which)
    for _ in range(60):  # up to 15 s: the engine we replace is on its way out, or another one is still starting
        if claim_instance():
            break
        if "--wait-pid" not in sys.argv and already_running():
            return open_window(which) if "--browser" in sys.argv else reveal(which)
        time.sleep(0.25)
    else:
        log("another Mic Control engine is running but doesn't answer; not starting a second one")
        return
    app = MicControl()
    app.startup()
    app.monitor.on = "--monitor-on" in sys.argv and not app.detached
    threading.Thread(target=app.monitor.list_outputs, daemon=True, name="list-outputs").start()  # ready before the window asks
    if "--port" not in sys.argv and not os.environ.get("MICCONTROL_HOME"):  # the real app, not a test copy
        repair_autostart()
    server = listen()
    if "--port" not in sys.argv and not os.environ.get("MICCONTROL_HOME") and not APO_CONFIG_OVERRIDE:
        app.mic_watch.start()
    log(f"listening on {URL} (engine {app.engine_version})")
    # test copies (--port) run without one unless asked (--tray)
    use_tray = ("--port" not in sys.argv or "--tray" in sys.argv) and "--no-tray" not in sys.argv
    if use_tray:
        tray.keep()
    threading.Thread(target=watch_windows_devices, daemon=True, name="watchdog").start()
    threading.Thread(target=stall_guard, daemon=True).start()
    if "--no-window" not in sys.argv:
        open_window("player" if "--player" in sys.argv else "")
    try:
        server.serve_forever()
    finally:
        monitor_was_on = app.monitor.on and app.monitor.source == "mic" and not app.detached
        app.mic_watch.stop.set()
        app.monitor.shutdown()
        app.retiring = True
        if players is not None:
            players.close()
        if board is not None:
            board.close()
        tray.stop()
        app.finalize()
        server.server_close()
        log("stopped")
        if restart_after_shutdown:
            spawn_replacement()


if __name__ == "__main__":
    try:
        main()
    except Exception as e:  # noqa: BLE001 - never die silently
        fatal(e)
        sys.exit(1)
