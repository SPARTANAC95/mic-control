"""Run a config through Equalizer APO's own engine (Benchmark.exe), without touching the live microphone.

Benchmark reads the real config.txt, so that file is swapped while a test runs. The swap keeps the line that
pulls in the live mic chain, so every app still gets your processed mic; only the test's own "Benchmark"
device gets the config under test. The Sound modes pause meanwhile (their "Device: all" lines would process
the test signal too) and come back when the test ends. config.txt is restored exactly, even if a test fails.

    with Bench("selftest") as bench:
        channels, errors, plugins, cpu = bench.run(chain.render(settings, lib, bench.DEVICE, bench.plugins), wav_file)
"""
import re
import shutil
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

APP = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(APP))
from server import INCLUDE_LINE, MIC_SUBDIR, apo_paths, write_atomic  # noqa: E402

RATE = 48000


def wav(path, chans, rate=RATE):
    """Write float32 channels (lists or arrays of equal length) as a WAV file."""
    n, ch = len(chans[0]), len(chans)
    data = struct.pack(f"<{n * ch}f", *[float(chans[c][i]) for i in range(n) for c in range(ch)])
    Path(path).write_bytes(b"RIFF" + struct.pack("<I", 36 + len(data)) + b"WAVEfmt "
                           + struct.pack("<IHHIIHH", 16, 3, ch, rate, rate * 4 * ch, 4 * ch, 32)
                           + b"data" + struct.pack("<I", len(data)) + data)


def read(path):
    """Channels of a 16-bit or float32 WAV file."""
    d = Path(path).read_bytes()
    pos, ch, bits, body = 12, 2, 32, b""
    while pos < len(d):
        cid, size = d[pos:pos + 4], struct.unpack_from("<I", d, pos + 4)[0]
        if cid == b"fmt ":
            ch, bits = struct.unpack_from("<H", d, pos + 10)[0], struct.unpack_from("<H", d, pos + 22)[0]
        if cid == b"data":
            body = d[pos + 8:pos + 8 + size]
        pos += 8 + size + (size & 1)
    vals = [v / 32768 for v in struct.unpack(f"<{len(body) // 2}h", body)] if bits == 16 else list(struct.unpack(f"<{len(body) // 4}f", body))
    return [vals[c::ch] for c in range(ch)]


class Bench:
    DEVICE = "Benchmark"  # the name Benchmark.exe gives its device: what the config under test is scoped to

    def __init__(self, name="selftest", copy_plugins=True):
        self.copy_plugins = copy_plugins
        self.install, self.cfg = apo_paths()
        if not self.install or not self.cfg:
            raise SystemExit("Equalizer APO is not installed.")
        self.exe = self.install / "Benchmark.exe"
        self.name = name
        self.file = self.cfg / MIC_SUBDIR / f"{name}.txt"
        self.plugins = self.cfg / MIC_SUBDIR / f"{name}-plugins"   # readable by Equalizer APO, removed afterwards
        self.sound_plugins = self.cfg / MIC_SUBDIR / f"{name}-sound"
        self.work = Path(tempfile.mkdtemp(prefix=f"miccontrol-{name}-"))
        self.config = self.cfg / "config.txt"
        self.saved = None

    def __enter__(self):
        self.saved = self.config.read_text(encoding="utf-8") if self.config.exists() else ""
        if self.copy_plugins:
            self.plugins.mkdir(parents=True, exist_ok=True)
            for f in (APP / "plugins").glob("*.dll"):
                shutil.copyfile(f, self.plugins / f.name)
        live_mic = f"Device: all\nStage: capture\n{INCLUDE_LINE}\n" if INCLUDE_LINE.lower() in self.saved.lower() else ""
        write_atomic(self.config, live_mic + f"Device: {self.DEVICE}\nStage: post-mix\nInclude: {MIC_SUBDIR}\\{self.name}.txt\n")
        return self

    def __exit__(self, *exc):
        write_atomic(self.config, self.saved.replace("\r\n", "\n"))
        self.file.unlink(missing_ok=True)
        for folder in (self.plugins, self.sound_plugins, self.work):
            shutil.rmtree(folder, ignore_errors=True)

    def restored(self):
        return self.config.read_text(encoding="utf-8").replace("\r\n", "\n") == self.saved.replace("\r\n", "\n")

    def run(self, text, src, extra=(), out=None):
        """(channels, error lines, plugins loaded, CPU line) for one config. A mic config is "capture" stage;
        Benchmark is an output, so the stage is swapped, and whatever device the config names becomes the
        Benchmark device: a "Device: all" under test must never reach your real headphones or mic."""
        text = re.sub(r"(?m)^Device: .*$", f"Device: {self.DEVICE}", text.replace("Stage: capture", "Stage: post-mix"))
        write_atomic(self.file, text)
        out = Path(out or self.work / "out.wav")
        r = subprocess.run([str(self.exe), "-i", str(src), "-o", str(out), "--nopause", "-v", *extra],
                           capture_output=True, text=True, errors="replace", timeout=300)
        log = r.stdout + r.stderr
        errors = [l.strip() for l in log.splitlines()
                  if ("rror" in l or "crash" in l or "could not" in l.lower()) and "notification" not in l]
        cpu = next((l for l in log.splitlines() if "CPU load" in l), "")
        return read(out), errors, log.count("Adding VST plugin"), cpu
