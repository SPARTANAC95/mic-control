"""Local, in-memory preview of the mic path. No device, live config or recording files.

The caller supplies a mono dry take, already converted to 48 kHz. The original
device rate only controls whether the 48 kHz noise suppressor would be active.
VSTs run in a disposable process, never inside the HTTP server.
"""
import array
import ctypes
from functools import lru_cache
import json
import math
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parent
if __name__ == "__main__":
    sys.path.insert(0, str(ROOT))  # isolated interpreter, no current-directory imports
import chain

RATE = 48000
MIN_BYTES = 19200 * 4
MAX_BYTES = 22 * RATE * 4
MAX_HEADER = 128 * 1024
TIMEOUT = 22
FP = ctypes.POINTER(ctypes.c_float)


class RenderError(ValueError):
    """Messages suitable for the local player. Never include samples or paths."""


def _check_size(data):
    if not isinstance(data, (bytes, bytearray)) or len(data) % 4 or not MIN_BYTES <= len(data) <= MAX_BYTES:
        raise RenderError("Choose a 0.4 to 22 second mono take at 48 kHz.")


def render(samples_bytes, settings, disabled, rate=RATE, *, direct_smart=False):
    """Return (mono little-endian float32 bytes, warnings) or raise ValueError."""
    _check_size(samples_bytes)
    if not isinstance(settings, dict) or not isinstance(disabled, (list, tuple, set, frozenset)):
        raise RenderError("Invalid voice settings.")
    try:
        header = json.dumps({"settings": settings, "disabled": list(disabled), "rate": rate,
                             "direct_smart": direct_smart is True},
                            separators=(",", ":"), allow_nan=False).encode("ascii") + b"\n"
    except (TypeError, ValueError, OverflowError, RecursionError):
        raise RenderError("Invalid voice settings.") from None
    if len(header) > MAX_HEADER:
        raise RenderError("These voice settings are too large.")
    try:
        result = subprocess.run(
            [sys.executable, "-I", "-S", "-B", str(ROOT / "voice_render.py"), "--render"],
            cwd=ROOT, input=header + samples_bytes, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            timeout=TIMEOUT, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except subprocess.TimeoutExpired:
        raise RenderError("Voice preview timed out. Try a shorter take or fewer effects.") from None
    except OSError:
        raise RenderError("Could not start the local voice preview.") from None
    if result.returncode:
        raise RenderError("The voice preview stopped unexpectedly. Try disabling the last effect.")
    line, sep, pcm = result.stdout.partition(b"\n")
    try:
        if not sep or len(line) > MAX_HEADER:
            raise ValueError
        info = json.loads(line)
        if isinstance(info, dict) and isinstance(info.get("error"), str):
            raise RenderError(info["error"][:256])
        if (not isinstance(info, list) or not all(isinstance(s, str) for s in info)
                or len(pcm) != len(samples_bytes)):
            raise ValueError
    except RenderError:
        raise
    except (ValueError, RecursionError):
        raise RenderError("Voice preview returned incomplete audio.") from None
    # Check the bytes that actually crossed the worker boundary, including
    # bypassed takes. Preserve real float peaks for the UI's clipping meter.
    samples = memoryview(pcm).cast("f")
    peak = max(map(abs, samples))
    if peak > 32 or not all(map(math.isfinite, samples)):
        raise RenderError("An effect returned an unsafe signal. Reduce gain or disable the effect.")
    if peak > 1.0001:
        info.append("The preview exceeds 0 dBFS. Lower gain or enable the limiter.")
    return pcm, info


@lru_cache(maxsize=1)
def _native():
    """Load the optional x64 accelerator only in the isolated renderer."""
    if sys.platform != "win32" or ctypes.sizeof(ctypes.c_void_p) != 8:
        return None
    try:
        core = ctypes.CDLL(str(ROOT / "voice" / "bin" / "VoiceCore.dll"))
        core.voice_abi.argtypes, core.voice_abi.restype = [], ctypes.c_uint32
        if core.voice_abi() != 1:
            return None
        for fn, params in ((core.voice_gain, 1), (core.voice_biquad, 5)):
            fn.argtypes = [FP, ctypes.c_size_t] + [ctypes.c_double] * params
            fn.restype = ctypes.c_int
        return core
    except (AttributeError, OSError):
        return None


def _apply_gain(samples, gain):
    if gain == 1:
        return samples
    core = _native()
    if core:
        if core.voice_gain(ctypes.cast(samples.buffer_info()[0], FP), len(samples), gain):
            raise RenderError("Invalid gain in the voice preview.")
        return samples
    return array.array("f", (x * gain for x in samples))


def _biquad(samples, kind, hz, q, db=0.0):
    """RBJ biquads with the center frequency and Q used by the mic config."""
    w = math.tau * hz / RATE
    c, alpha = math.cos(w), math.sin(w) / (2 * q)
    a = 10 ** (db / 40)
    if kind in ("HPQ", "LPQ"):
        sign = 1 if kind == "HPQ" else -1
        b0 = b2 = (1 + sign * c) / 2
        b1 = -2 * sign * b0
        a0, a1, a2 = 1 + alpha, -2 * c, 1 - alpha
    elif kind == "PK":
        b0, b1, b2 = 1 + alpha * a, -2 * c, 1 - alpha * a
        a0, a1, a2 = 1 + alpha / a, -2 * c, 1 - alpha / a
    elif kind in ("LSC", "HSC"):
        sign = 1 if kind == "LSC" else -1
        plus, minus, width = a + 1, a - 1, 2 * math.sqrt(a) * alpha
        b0 = a * (plus - sign * minus * c + width)
        b1 = 2 * a * (sign * minus - plus * c)
        b2 = a * (plus - sign * minus * c - width)
        a0 = plus + sign * minus * c + width
        a1 = -2 * (sign * minus + plus * c)
        a2 = plus + sign * minus * c - width
    else:
        raise RenderError("Unsupported voice EQ band.")
    b0, b1, b2, a1, a2 = (k / a0 for k in (b0, b1, b2, a1, a2))
    core = _native()
    if core:
        if core.voice_biquad(ctypes.cast(samples.buffer_info()[0], FP), len(samples), b0, b1, b2, a1, a2):
            raise RenderError("Invalid filter in the voice preview.")
        return
    z1 = z2 = 0.0
    for i, x in enumerate(samples):
        y = b0 * x + z1
        z1 = b1 * x - a1 * y + z2
        z2 = b2 * x - a2 * y
        samples[i] = y


def _process(plugin, samples, pid):
    """Dual mono main input, silent sidechains. Flush lookahead before trimming."""
    delay, block = plugin.latency, plugin.block
    # The bundled RNNoise reports zero latency. Two 10 ms frames are buffered
    # internally (verified by cross-correlation). Feed exact frames to avoid
    # introducing an extra partial-frame delay.
    if pid == "rnnoise" and not delay:
        delay = 960
    if not (0 <= delay <= RATE and 1 <= block <= 4096 and
            1 <= plugin.ins <= 16 and 1 <= plugin.outs <= 16):
        raise RenderError("Unsupported channel layout or delay in a voice effect.")
    n = len(samples)
    end = ((n + delay + block - 1) // block) * block
    source = samples + array.array("f", [0.0]) * (end - n)
    output = array.array("f", [0.0]) * end
    src, dst = source.buffer_info()[0], output.buffer_info()[0]
    inputs = (FP * max(plugin.ins, 2))()
    outputs = (FP * max(plugin.outs, 2))()
    for i in range(2, len(inputs)):
        inputs[i] = (ctypes.c_float * block)()
    for i in range(1, len(outputs)):
        outputs[i] = (ctypes.c_float * block)()
    for i in range(0, end, block):
        inputs[0] = inputs[1] = ctypes.cast(src + 4 * i, FP)
        outputs[0] = ctypes.cast(dst + 4 * i, FP)
        plugin._proc(plugin.eff, inputs, outputs, block)
    return output[delay:delay + n]


def _insert(samples, lib, pid, values, warnings):
    name = lib.effect_name(pid) or pid
    if pid in lib.disabled:
        warnings.append(f"{name} skipped by crash protection.")
        return samples
    fixed = chain.FIXED_INSERTS.get(pid)
    available = lib.has_file(fixed[0]) if fixed else lib.usable(pid)
    if not available:
        warnings.append(f"{name} is unavailable and was skipped.")
        return samples
    # No caller-controlled DLL paths. Even a catalog entry must resolve to a
    # direct child of the local bundled plugins directory.
    directory = (ROOT / "plugins").resolve()
    filename = fixed[0] if fixed else lib.plugins[pid]["file"]
    path = (directory / filename).resolve()
    if path.parent != directory or path.name != filename or path.suffix.lower() != ".dll":
        raise RenderError("Invalid local voice effect.")
    from vsthost import Plugin
    try:
        # SlickEQ Live latches its output stage at mains-on. Starting with
        # factory defaults can leave saturation bypassed even after selecting Deep.
        defer_start = pid == "slickeq"
        plugin = Plugin(str(path), block=480 if pid == "rnnoise" else 512, defer_start=defer_start)
        try:
            if fixed:
                params = ((plugin.index(key), value) for key, value in values.items())
            else:
                params = ((q["index"], values.get(q["name"], q["default"])) for q in lib.plugins[pid]["params"])
            for index, value in params:
                if not 0 <= index < plugin.n or not 0 <= value <= 1:
                    raise ValueError
                plugin.set(index, float(value))
            if defer_start:
                plugin.start()
            return _process(plugin, samples, pid)
        finally:
            plugin.close()
    except Exception:
        raise RenderError(f"Could not render {name}. Disable this effect and try again.") from None


def _render_pcm(raw, settings, disabled, rate, direct_smart=False):
    _check_size(raw)
    samples = array.array("f", raw)
    if not all(map(math.isfinite, samples)) or max(map(abs, samples)) > 8:
        raise RenderError("The take contains invalid audio samples. Record it again.")
    lib = chain.Library()
    lib.disabled = set(disabled)
    s = chain.sanitize(settings, lib)
    if s["mute"]:
        return bytes(len(raw)), ["The voice channel is muted."]
    if not s["enabled"]:
        return raw, ["Voice processing is bypassed."]
    warnings = []
    if lib.load_error:
        warnings.append("The effects catalog is unavailable.")
    gain = 10 ** (s["gain"] / 20)
    samples = _apply_gain(samples, gain)
    if s["lowcut"]["on"]:
        for q in (0.54, 1.31):
            _biquad(samples, "HPQ", s["lowcut"]["freq"], q)
    lib.direct_smart = direct_smart is True
    smart = rate == RATE and lib.use_smart(s)
    if s["denoise"]["on"]:
        if rate != RATE:
            warnings.append("Noise removal is skipped because the microphone is not at 48 kHz.")
        elif smart:
            samples = _insert(samples, lib, "smartgate", chain.smart_gate_params(s["gate"]), warnings)
        elif s["denoise"]["model"] == "df3":
            samples = _insert(samples, lib, "df3", {}, warnings)
        else:
            grace = "VAD Grace Period (10ms per unit)"
            params = {"VAD Threshold": chain.DENOISE[s["denoise"]["strength"]],
                      grace: lib.norm("rnnoise", grace, 20)} if lib.usable("rnnoise") else {}
            samples = _insert(samples, lib, "rnnoise", params, warnings)
    if s["gate"]["on"] and not smart:
        samples = _insert(samples, lib, "reagate", chain.gate_params(s["gate"]), warnings)
    for name, kind in chain.BAND_FILTERS:
        band = s[name]
        db = band["gain"]
        if db:
            _biquad(samples, kind, band["freq"], band["q"], db)
    if s["hicut"]["on"]:
        _biquad(samples, "LPQ", s["hicut"]["freq"], 0.71)

    def fixed(name, pid, configure):
        nonlocal samples
        if s[name]["on"]:
            params = configure(lib, s[name]) if lib.usable(pid) else {}
            samples = _insert(samples, lib, pid, params, warnings)

    fixed("warmth", "slickeq", chain.warmth_values)
    fixed("deesser", "nova", chain.deesser_values)
    fixed("comp", "kotelnikov", chain.kotelnikov_values)
    for slot in s["rack"]:
        if slot["on"]:
            samples = _insert(samples, lib, slot["plugin"], slot["values"], warnings)
    fixed("limiter", "loudmax", chain.limiter_values)
    return samples.tobytes(), list(dict.fromkeys(warnings))


def _worker():
    try:
        header = sys.stdin.buffer.readline(MAX_HEADER + 1)
        if not header.endswith(b"\n") or len(header) > MAX_HEADER:
            raise RenderError("Invalid voice settings.")
        job = json.loads(header)
        pcm, status = _render_pcm(sys.stdin.buffer.read(MAX_BYTES + 1), **job)
    except RenderError as error:
        pcm, status = b"", {"error": str(error)}
    except Exception:
        pcm, status = b"", {"error": "Cannot render these voice settings."}
    sys.stdout.buffer.write(json.dumps(status).encode("ascii") + b"\n")
    sys.stdout.buffer.write(pcm)
    sys.stdout.buffer.flush()


if __name__ == "__main__" and sys.argv[1:] == ["--render"]:
    _worker()
