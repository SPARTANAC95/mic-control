"""Offline A/B of the previous Voice Lab and Rust Live render workers.

    python tools/compare_engines.py
    python tools/compare_engines.py --wav dry.wav --settings settings.json --runs 5

Input is a dry mono 48 kHz float32 or PCM16 WAV. Both renders use the same
voice chain, with the original gate and no routing or mute. No devices,
network, APO configuration or saved audio are involved. Equalizer APO's
Benchmark.exe uses the active configuration and is deliberately excluded.
"""
import argparse
from array import array
import ctypes
import json
import math
from operator import mul
from pathlib import Path
from statistics import median
import struct
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import chain
import live_engine
import voice_render as reference

RATE = reference.RATE

try:
    from math import sumprod
except ImportError:  # Python 3.10 and 3.11
    def sumprod(x, y):
        return sum(map(mul, x, y))


def dry_take(wav):
    if not wav:
        # Repeatable voiced harmonics, level changes, pauses and an uneven ending.
        samples = array("f")
        phase = 0.0
        for i in range(RATE * 6 + 127):
            t = i / RATE
            phase += math.tau * (126 + 20 * math.sin(5.1 * t)) / RATE
            level = (0, .038, .005, .064, .016, .028)[int(t) % 6]
            envelope = max(0, math.sin(math.pi * (t % .31) / .31) - .07)
            samples.append(level * envelope * sum(math.sin(n * phase) / n for n in range(1, 12)))
        return samples.tobytes()

    # Python 3.12 wave cannot read the IEEE float WAVs exported by Voice Lab.
    with wav.open("rb") as f:
        blob = f.read(reference.MAX_BYTES + 65537)
    if len(blob) > reference.MAX_BYTES + 65536 or blob[:4] != b"RIFF" or blob[8:12] != b"WAVE":
        raise ValueError("Use a mono 48 kHz WAV, 0.4 to 22 seconds.")
    end = struct.unpack_from("<I", blob, 4)[0] + 8
    if end != len(blob):
        raise ValueError("Incorrect WAV length.")
    fmt = data = None
    pos = 12
    while pos + 8 <= end:
        tag, size = struct.unpack_from("<4sI", blob, pos)
        pos += 8
        if pos + size > end:
            raise ValueError("Incomplete WAV chunk.")
        if tag == b"fmt ":
            if fmt is not None or size < 16:
                raise ValueError("Invalid WAV format.")
            fmt = struct.unpack_from("<HHIIHH", blob, pos)
        if tag == b"data":
            if data is not None:
                raise ValueError("Choose one WAV stream.")
            data = blob[pos:pos + size]
        pos += size + (size & 1)
    if fmt is None or data is None or pos != end:
        raise ValueError("Invalid WAV chunks.")
    if fmt == (1, 1, RATE, RATE * 2, 2, 16) and not len(data) % 2:
        data = array("f", (v / 32768 for v in memoryview(data).cast("h"))).tobytes()
    elif fmt != (3, 1, RATE, RATE * 4, 4, 32):
        raise ValueError("Choose a mono 48 kHz IEEE float32 or PCM16 WAV.")
    if not reference.MIN_BYTES <= len(data) <= reference.MAX_BYTES or len(data) % 4:
        raise ValueError("Use 0.4 to 22 seconds of whole mono samples.")
    if not all(-8 <= v <= 8 for v in memoryview(data).cast("f")):
        raise ValueError("Invalid WAV samples.")
    return data


def workers(path, pcm):
    lib = chain.Library()
    if path:
        # This path may also be supplied by Studio for an offline diagnostics run.
        with path.open("rb") as source:
            document = source.read(16 * 1024 * 1024 + 1)
        if len(document) > 16 * 1024 * 1024:
            raise ValueError("The settings file is too large.")
        obj = json.loads(document.decode("utf-8-sig"))
        if not isinstance(obj, dict) or not isinstance(obj.get("applied"), dict):
            raise ValueError("Expected a Mic Control settings file with applied settings.")
        if not isinstance(obj.get("crashGuard", {}), dict):
            raise ValueError("Invalid crash protection settings.")
        lib.disabled = set(obj.get("crashGuard", {}))
        settings = chain.sanitize(obj["applied"], lib)
    else:
        settings = chain.builtin_presets(lib)["Podcast Deep"]
    if not settings["enabled"]:
        raise ValueError("Effects are bypassed. Choose an enabled profile.")
    settings["mute"] = False
    # Prepare both requests up front. Time only the worker lifecycle, including
    # process startup, plugin loading, the same amount of PCM I/O and shutdown.
    cfg = live_engine.graph(settings, lib, smart=False)
    header = live_engine.encode(dict(settings=settings, disabled=sorted(lib.disabled), rate=RATE))
    if len(header) > reference.MAX_HEADER:
        raise ValueError("Too many effect settings.")
    return {
        "voiceLab": ([sys.executable, "-I", "-S", "-B", str(ROOT / "voice_render.py"), "--render"], header + pcm),
        "rustLive": ([str(live_engine.EXE), "--render"], live_engine.encode(cfg) + pcm),
    }


def cpu_ms(proc):
    """Windows process user + kernel time over all worker threads after exit."""
    if sys.platform != "win32" or not hasattr(proc, "_handle"):
        return None
    clock = ctypes.windll.kernel32.GetProcessTimes
    values = [ctypes.c_ulonglong() for _ in range(4)]
    if clock(ctypes.c_void_p(int(proc._handle)), *(ctypes.byref(v) for v in values)):
        return (values[2].value + values[3].value) / 10000
    return None


def render(name, task, size):
    command, payload = task
    start = time.perf_counter_ns()
    with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          creationflags=live_engine.HIDDEN, cwd=ROOT) as child:
        try:
            output, _ = child.communicate(payload, timeout=reference.TIMEOUT)
        except subprocess.TimeoutExpired:
            child.kill()
            child.communicate()
            raise ValueError(f"{name} timed out.") from None
        elapsed = (time.perf_counter_ns() - start) / 1e6
        cpu = cpu_ms(child)
        if child.returncode:
            raise ValueError(f"{name} failed. Check installed effects and the selected rack.")
    if name == "voiceLab":
        header, complete, output = output.partition(b"\n")
        if not complete or json.loads(header) != []:
            raise ValueError("Voice Lab reported a warning or error. Check gain and installed effects.")
    if len(output) != size or not all(map(math.isfinite, memoryview(output).cast("f"))):
        raise ValueError(f"{name} returned invalid or incomplete audio.")
    return elapsed, cpu, output


def db(power):
    return round(10 * math.log10(power), 5) if power > 0 else None


def difference(a, b):
    """Compare latency-compensated samples. No gain matching or realignment."""
    x, y = memoryview(a).cast("f"), memoryview(b).cast("f")
    power = math.fsum(v * v for v in x)
    if not power or not any(y):
        raise ValueError("Silent render. Choose a recording with clear speech.")
    residual = math.fsum((u - v) ** 2 for u, v in zip(x, y))
    # Locate the strongest 20 ms window within the shared +/- 50 ms search.
    # Report the best local match as an offset, never as hardware latency.
    span, width = RATE // 20, RATE // 50
    center = max(range(span, len(x) - span - width + 1, width),
                 key=lambda i: sumprod(x[i:i+width], x[i:i+width]))
    clip = x[center:center+width]

    def score(lag):
        part = y[center+lag:center+lag+width]
        return sumprod(clip, part) / max(math.sqrt(sumprod(part, part)), 1e-20)

    lag = max(range(-span, span + 1), key=lambda n: (score(n), -abs(n)))
    return {"relativeErrorDb": db(residual / power), "exactMatch": a == b,
            "maxAbsDifference": max(abs(u-v) for u, v in zip(x, y)),
            "compensatedOffsetFrames": lag}


def summary(rows, render_bytes):
    times = [r[0] for r in rows]
    cpus = [r[1] for r in rows if r[1] is not None]
    samples = memoryview(render_bytes).cast("f")
    return {"medianWallMs": round(median(times), 3), "worstWallMs": round(max(times), 3),
            "medianWorkerCpuMs": round(median(cpus), 3) if len(cpus) == len(rows) else None,
            "repeatable": all(r[2] for r in rows), "peakDbfs": db(max(map(abs, samples)) ** 2),
            "rmsDbfs": db(math.fsum(v * v for v in samples) / len(samples)),
            "fullScaleSamples": sum(abs(v) >= 1 for v in samples)}


def compare(pcm, settings, runs):
    jobs = workers(settings, pcm)
    records = {key: [] for key in jobs}
    warm = {}
    for cycle in range(runs + 1):
        for name in (jobs if cycle % 2 == 0 else reversed(jobs)):
            wall, cpu, data = render(name, jobs[name], len(pcm))
            if cycle == 0:
                warm[name] = data
            else:
                records[name].append((wall, cpu, data == warm[name]))
    return {"scope": "Offline Voice Lab vs Rust Live. No Equalizer APO, devices or Discord.",
            "timing": "Per take including worker startup and teardown. CPU is process time, not live load.",
            "alignment": "Both outputs are delay-compensated. Offset is not end-to-end latency.",
            "rateHz": RATE, "seconds": len(pcm) / (4 * RATE), "runsPerWorker": runs, "warmupPerWorker": 1,
            "voices": {name: summary(records[name], warm[name]) for name in jobs},
            "comparison": difference(warm["voiceLab"], warm["rustLive"])}


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--wav", type=Path, help="Dry 48 kHz mono WAV. Defaults to synthetic harmonics.")
    parser.add_argument("--settings", type=Path, help="Read applied settings. Defaults to built-in Podcast Deep.")
    parser.add_argument("--runs", type=int, default=5, choices=range(2, 21))
    parser.add_argument("--stress", type=int, metavar="SECONDS",
                        help="Also time 2 to 60 s at idle and under CPU load with this signal.")
    args = parser.parse_args()
    if args.stress is not None and not 2 <= args.stress <= 60:
        parser.error("Use a stress duration between 2 and 60 seconds per pass.")
    try:
        samples = dry_take(args.wav)
        result = compare(samples, args.settings, args.runs)
        if args.stress:
            cmd, payload = workers(args.settings, samples)["rustLive"]
            proc = subprocess.run([cmd[0], "--bench", str(args.stress)], input=payload,
                                  capture_output=True, timeout=2 * args.stress + 30,
                                  cwd=ROOT, creationflags=live_engine.HIDDEN)
            if proc.returncode:
                raise ValueError("Rust load test failed. Check the native engine and plugins.")
            result["stress"] = json.loads(proc.stdout)
        print(json.dumps(result, indent=2, allow_nan=False))
    except subprocess.TimeoutExpired:
        parser.error("The load test timed out.")
    except OSError:
        parser.error("Check the input, settings and local worker files.")
    except (ValueError, KeyError, TypeError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
