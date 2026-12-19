"""Rust Live. Optional, session-only 48 kHz mic -> VB-CABLE bridge.

The server is the control plane. It never copies live samples or opens a
microphone. The native worker receives its controls over inherited pipes.
"""
import json
import math
from pathlib import Path
import subprocess
import sys
import threading
import time

import chain

ROOT = Path(__file__).resolve().parent
EXE = ROOT / "native" / "bin" / "MicLive.exe"
HIDDEN = getattr(subprocess, "CREATE_NO_WINDOW", 0)
LABEL = "CABLE Input (VB-Audio Virtual Cable)"
LATENCY = 32.0  # 1536 frames. The partial input packet is measured separately.


def graph(settings, lib, smart=False):
    """Build a new immutable native graph. Paths never come from the client."""
    s = chain.sanitize(settings, lib)
    if not s["enabled"]:
        return {"gain": 1., "stages": []}
    stages = []

    def effect(pid, values):
        if pid in lib.disabled:
            raise ValueError(f"{pid} is paused by crash protection. Disable it before using Rust Live.")
        if pid == "reagate":
            if not lib.has_file(chain.GATE_DLL):
                raise ValueError("ReaGate is missing. Use Smart gate or disable the noise gate.")
            stages.append(dict(kind="effect", file=chain.GATE_DLL, named=list(values.items())))
        else:
            if not lib.usable(pid):
                raise ValueError(f"Install or disable {pid} before using Rust Live.")
            plugin = lib.plugins[pid]
            params = [(q["index"], values.get(q["name"], q["default"])) for q in plugin["params"]]
            stages.append(dict(kind="effect", file=plugin["file"], params=params))

    def eq(design, hz, q, db=0.):
        stages.append(dict(kind="filter", design=design, hz=hz, q=q, db=round(db, 1)))

    if s["lowcut"]["on"]:
        for q in (.54, 1.31):
            eq("HPQ", s["lowcut"]["freq"], q)
    if s["denoise"]["on"]:
        grace = "VAD Grace Period (10ms per unit)"
        if not lib.usable("rnnoise"):
            raise ValueError("Noise suppression is missing or paused. Turn it off to use Rust Live.")
        effect("rnnoise", {"VAD Threshold": chain.DENOISE[s["denoise"]["strength"]],
                           grace: lib.norm("rnnoise", grace, 20)})
    g = s["gate"]
    if g["on"]:
        if smart:
            stages.append(dict(kind="gate", args=[g[k] for k in ("thresh", "range", "attack", "hold", "release")]))
        else:
            effect("reagate", chain.gate_params(g))
    for k, design in chain.BAND_FILTERS:
        b = s[k]
        if b["gain"]:
            eq(design, b["freq"], b["q"], b["gain"])
    if s["hicut"]["on"]:
        eq("LPQ", s["hicut"]["freq"], .71)

    def fixed(k, pid, mapper):
        if s[k]["on"]:
            if not lib.usable(pid):
                raise ValueError(f"{pid} is missing or paused. Disable the effect to use Rust Live.")
            effect(pid, mapper(lib, s[k]))

    fixed("warmth", "slickeq", chain.warmth_values)
    fixed("deesser", "nova", chain.deesser_values)
    fixed("comp", "kotelnikov", chain.kotelnikov_values)
    for slot in s["rack"]:
        if slot["on"]:
            effect(slot["plugin"], slot["values"])
    fixed("limiter", "loudmax", chain.limiter_values)
    # The catalog lists RNNoise as zero-delay even though it buffers two frames.
    # The host checks actual delay again after the plugin quality modes are set.
    delay = chain.chain_latency_ms(s, lib) + (20 if s["denoise"]["on"] else 0)
    if delay > 32:
        raise ValueError("This rack exceeds the Rust Live delay budget. Remove a lookahead effect.")
    return {"gain": 10 ** (round(s["gain"], 1) / 20), "stages": stages}


def encode(value):
    return json.dumps(value, separators=(",", ":"), allow_nan=False).encode("ascii") + b"\n"


def preview(samples, settings, disabled, smart=False):
    """Exercise the complete Rust block stream without opening either device."""
    lib = chain.Library()
    lib.disabled = set(disabled)
    packet = encode(graph(settings, lib, smart))
    if len(samples) % 4 or not 19200 * 4 <= len(samples) <= 22 * 48000 * 4:
        raise ValueError("The audio length is outside Voice Lab limits.")
    try:
        result = subprocess.run([str(EXE), "--render"], input=packet + samples, cwd=ROOT,
                                capture_output=True, creationflags=HIDDEN, timeout=22)
    except (OSError, subprocess.TimeoutExpired):
        raise ValueError("The Rust Live preview is unavailable.") from None
    if result.returncode or len(result.stdout) != len(samples):
        raise ValueError(result.stderr.decode("utf-8", "replace").strip()[:180] or "Native preview failed.")
    if not all(map(math.isfinite, memoryview(result.stdout).cast("f"))):
        raise ValueError("Invalid samples in Rust Live preview.")
    return result.stdout, []


def cable(device):
    return device.get("adapter", "").lower().endswith("vb-audio virtual cable")


def cable_target(outputs):
    choices = [o for o in outputs if cable(o) and o.get("name", "").lower() == "cable input"]
    return choices[0] if len(choices) == 1 else None


def route(s):
    if s["route"] == "guitar" and s["guitar"]["mute"]:
        return "in1"
    return s["route"]


def blocked(app):
    d = app.device()
    if not app.detached:
        return "Disconnect Equalizer APO before starting Rust Live."
    if not d or cable(d):
        return "Choose a physical microphone in Settings."
    if d.get("rate") != 48000:
        return "Set the microphone format to 48 kHz in Windows."
    r = route(app.current)
    if r not in ("in1", "in2", "mix"):
        return "Mute Guitar or choose input 1, input 2 or mix. Rust Live is mono."
    if r != "in1" and (d.get("channels") or 0) < 2:
        return "Choose input 1 for a mono microphone."
    target = cable_target(app.outputs)
    if not target:
        return "One VB-Audio CABLE Input playback device is required."
    if target.get("rate") != 48000 or target.get("channels") not in (1, 2):
        return "Set CABLE Input to 48 kHz mono or stereo in Windows."
    if app.monitor.on:
        return "Turn off Monitor before starting Rust Live."
    if app.level_hold or app.voice_hold or app.bypass:
        return "Finish the current measurement or A/B first."
    if app.quit_requested or app.restart_requested:
        return "Mic Control is closing."
    return None


# Each entry is a change since the last native report. Never retain PCM,
# waveform data, plug-in paths or a device identifier in this history.
HISTORY_LIMIT = 12
WATCHED = ("micGlitches", "underruns", "overruns", "overBudget", "dropouts",
           "repeats", "crackles", "clipRuns", "invalidFrames", "dspInvalid",
           "dspClipped", "clippedFrames", "resampleClips")


def incident(history, changes):
    entry = {"time": time.strftime("%H:%M:%S"), "counts": changes}
    return [entry, *history[:HISTORY_LIMIT - 1]]


def recent_events(previous, report):
    history = previous.get("events", [])
    delta = {}
    for key in WATCHED:
        count = report.get(key, 0)
        if type(count) is not int or count < 0:
            raise ValueError("Invalid audio counter.")
        difference = count - previous.get(key, 0)
        if difference > 0:
            delta[key] = difference
    return incident(history, delta) if delta else history


def mute_pending(desired, status):
    return (status.get("muted") != desired[2]
            or status.get("muteRevision", 0) != desired[3])


class Worker:
    """One supervised session. Writes are off the UI/heartbeat threads.
    The app owns 'desired', a complete immutable tuple. The pipe thread
    coalesces edits so a slider cannot build an unbounded queue of plugins.
    """
    def __init__(self, input_id, output_id, channel, config, muted, simulate=False):
        self.endpoints = (input_id, output_id, channel)
        self.desired = (1, config, muted, 0)
        self.wake = threading.Event()
        self.done = threading.Event()
        self.serial = 0
        self.status = {}
        self.fault = None
        self.last = time.monotonic()
        self.started = self.last
        self.mute_due = None
        self.stopping = False
        self.proc = subprocess.Popen([str(EXE), "--simulate" if simulate else "--live"], cwd=ROOT,
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                     creationflags=HIDDEN)
        for fn in (self._send, self._read):
            threading.Thread(target=fn, name="rust-" + fn.__name__, daemon=True).start()

    def update(self, config, muted):
        seq, prior, before, revision = self.desired
        if config != prior or muted != before:
            if muted != before:
                # An old report with the same boolean cannot acknowledge a new
                # request. Do not extend the deadline by repeatedly toggling.
                if self.mute_due is None or not mute_pending(self.desired, self.status):
                    self.mute_due = time.monotonic()
                revision = (revision + 1) & 0xffffffff
            self.desired = (seq + int(config != prior), config, muted, revision)
            self.wake.set()

    def _send(self):
        send = self.proc.stdin
        seq, cfg, muted, _ = self.desired
        sent_revision = 0
        mic, output, channel = self.endpoints
        try:
            send.write(encode(dict(kind="start", input=mic, output=output, route=channel,
                                   serial=seq, graph=cfg, muted=muted)))
            send.flush()
            changed = time.monotonic()
            while not self.stopping:
                self.wake.wait(.045 if self.desired[0] != seq else .5)
                self.wake.clear()
                if self.stopping:
                    break
                new_seq, graph_data, new_mute, revision = self.desired
                if sent_revision != revision:
                    send.write(encode(dict(kind="mute", muted=new_mute, revision=revision)))
                    sent_revision = revision
                if seq != new_seq and time.monotonic() - changed >= .20:
                    send.write(encode(dict(kind="update", serial=new_seq, graph=graph_data)))
                    seq, changed = new_seq, time.monotonic()
                else:
                    send.write(b'{"kind":"ping"}\n')
                send.flush()
            send.write(b'{"kind":"stop"}\n')
            send.flush()
        except (OSError, ValueError):
            pass
        finally:
            try:
                send.close()
            except OSError:
                pass

    def _read(self):
        try:
            with self.proc.stdout as src:
                for line in src:
                    if len(line) > 8192:
                        break
                    report = json.loads(line)
                    if not isinstance(report, dict) or type(report.get("serial")) is not int:
                        break
                    report["events"] = recent_events(self.status, report)
                    self.status, self.serial = report, report["serial"]
                    self.last = time.monotonic()
            with self.proc.stderr as err:
                message = err.read(1024).decode("utf8", "replace").strip()
                if message:
                    self.fault = message[:200]
        except (OSError, ValueError):
            self.fault = "The engine returned an invalid status."
        finally:
            self.done.set()

    def stop(self):
        self.stopping = True
        self.wake.set()
        try:
            self.proc.wait(.45)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait(1.)
        self.done.wait(.2)

    def failure(self, now):
        if self.proc.poll() is not None or self.done.is_set():
            return self.fault or "The Rust Live process exited."
        if now - self.last > (3. if self.serial else 8.):
            return "Rust Live stopped responding."
        if self.mute_due is not None and now - self.mute_due > 1.5 and mute_pending(self.desired, self.status):
            return "Engine stopped because mute was not confirmed."
        return None


class Checks:
    """One bounded measurement. Only the explicit timing test opens devices. Only counters reach the UI."""
    def __init__(self):
        self.process = None
        self.started = 0.
        self.report = {}

    @property
    def busy(self):
        return self.process is not None

    def public(self):
        return {**self.report, "busy": self.busy,
                "seconds": int(time.monotonic() - self.started) if self.busy else 0}

    def stop(self):
        if self.process:
            proc, self.process = self.process, None
            if proc.poll() is None:
                proc.kill()
            self.report = {"cancelled": True}

    def begin(self, app, settings_path, body):
        if body == {"test": "cancel"}:
            self.stop()
            return
        if body not in ({"test": "load"}, {"test": "compare"}, {"test": "devices"}):
            raise ValueError("Choose load, devices or compare.")
        if self.busy:
            raise ValueError("A performance check is already running.")
        if app.live.active or app.voice_hold or app.level_hold or app.monitor.on or app.bypass:
            raise ValueError("Stop Rust Live, Monitor and measurements before testing.")
        if app.current != app.applied or app.quit_requested or app.restart_requested:
            raise ValueError("Apply or revert your changes before testing.")
        kind = body["test"]
        if kind in ("load", "devices"):
            command = [str(EXE), "--bench", "8"]
            if kind == "devices":
                app.refresh_devices()
                source, target = app.device(), cable_target(app.outputs)
                if not source or cable(source) or source.get("rate") != 48000:
                    raise ValueError("Choose a physical microphone at 48 kHz.")
                if not target or target.get("rate") != 48000 or target.get("channels") not in (1, 2):
                    raise ValueError("Choose a single 48 kHz mono or stereo VB-Audio CABLE Input.")
                command = [str(EXE), "--check-io", "8", source["id"], target["id"]]
            data = encode(graph(app.applied, app.lib, app.live.smart))
        else:
            if not settings_path.is_file():
                raise ValueError("Save a sound before comparing the renderers.")
            command = [sys.executable, "-B", str(ROOT / "tools" / "compare_engines.py"),
                       "--settings", str(settings_path), "--runs", "3"]
            data = b""
        proc = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, creationflags=HIDDEN, cwd=ROOT)
        self.started = time.monotonic()
        self.process = proc
        self.report = {"kind": kind}
        def read():
            try:
                out, err = proc.communicate(input=data, timeout=90 if kind == "compare" else 45)
                if proc.returncode:
                    message = err.decode("utf8", "replace").strip().splitlines()
                    raise ValueError(message[-1][:170] if message else "The test did not finish.")
                value = json.loads(out)
                if not isinstance(value, dict) or ("voices" if kind == "compare" else "baseline") not in value:
                    raise ValueError("The diagnostic report was incomplete.")
                json.dumps(value, allow_nan=False)
                report = {"kind": kind, "result": value}
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.communicate()
                report = {"kind": kind, "error": "Check timed out. Try a smaller effects rack."}
            except (OSError, ValueError, TypeError) as err:
                report = {"kind": kind, "error": str(err)[:180]}
            with app.lock:
                if self.process is proc:
                    self.report = report
                    self.process = None
        try:
            threading.Thread(target=read, name="audio-check", daemon=True).start()
        except RuntimeError:
            self.stop()
            proc.communicate()
            raise


def accumulate(previous, current):
    """Keep per-session counters across a worker restart. Never include audio."""
    if not current:
        return previous
    result = {**current}
    if previous:
        for key in ("blocks", "elapsedSec", "overBudget", "micGlitches", "missingFrames",
                    "underruns", "renderStarves", "overruns", "resyncs", "late", "invalidFrames", "dspInvalid",
                    "dspClipped", "clippedFrames", "resampleClips", "clicks", "dropouts", "repeats", "crackles", "clipRuns"):
            result[key] = current.get(key, 0) + previous.get(key, 0)
        result["events"] = (current.get("events", []) + previous.get("events", []))[:HISTORY_LIMIT]
        result["maxMs"] = max(current.get("maxMs", 0), previous.get("maxMs", 0))
    return result


class Engine:
    """All changes to worker ownership are serialized by the Mic Control lock."""
    def __init__(self, saved):
        self.protected = saved.get("protected") is True
        self.smart = saved.get("smartGate") is True
        self.available = EXE.is_file()
        self.checks = Checks()
        self.past = {}
        self.worker = self.request = self.error = None
        self.failures = self.recoveries = 0
        self.retry_at = 0.
        self.missing_since = None

    @property
    def active(self):
        return self.request is not None

    def settings(self):
        return {"protected": self.protected, "smartGate": self.smart}

    def public(self, app):
        w = self.worker
        status = w.status if w else {}
        running = bool(w and w.serial and not w.done.is_set())
        muting = bool(w and mute_pending(w.desired, status))
        rejected = self.rejection()
        return {**self.settings(), "active": self.active, "available": self.available, "running": running,
                "pending": bool(w and (not running or (not rejected and w.serial != w.desired[0])
                                        or muting)),
                "mutePending": muting,
                "status": accumulate(self.past, status) if w else self.past if self.active else {},
                "lastSession": self.past if not self.active else {}, "check": self.checks.public(),
                "recoveries": self.recoveries, "error": self.error or rejected,
                "output": LABEL, "blocked": None if self.active else blocked(app)}

    def rejection(self):
        w = self.worker
        if w and w.status.get("rejected") == w.desired[0]:
            return "Keeping the previous sound. " + str(w.status.get("reason", "Check your effects."))[:180]
        return None

    def _retire(self, interruption=None):
        w, self.worker = self.worker, None
        if w:
            w.stop()
            self.past = accumulate(self.past, w.status)
            if interruption and self.past:
                events = incident(self.past.get("events", []), {interruption: 1})
                self.past = {**self.past, "events": events}

    def stop(self, reason=None):
        self.checks.stop()
        self._retire()
        self.request = None
        self.missing_since = None
        self.error = reason

    def _launch(self, app):
        config = graph(app.audible(), app.lib, self.smart)
        self.worker = Worker(*self.request, config, app.current["mute"])
        self.error = None

    def start(self, app):
        if self.active:
            return
        if self.checks.busy:
            raise ValueError("Finish the performance check before starting Rust Live.")
        if not self.available:
            raise ValueError("The Rust Live executable is missing.")
        app.refresh_devices()
        reason = blocked(app)
        if reason:
            raise ValueError(reason)
        if app.capture_attached():
            raise ValueError("Mic Control is still attached. Disconnect it first.")
        self.request = (app.device_id, cable_target(app.outputs)["id"], route(app.current))
        self.failures = self.recoveries = 0
        self.retry_at = 0.
        try:
            self._launch(app)
            self.past = {}
        except Exception:
            self.request = None
            raise

    def change(self, app, body):
        if len(body) != 1 or type(next(iter(body.values()))) is not bool:
            raise ValueError("Choose one live switch.")
        if "start" in body and not body["start"]:
            self.stop()
            return
        if app.current != app.applied or app.bypass or app.level_hold or app.voice_hold:
            raise ValueError("Apply or revert your edits and finish any measurements first.")
        if "start" in body:
            self.start(app)
            return
        if "smartGate" in body and self.active and self.protected:
            raise ValueError("Turn off protected mode before changing the live gate.")
        attr = {"protected": "protected", "smartGate": "smart"}.get(next(iter(body)))
        if not attr:
            raise ValueError("Unknown live control.")
        prev = getattr(self, attr)
        setattr(self, attr, next(iter(body.values())))
        try:
            if self.active:
                graph(app.applied, app.lib, self.smart)
            app.save()
        except Exception:
            setattr(self, attr, prev)
            raise
        self.sync(app)

    def sync(self, app):
        if not self.active:
            return
        if not self.check_route(app):
            return
        try:
            if self.worker:
                self.worker.update(graph(app.audible(), app.lib, self.smart), app.current["mute"])
        except ValueError as e:
            self.stop(str(e))

    def check_route(self, app):
        """Recover short USB gaps only on exactly the same pinned IDs and route."""
        mic, output, channel = self.request
        target = cable_target(app.outputs)
        conflict = (not app.detached or mic != app.device_id or channel != route(app.audible())
                    or (target and target["id"] != output) or app.monitor.on)
        if not conflict and (not app.device() or not target):
            now = time.monotonic()
            if self.missing_since is None:
                self.missing_since = now
                self._retire("deviceLost")
                self.error = "Waiting up to 15 seconds for the same microphone and cable."
            if now - self.missing_since < 15.:
                return False
            conflict = True
        if conflict or blocked(app) or (self.missing_since is not None and time.monotonic() - self.missing_since >= 15.):
            self.stop("Audio routing changed. Check the selected devices and start again.")
            return False
        self.missing_since = None
        return True

    def tick(self, app):
        if not self.active:
            return
        if app.capture_attached():
            self.stop("The microphone may already be processed. Check Equalizer APO before restarting.")
            return
        if not self.check_route(app):
            return
        now = time.monotonic()
        w = self.worker
        if w:
            issue = w.failure(now)
            if not issue:
                if now - w.started > 30.:
                    self.failures = 0
                return
            self._retire("workerLost")
            self.failures += 1
            if self.failures >= 3 or (w.fault and not w.serial and self.failures == 1):
                self.stop(issue)
                return
            self.error = issue + " Retrying this device."
            self.retry_at = now + self.failures
        elif now >= self.retry_at:
            try:
                self._launch(app)
                self.recoveries += 1
            except (OSError, ValueError) as e:
                self.stop(str(e))
