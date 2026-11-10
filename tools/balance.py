"""Measure the built-in mic presets on speech, through Equalizer APO's own engine (a tuning tool and a check).

    python tools/balance.py            table: loudness, range, true peak and pause noise of every preset
    python tools/balance.py --fit      also prints the compressor makeup that puts each preset on the target
    python tools/balance.py --check    exit code 1 unless every preset is within 1 LU of the target

The presets are balanced for a voice at chain.LEVEL_TARGET (where Auto level puts it), so the test signal is
speech at exactly that level: two Windows voices, a passage spoken quietly (-8 dB) and one excited (+6 dB),
pauses, and steady room noise 40 dB under the voice. Every preset should come out equally loud (switching
presets must change the sound, not the volume) and never above the limiter's ceiling.
Needs ffmpeg, numpy and Equalizer APO. Quit Mic Control first (it repairs config.txt while this runs).
"""
import re
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path

import numpy as np

APP = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(APP))
sys.path.insert(0, str(APP / "tools"))
import chain as C  # noqa: E402
from apobench import RATE, Bench, wav  # noqa: E402

TARGET_LUFS = -17.0   # what a finished voice should measure: between podcast (-16) and broadcast (-23) practice
TEXT = ("Welcome back to the show. Today we are talking about sound, and why some voices are simply easier to "
        "listen to than others. She sells seashells by the seashore, six sharp scissors, and a special sauce. "
        "Sometimes I speak quietly, almost under my breath. And sometimes I get loud, because the game just got "
        "exciting! Okay. Let's settle down again, take a breath, and carry on with the story.")
NO_WINDOW = 0x08000000


def tts(folder):
    """One WAV per installed Windows voice (48 kHz mono)."""
    script = ("Add-Type -AssemblyName System.Speech; $s = New-Object System.Speech.Synthesis.SpeechSynthesizer;"
              "$fmt = New-Object System.Speech.AudioFormat.SpeechAudioFormatInfo(48000,"
              " [System.Speech.AudioFormat.AudioBitsPerSample]::Sixteen, [System.Speech.AudioFormat.AudioChannel]::Mono);"
              "$i = 0; foreach ($v in $s.GetInstalledVoices()) { $s.SelectVoice($v.VoiceInfo.Name);"
              f" $s.SetOutputToWaveFile('{folder}\\voice' + $i + '.wav', $fmt); $s.Speak('{TEXT.replace(chr(39), chr(39) * 2)}');"
              " $s.SetOutputToNull(); $i++ }")
    subprocess.run(["powershell", "-NoProfile", "-Command", script], check=True, capture_output=True, creationflags=NO_WINDOW)
    files = sorted(Path(folder).glob("voice*.wav"))[:2]
    if not files:
        raise SystemExit("No Windows voice is installed, so there is no speech to measure with.")
    return [np.frombuffer(f.read_bytes()[44:], dtype="<i2").astype(np.float64) / 32768 for f in files]


def active_rms_db(x, n=2400):
    """Level of the speech itself: RMS over the 50 ms frames that hold speech (pauses don't count)."""
    f = x[:len(x) // n * n].reshape(-1, n)
    rms = np.sqrt((f ** 2).mean(axis=1)) + 1e-12
    loud = rms > rms.max() * 10 ** (-30 / 20)
    return 20 * np.log10(np.sqrt((f[loud] ** 2).mean()))


def pink(n, rng):
    spectrum = np.fft.rfft(rng.standard_normal(n))
    spectrum[1:] /= np.sqrt(np.arange(1, len(spectrum)))
    spectrum[0] = 0
    x = np.fft.irfft(spectrum, n)
    return x / np.sqrt((x ** 2).mean())


def test_signal(folder):
    """(signal, seconds of noise-only lead-in). Speech at LEVEL_TARGET with a quiet and a loud passage."""
    rng = np.random.default_rng(7)
    parts = []
    for voice in tts(folder):
        voice = voice * 10 ** ((C.LEVEL_TARGET - active_rms_db(voice)) / 20)
        third = len(voice) // 3
        program = np.concatenate([np.ones(third), np.full(third, 10 ** (-8 / 20)), np.full(len(voice) - 2 * third, 10 ** (6 / 20))])
        ramp = np.convolve(program, np.ones(4800) / 4800, mode="same")  # 100 ms glides between the passages
        parts += [np.zeros(RATE), voice * ramp]
    lead = 2.0
    x = np.concatenate([np.zeros(int(lead * RATE)), *parts, np.zeros(RATE)])
    x += pink(len(x), rng) * 10 ** ((C.LEVEL_TARGET - 40) / 20)
    return x, lead


def loudness(path):
    out = subprocess.run(["ffmpeg", "-hide_banner", "-nostats", "-i", str(path), "-af", "ebur128=peak=true", "-f", "null", "-"],
                         capture_output=True, text=True, errors="replace", creationflags=NO_WINDOW).stderr
    s = out[out.rfind("Summary:"):]
    g = lambda k: float(re.search(k + r":\s*(-?[\d.]+|-inf)", s).group(1).replace("-inf", "-99"))
    return g("I"), g("LRA"), g("Peak")


def measure(bench, lib, settings, src, lead):
    out = bench.work / "balance-out.wav"
    (left, _), errors, plugins, _ = bench.run(C.render(settings, lib, bench.DEVICE, bench.plugins), src, out=out)
    lufs, lra, peak = loudness(out)
    quiet = np.array(left[int(0.5 * RATE):int(lead * RATE)])
    # How hard the limiter works: the same chain without it, turned down 12 dB so nothing clips in the file.
    open_chain = C.sanitize({**settings, "limiter": {**settings["limiter"], "on": False}}, lib)
    bench.run(C.render(open_chain, lib, bench.DEVICE, bench.plugins) + "Channel: all\nPreamp: -12 dB\n", src, out=out)
    over = loudness(out)[2] + 12 - settings["limiter"]["ceiling"]
    return {"lufs": lufs, "lra": lra, "peak": peak, "pause": 20 * np.log10(np.sqrt((quiet ** 2).mean()) + 1e-12),
            "limiting": max(0.0, over), "plugins": plugins, "errors": errors}


def main():
    try:
        urllib.request.urlopen(urllib.request.Request("http://127.0.0.1:47820/api/ping", headers={"Host": "127.0.0.1:47820"}), timeout=1)
        print("Mic Control is running. Quit it from the tray icon first (it repairs config.txt while this runs).")
        return 2
    except OSError:
        pass
    lib = C.Library()
    fit, failed = "--fit" in sys.argv, []
    with Bench("balance") as bench:
        x, lead = test_signal(tempfile.mkdtemp(prefix="miccontrol-voices-", dir=bench.work))
        src = bench.work / "speech.wav"
        wav(src, [x, x])
        raw = loudness(src)
        print(f"speech in: {raw[0]:.1f} LUFS, voice at {C.LEVEL_TARGET:.0f} dBFS, room noise {C.LEVEL_TARGET - 40:.0f} dBFS; target out {TARGET_LUFS:.1f} LUFS\n")
        print(f"{'preset':18} {'LUFS':>6} {'range':>6} {'peak':>6} {'limiter':>8} {'pauses':>7}  note")
        for name, preset in C.builtin_presets(lib).items():
            m = measure(bench, lib, preset, src, lead)
            note = ", ".join(m["errors"][:1])
            if fit and preset["comp"]["on"]:
                s = preset
                for _ in range(3):  # the limiter makes it slightly non-linear: a few rounds settle it
                    makeup = round((s["comp"]["makeup"] + TARGET_LUFS - m["lufs"]) * 2) / 2
                    if makeup == s["comp"]["makeup"]:
                        break
                    s = C.sanitize({**s, "comp": {**s["comp"], "makeup": makeup}}, lib)
                    m = measure(bench, lib, s, src, lead)
                note = f"makeup {preset['comp']['makeup']:g} -> {s['comp']['makeup']:g}"
            processed = preset["comp"]["on"]
            ok = not m["errors"] and m["peak"] <= preset["limiter"]["ceiling"] + 0.1 and (not processed or abs(m["lufs"] - TARGET_LUFS) <= 1.0)
            if not ok:
                failed.append(name)
            pause = "silent" if m["pause"] < -90 else f"{m['pause']:.0f} dB"
            print(f"{name:18} {m['lufs']:6.1f} {m['lra']:6.1f} {m['peak']:6.1f} {m['limiting']:5.1f} dB {pause:>7}  {note}{'' if ok else '  <-- off target'}")
    print("\nconfig.txt restored" if bench.restored() else "\n!! config.txt was NOT restored")
    if "--check" in sys.argv and failed:
        print("off target: " + ", ".join(failed))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
