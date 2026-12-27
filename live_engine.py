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
# Mirror native/src/dsp.rs ALIGN and native/src/adaptive.rs LOOK. The partial
# input packet is measured separately. Round only when displaying milliseconds.
ALIGN_FRAMES = 1890
REPAIR_FRAMES = 16
LATENCY = ALIGN_FRAMES / 48


def graph(settings, lib, smart=False, adaptive=False, distance=False, focus=False):
    """Build a new immutable native graph. Paths never come from the client."""
    s = chain.sanitize(settings, lib)
    if not s["enabled"]:
        return {"gain": 1., "stages": []}
    stages = [dict(kind='repair')] if adaptive else []
    delay = REPAIR_FRAMES if adaptive else 0

    def effect(pid, values):
        nonlocal delay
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
            delay += lib.latency_frames(pid, values=values)

    def eq(design, hz, q, db=0.):
        stages.append(dict(kind="filter", design=design, hz=hz, q=q, db=db))

    if s["lowcut"]["on"]:
        for q in (.54, 1.31):
            eq("HPQ", s["lowcut"]["freq"], q)
    deep = s["denoise"]["on"] and s["denoise"]["model"] == "df3"
    if deep:
        if "df3" in lib.disabled:
            raise ValueError("DeepFilterNet3 is paused by crash protection. Choose RNNoise or turn suppression off.")
        stages.append(dict(kind="deepfilter"))
        # The native model uses three exact hops. Only the standalone DLL
        # buffers an additional hop for hosts with arbitrary packet sizes.
        delay += 3 * 480
    elif s["denoise"]["on"]:
        grace = "VAD Grace Period (10ms per unit)"
        if not lib.usable("rnnoise"):
            raise ValueError("Noise suppression is missing or paused. Turn it off to use Rust Live.")
        effect("rnnoise", {"VAD Threshold": chain.DENOISE[s["denoise"]["strength"]],
                           grace: lib.norm("rnnoise", grace, 20)})
    if adaptive:
        # Use the same validated RNNoise controls, inside the aligned wet/dry stage.
        params = stages.pop()["params"] if s["denoise"]["on"] and not deep else None
        cleanup = dict(kind="cleanup", params=params)
        if focus and params is not None:
            cleanup["focus"] = True
        stages.append(cleanup)
    g = s["gate"]
    if g["on"]:
        if smart or adaptive:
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
    if adaptive and distance and s["comp"]["on"]:
        stages.append(dict(kind="distance"))
    fixed("comp", "kotelnikov", chain.kotelnikov_values)
    for slot in s["rack"]:
        if slot["on"]:
            effect(slot["plugin"], slot["values"])
    if adaptive and s["comp"]["on"]:
        stages.append(dict(kind="leveler"))
    fixed("limiter", "loudmax", chain.limiter_values)
    if delay > ALIGN_FRAMES:
        raise ValueError("This rack exceeds the Rust Live delay budget. Remove a lookahead effect.")
    return {"gain": 10 ** (s["gain"] / 20), "stages": stages}


def encode(value):
    return json.dumps(value, separators=(",", ":"), allow_nan=False).encode("ascii") + b"\n"


def preview(samples, settings, disabled, smart=False, adaptive=False, distance=False, focus=False):
    """Exercise the complete Rust block stream without opening either device."""
    lib = chain.Library()
    lib.disabled = set(disabled)
    packet = encode(graph(settings, lib, smart, adaptive, distance, focus))
    if len(samples) % 4 or not 19200 * 4 <= len(samples) <= 22 * 48000 * 4:
        raise ValueError("The audio length is outside Voice Lab limits.")
    try:
        result = subprocess.run([str(EXE), "--render"], input=packet + samples, cwd=ROOT,
                                capture_output=True, creationflags=HIDDEN, timeout=22)
    except (OSError, subprocess.TimeoutExpired):
        raise ValueError("The Rust Live preview is unavailable.") from None
    if result.returncode or len(result.stdout) != len(samples):
        raise ValueError(result.stderr.decode("utf-8", "replace").strip()[:180] or "Native preview failed.")
    output = memoryview(result.stdout).cast("f")
    if not all(map(math.isfinite, output)):
        raise ValueError("Invalid samples in Rust Live preview.")
    # The live stream clamps at +/-1. Inspect the whole render before playback
    # trim, even for short comparisons with too little speech to analyze.
    warnings = []
    if max(map(abs, output)) >= 1:
        warnings.append("The preview reached 0 dBFS. Lower gain or enable the limiter to avoid clipping.")
    return result.stdout, warnings


def cable(device):
    # Be conservative when excluding potential feedback sources.
    return device.get("adapter", "").lower().endswith("vb-audio virtual cable")


def cable_input(device):
    # Mirror Rust's explicit playback check. Windows can add a numeric
    # reinstall prefix. A matching suffix alone is not a cable identity.
    adapter = device.get("adapter", "").lower()
    number, dash, suffix = adapter.partition("-")
    if dash and number.isascii() and number.isdigit():
        adapter = suffix.lstrip()
    return adapter == "vb-audio virtual cable" and device.get("name", "").lower() == "cable input"


def cable_target(outputs):
    choices = [o for o in outputs if cable_input(o)]
    return choices[0] if len(choices) == 1 else None


def route(s):
    if s["route"] == "guitar" and s["guitar"]["mute"]:
        return "in1"
    return s["route"]


def cable_listener(app):
    # Only a pinned return from CABLE Output can coexist with a live sender.
    return getattr(app.monitor, "source", None) == "cable" and app.live.active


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
    if app.monitor.on and not cable_listener(app):
        return "Turn off Monitor before starting Rust Live."
    if app.level_hold or app.voice_hold or app.bypass:
        return "Finish the current measurement or A/B first."
    if app.quit_requested or app.restart_requested:
        return "Mic Control is closing."
    return None


# Each entry is a change since the last native report. Never retain PCM,
# waveform data, plug-in paths or a device identifier in this history.
HISTORY_LIMIT = 12
WATCHED = ("clicks", "micGlitches", "underruns", "overruns", "overBudget", "dropouts",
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


MUTE_FAILURE = "Engine stopped because mute was not confirmed."


def mute_pending(desired, status):
    return (status.get("muted") != desired[2]
            or status.get("muteRevision", 0) != desired[3])


def path_delay(report):
    # The transfer counter includes the Windows playback queue. Do not add
    # queueMs, bufferMs or the device period a second time.
    fields = [report.get(name) for name in ("latencyMs", "assemblyMs", "transferMs")]
    if all(type(x) in (float, int) and math.isfinite(x) and x >= 0 for x in fields):
        return round(sum(fields), 2)
    return None


class Pulse:
    """Native reports arrive every 250 ms. Never infer signal from process liveness."""
    def __init__(self, previous=None):
        # Keep recent diagnostics across recovery, never the old worker's
        # proof of delivery. A replacement must establish its own signal.
        self.write = self.signal = -math.inf
        self.first = None
        self.alerts = previous.alerts if previous else ()
        self.trend = previous.trend if previous else ()

    def update(self, old, new, now):
        for name in ("cableFrames", "signalPackets"):
            if type(new.get(name, 0)) is not int or new.get(name, 0) < 0:
                raise ValueError("Invalid cable counter.")
        if self.first is None:
            self.first = now
        wrote = new.get("cableFrames", 0) > old.get("cableFrames", 0)
        if wrote:
            self.write = now
        if (new.get("muted") or new.get("rebuffering") or new.get("ended")
                or old.get("muteRevision") != new.get("muteRevision")):
            self.signal = -math.inf
        if (wrote and not new.get("muted") and not new.get("rebuffering") and not new.get("ended")
                and new.get("signalPackets", 0) > old.get("signalPackets", 0)
                and (not old or old.get("muteRevision") == new.get("muteRevision"))):
            self.signal = now
        # Immutable half-second bins, atomically replaced by the reader.
        # Keep the worst timing and CPU per bin, never the audio or level trace.
        event = bool(new["events"]) and new["events"] is not old.get("events")
        cpu = new.get("recentCpuPct")
        cpu = round(cpu, 1) if type(cpu) in (int, float) and math.isfinite(cpu) and cpu >= 0 else None
        path = path_delay(new)
        risk = 2 if event else int(new.get("lowPadding", 0) > old.get("lowPadding", 0))
        self._record(now, path, cpu, risk, new["events"][0]["counts"] if event else None)

    def interruption(self, cause, now):
        self._record(now, None, None, 2, {cause: 1})

    def _record(self, now, path, cpu, risk, counts):
        bucket = int(now * 2)
        records = self.trend
        if records and records[-1][0] == bucket:
            _, prev_path, prev_cpu, prev_risk = records[-1]
            if prev_path is not None:
                path = max(prev_path, path or 0)
            if prev_cpu is not None:
                cpu = max(prev_cpu, cpu or 0)
            risk = max(risk, prev_risk)
            records = records[:-1]
        self.trend = (*records[-59:], (bucket, path, cpu, risk))
        if counts:
            # A minor second warning must not immediately hide a more
            # serious dropout. Keep a bounded eight-second rolling window.
            self.alerts = (*self.alerts[-63:], (now, counts))

    def public(self, report, now, age, pending, *, link_only=False):
        if not report:
            link = "starting"
        elif age >= 1.0 or report.get("ended"):
            link = "stale"
        elif pending:
            link = "switching"
        elif report.get("muted"):
            link = "muted"
        elif report.get("rebuffering"):
            link = "buffering"
        elif now - self.write >= 1.0:
            link = "waiting"
        elif now - self.signal < 0.85:
            link = "signal"
        else:
            link = "quiet"
        if link_only:
            return {"link": link}
        alert = {}
        for stamp, changes in reversed(self.alerts):
            if now - stamp >= 8.:
                break
            for key, count in changes.items():
                alert[key] = alert.get(key, 0) + count
        return {"link": link, "pathMs": path_delay(report),
                "trend": [(int(now*2)-t, path, cpu, risk) for t, path, cpu, risk in self.trend
                          if 0 <= int(now*2)-t < 60] if link != "stale" else [],
                "alert": alert}


class GameCheck:
    """User-selected interval in the existing stream, independent of UI polling.
    A fixed list of counters, no game hooks, microphone access or stored audio.
    """
    fields = ("blocks", "cableFrames", "signalPackets", "late", "lowPadding", "renderStarves", *WATCHED)

    def __init__(self):
        self.lock = threading.Lock()
        self.record = {}
        self.started = None

    def begin(self):
        with self.lock:
            if self.started is not None:
                raise ValueError("A game check is already running.")
            self.record = dict.fromkeys(self.fields, 0)
            self.record.update(interruptions=0, maxPathMs=None, peakCpuPct=None)
            self.started = time.monotonic()

    def observe(self, previous, report):
        if self.started is None:
            return
        with self.lock:
            if self.started is None:
                return
            for key in self.fields:
                self.record[key] += max(0, report.get(key, 0) - previous.get(key, 0))
            for key, val in (("maxPathMs", path_delay(report)), ("peakCpuPct", report.get("recentCpuPct"))):
                if type(val) in (float, int) and math.isfinite(val):
                    self.record[key] = max(self.record[key] or 0, val)

    def interrupted(self):
        with self.lock:
            if self.started is not None:
                self.record["interruptions"] += 1

    def finish(self):
        with self.lock:
            if self.started is not None:
                self.record["seconds"] = int(time.monotonic() - self.started)
                self.started = None

    def public(self):
        with self.lock:
            active = self.started is not None
            elapsed = int(time.monotonic() - self.started) if active else self.record.get("seconds", 0)
            return {**self.record, "seconds": elapsed, "active": active}


class Worker:
    """One supervised session. Writes are off the UI/heartbeat threads.
    The app owns 'desired', a complete immutable tuple. The pipe thread
    coalesces edits so a slider cannot build an unbounded queue of plugins.
    """
    def __init__(self, input_id, output_id, channel, config, muted, simulate=False, *, pulse=None, listen_volume=None):
        self.endpoints = (input_id, output_id, channel)
        self.desired = (1, config, muted, 0)
        self.wake = threading.Event()
        self.done = threading.Event()
        self.serial = 0
        self.status = {}
        self.pulse = pulse or Pulse()
        self.simulate = simulate
        self.observe = None
        self.fault = None
        self.last = time.monotonic()
        self.started = self.last
        self.mute_due = None
        self.stopping = False
        self.listen_volume = listen_volume
        mode = "--simulate" if simulate else "--live"
        if listen_volume is not None:
            mode = "--simulate-listen" if simulate else "--listen"
        self.proc = subprocess.Popen([str(EXE), mode], cwd=ROOT,
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                     creationflags=HIDDEN)
        try:
            for fn in (self._send, self._read):
                threading.Thread(target=fn, name="rust-" + fn.__name__, daemon=True).start()
        except RuntimeError as error:
            # Do not leave a live sender and active process without a reader
            # if the OS cannot allocate the second supervision thread.
            self.stop()
            raise OSError("Cannot start Rust Live supervision.") from error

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
            if self.stopping:
                return
            volume = self.listen_volume
            options = {} if volume is None else {"volume": volume}
            send.write(encode(dict(kind="start", input=mic, output=output, route=channel,
                                   serial=seq, graph=cfg, muted=muted, **options)))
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
                if volume != self.listen_volume:
                    volume = self.listen_volume
                    send.write(encode(dict(kind="volume", volume=volume)))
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
                    # The worker's final frame omits graph rejection details.
                    # Preserve a failed edit so reconnect cannot activate it.
                    if report.get("ended") and self.status.get("rejected") == self.desired[0]:
                        report.update(rejected=self.status["rejected"], reason=self.status.get("reason", "Check your effects."))
                    now = time.monotonic()
                    report["events"] = recent_events(self.status, report)
                    self.pulse.update(self.status, report, now)
                    if self.observe:
                        self.observe(self.status, report)
                    self.status, self.serial = report, report["serial"]
                    self.last = now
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
        # A worker relaunched while muted starts at revision zero. Its first
        # report still has to confirm mute, even without a new toggle.
        mute_due = self.mute_due
        if mute_due is None and self.desired[2]:
            mute_due = self.pulse.first
        if mute_due is not None and now - mute_due > 1.5 and mute_pending(self.desired, self.status):
            return MUTE_FAILURE
        if self.proc.poll() is not None or self.done.is_set():
            return self.fault or "The Rust Live process exited."
        if now - self.last > (3. if self.serial else 8.):
            return "Rust Live stopped responding."
        # The reporting thread can remain alive while the renderer makes no
        # forward progress. Count deliveries, never loudness or speech.
        if (not self.simulate and self.pulse.first is not None and not self.desired[2]
                and not mute_pending(self.desired, self.status)
                and now - max(self.pulse.first, self.pulse.write) >= 2.):
            if self.listen_volume is not None:
                return "Audio clock stalled. No fresh headphone writes."
            return "Audio clock stalled. No fresh CABLE Input writes."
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
        if body not in ({"test": "load"}, {"test": "compare"}, {"test": "devices"}, {"test": "extended"}, {"test": "soak"}):
            raise ValueError("Choose load, extended, soak, devices or compare.")
        if self.busy:
            raise ValueError("A performance check is already running.")
        if app.live.active or app.voice_hold or app.level_hold or app.monitor.on or app.bypass:
            raise ValueError("Stop Rust Live, Monitor and measurements before testing.")
        if app.current != app.applied or app.quit_requested or app.restart_requested:
            raise ValueError("Apply or revert your changes before testing.")
        kind = body["test"]
        if kind in ("load", "extended", "devices", "soak"):
            command = [str(EXE), "--bench", "60" if kind == "extended" else "8"]
            if kind == "soak":
                command = [str(EXE), "--soak", "1800"]
            if kind == "devices":
                app.refresh_devices()
                source, target = app.device(), cable_target(app.outputs)
                if not source or cable(source) or source.get("rate") != 48000:
                    raise ValueError("Choose a physical microphone at 48 kHz.")
                if not target or target.get("rate") != 48000 or target.get("channels") not in (1, 2):
                    raise ValueError("Choose a single 48 kHz mono or stereo VB-Audio CABLE Input.")
                command = [str(EXE), "--check-io", "8", source["id"], target["id"]]
            data = encode(graph(app.applied, app.lib, app.live.smart, app.live.adaptive, app.live.distance, app.live.focus))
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
                out, err = proc.communicate(input=data, timeout={"compare": 90, "extended": 155, "soak": 1860}.get(kind, 45))
                if proc.returncode:
                    message = err.decode("utf8", "replace").strip().splitlines()
                    raise ValueError(message[-1][:170] if message else "The test did not finish.")
                value = json.loads(out)
                key = {"compare": "voices", "soak": "loaded"}.get(kind, "baseline")
                if not isinstance(value, dict) or not isinstance(value.get(key), dict):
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
        for key in ("blocks", "cableFrames", "signalPackets", "elapsedSec", "overBudget", "micGlitches", "missingFrames",
                    "underruns", "renderStarves", "lowPadding", "overruns", "resyncs", "late", "invalidFrames", "dspInvalid",
                    "dspClipped", "clippedFrames", "resampleClips", "clicks", "dropouts", "repeats", "crackles", "clipRuns"):
            result[key] = current.get(key, 0) + previous.get(key, 0)
        result["events"] = (current.get("events", []) + previous.get("events", []))[:HISTORY_LIMIT]
        # The native averages cover just one worker. Use their actual sample
        # counts, while percentiles and recent readings stay worker-local.
        for field, weight in (("meanMs", "blocks"), ("audioCpuPct", "elapsedSec")):
            if previous.get(field) is not None and current.get(field) is not None and result[weight]:
                result[field] = (previous[field] * previous.get(weight, 0)
                                 + current[field] * current.get(weight, 0)) / result[weight]
        result["maxMs"] = max(current.get("maxMs", 0), previous.get("maxMs", 0))
        result["maxWriteGapMs"] = max(current.get("maxWriteGapMs", 0), previous.get("maxWriteGapMs", 0))
        if previous.get("peakCpuPct") is not None:
            result["peakCpuPct"] = max(previous["peakCpuPct"], current.get("peakCpuPct") or 0)
    return result


# Device discovery can complete before the exact endpoint is openable again.
# Only these errors from the native endpoint/clock path are eligible for
# further retries after a previously active session lost its device.
TRANSIENT_OPEN = ("The selected microphone is unavailable.", "CABLE Input is unavailable.",
                  "The selected Windows device is disconnected.", "Windows audio error ",
                  "Audio clock stalled.", "Microphone stopped delivering audio.",
                  "CABLE Input stopped accepting audio.")


class Engine:
    """All changes to worker ownership are serialized by the Mic Control lock."""
    def __init__(self, saved):
        self.protected = saved.get("protected") is True
        self.smart = saved.get("smartGate") is True
        self.adaptive = saved.get("adaptive") is True
        self.distance = saved.get("distance") is True
        self.focus = saved.get("focus") is True
        self.last_tick = None
        self.available = EXE.is_file()
        self.checks = Checks()
        self.game = GameCheck()
        self.past = {}
        self.worker = self.request = self.error = None
        self.history = None
        self.stop_pending = False
        self.failures = self.recoveries = 0
        self.retry_at = 0.
        self.missing_since = None

    @property
    def active(self):
        return self.request is not None

    def settings(self):
        settings = {"protected": self.protected, "smartGate": self.smart}
        if self.adaptive:
            settings["adaptive"] = True
        if self.distance:
            settings["distance"] = True
        if self.focus:
            settings["focus"] = True
        return settings

    def public(self, app, *, tray=False):
        # Heartbeat readers do not take the app lock. Read the old totals
        # before the worker so a retiring worker cannot be counted twice.
        past, w, missing, stopping = self.past, self.worker, self.missing_since, self.stop_pending
        active = self.active
        if tray and not active:
            return {"active": False}
        status = w.status if w else {}
        running = bool(w and not stopping and w.serial and not w.done.is_set() and not status.get("ended"))
        now = time.monotonic()
        waiting = None if missing is None or stopping else max(0, math.ceil(15 - (now - missing)))
        muting = bool(w and not stopping and mute_pending(w.desired, status))
        pulse = w.pulse.public(status, now, now - w.last, muting, link_only=tray) if w and isinstance(w.pulse, Pulse) else {}
        if tray:
            # Keep all signals used to confirm a mute, without constructing the
            # graph, historic counters or game reports for the notification icon.
            return {"active": active, "running": running, "mutePending": muting,
                    "reconnectSec": waiting, "pulse": pulse,
                    "status": {"muted": status["muted"]} if type(status.get("muted")) is bool else {}}
        rejected = self.rejection()
        return {"pulse": pulse, "game": self.game.public(), "desiredMute": app.current["mute"], "reconnectSec": waiting,
                **self.settings(), "adaptive": self.adaptive, "distance": self.distance, "focus": self.focus,
                "active": active, "available": self.available, "running": running,
                "pending": bool(w and (not running or (not rejected and w.serial != w.desired[0])
                                        or muting)),
                "mutePending": muting,
                "status": accumulate(past, status) if w else past if active else {},
                "lastSession": past if not active else {}, "check": self.checks.public(),
                "recoveries": self.recoveries, "error": self.error or rejected,
                "output": LABEL, "blocked": None if active else blocked(app)}

    def game_check(self, body):
        if body == {"action": "finish"}:
            self.game.finish()
        elif body == {"action": "begin"}:
            w = self.worker
            if (not w or self.stop_pending or not w.serial or w.done.is_set() or time.monotonic() - w.last >= 1.
                    or w.status.get("ended") or w.serial != w.desired[0] or mute_pending(w.desired, w.status)):
                raise ValueError("Wait for Rust Live to start before checking a game.")
            self.game.begin()
        else:
            raise ValueError("Choose begin or finish.")
        return self.game.public()

    def rejection(self):
        w = self.worker
        if w and w.status.get("rejected") == w.desired[0]:
            return "Keeping the previous sound. " + str(w.status.get("reason", "Check your effects."))[:180]
        return None

    def _interrupt(self, cause):
        # A failed edit left the previous graph running. Rebuilding from the
        # rejected draft would silently change the sound after a device gap.
        if self.rejection():
            self.stop("Audio interrupted after a rejected edit. Revert or fix the sound before starting again.")
            return False
        return self._retire(cause)

    def _retire(self, interruption=None):
        w = self.worker
        if w:
            try:
                w.stop()
            except (OSError, subprocess.TimeoutExpired):
                # Keep ownership until exit is confirmed. A watchdog retry
                # must only stop this process, never launch a second sender.
                self.stop_pending = True
                self.error = "Waiting for Rust Live to stop. No automatic restart."
                self.game.finish()
                return False
            self.worker = None
            if interruption:
                self.game.interrupted()
                if isinstance(w.pulse, Pulse):
                    self.history = Pulse(w.pulse)
                    self.history.interruption(interruption, time.monotonic())
            self.past = accumulate(self.past, w.status)
            if interruption and self.past:
                events = incident(self.past.get("events", []), {interruption: 1})
                self.past = {**self.past, "events": events}
        return True

    def stop(self, reason=None):
        self.stop_pending = True
        self.checks.stop()
        if not self._retire('workerLost' if reason else None):
            return
        self.game.finish()
        self.request = self.missing_since = self.history = None
        self.retry_at = 0.
        self.error = reason
        self.stop_pending = False

    def _launch(self, app):
        config = graph(app.audible(), app.lib, self.smart, self.adaptive, self.distance, self.focus)
        self.worker = Worker(*self.request, config, app.current["mute"], pulse=self.history)
        self.worker.observe = self.game.observe
        self.last_tick = time.monotonic()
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
            # A fresh Start creates a new session. A recovery goes through
            # _launch directly and keeps the existing check and its counters.
            with self.game.lock:
                self.game.record = {}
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
        if "focus" in body:
            if not self.adaptive or not self.available:
                raise ValueError("Neural Focus requires Adaptive voice.")
            if self.active and self.protected:
                raise ValueError("Turn off protected mode before changing Neural Focus.")
            if body["focus"] and app.applied["denoise"].get("model") == "df3":
                raise ValueError("Neural Focus requires RNNoise noise suppression.")
            if body["focus"] and not (app.applied["enabled"] and app.applied["denoise"]["on"]):
                raise ValueError("Enable effects and noise suppression before using Neural Focus.")
        if "distance" in body:
            if not self.adaptive or not self.available:
                raise ValueError("Distance assist requires Adaptive voice.")
            if self.active and self.protected:
                raise ValueError("Turn off protected mode before changing distance assist.")
        if "adaptive" in body:
            if self.active and self.protected:
                raise ValueError("Turn off protected mode before changing the live profile.")
            if body["adaptive"] and not self.available:
                raise ValueError("Adaptive voice requires Rust Live.")
        if "smartGate" in body and self.adaptive:
            raise ValueError("Adaptive voice already uses Smart gate when the gate is enabled.")
        if "smartGate" in body and self.active and self.protected:
            raise ValueError("Turn off protected mode before changing the live gate.")
        attr = {"protected": "protected", "smartGate": "smart", "adaptive": "adaptive", "distance": "distance",
                "focus": "focus"}.get(next(iter(body)))
        if not attr:
            raise ValueError("Unknown live control.")
        prev = getattr(self, attr)
        setattr(self, attr, next(iter(body.values())))
        try:
            if self.active or body.get("adaptive") or body.get("focus"):
                graph(app.applied, app.lib, self.smart, self.adaptive, self.distance, self.focus)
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
                self.worker.update(graph(app.audible(), app.lib, self.smart, self.adaptive, self.distance, self.focus), app.current["mute"])
        except ValueError as e:
            self.stop(str(e))

    def check_route(self, app):
        """Recover short USB gaps only on exactly the same pinned IDs and route."""
        if self.stop_pending:
            return False
        mic, output, channel = self.request
        target = cable_target(app.outputs)
        now = time.monotonic()
        conflict = (not app.detached or mic != app.device_id or channel != route(app.audible())
                    or (target and target["id"] != output) or (app.monitor.on and not cable_listener(app)) or app.quit_requested
                    or app.restart_requested or app.bypass or app.level_hold or app.voice_hold)
        expired = self.missing_since is not None and now - self.missing_since >= 15.
        if not conflict and not expired and (not app.device() or not target):
            if self.missing_since is None:
                self.missing_since = now
            if self._interrupt("deviceLost"):
                self.error = "Waiting up to 15 seconds for the same microphone and cable."
            return False
        if conflict or expired or blocked(app):
            self.stop("Audio routing changed. Check the selected devices and start again.")
            return False
        # Do not clear the deadline on enumeration alone. A flapping USB
        # connection must not extend a 15-second recovery indefinitely.
        return True

    def tick(self, app):
        if self.stop_pending:
            self.stop()
            return
        if not self.active:
            return
        now = time.monotonic()
        resumed = self.last_tick is not None and now - self.last_tick > 5.
        self.last_tick = now
        if resumed:
            # The watchdog can pause for sleep or a long system stall. Recheck
            # both endpoint IDs even when the driver did not send a notification.
            app.refresh_devices()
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
                if w.serial and w.status.get("cableFrames", 0) and not w.status.get("ended"):
                    self.missing_since = None
                if now - w.started > 30.:
                    self.failures = 0
                return
            if issue == MUTE_FAILURE:
                # Do not reopen a route whose mute could not be verified.
                self.stop(issue)
                return
            # A failed WASAPI client may be the first notification of a USB
            # disconnect. Check Windows before consuming the restart budget.
            app.refresh_devices()
            if not self.active or self.worker is not w:
                return
            interrupted = resumed or issue.startswith(("Audio clock stalled.", "Microphone stopped delivering audio.",
                                                       "CABLE Input stopped accepting audio."))
            if not self._interrupt("clockLost" if interrupted else "workerLost"):
                return
            self.failures += 1
            reopening = self.missing_since is not None or self.recoveries > 0
            transient = reopening and issue.startswith(TRANSIENT_OPEN)
            if self.failures >= 3 or (w.fault and not w.serial and not transient):
                self.stop(issue)
                return
            self.error = issue + " Retrying this device."
            self.retry_at = now + (.25 if interrupted and self.failures == 1 else self.failures)
        elif now >= self.retry_at:
            # The route may have changed while we waited. Refuse any fallback.
            app.refresh_devices()
            if not self.active or not self.check_route(app):
                return
            if app.capture_attached():
                self.stop("Disconnect Equalizer APO before restarting Rust Live.")
                return
            try:
                self._launch(app)
                self.recoveries += 1
            except (OSError, ValueError) as e:
                self.stop(str(e))
