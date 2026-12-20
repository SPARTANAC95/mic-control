"""Measure Adaptive on an enrolled dry take. No device opens or audio exports.

Usage: python tools/compare_protection.py [--baseline path/to/older/MicLive.exe]
Each executable must be under the corresponding project's native/bin directory.
"""
import argparse
from array import array
import json
import math
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import live_engine as live

RATE = 48000
WINDOW = RATE // 20
PATTERNS = {
    "bipolar": [.14, -.08, .07, -.05, .045, -.032, .023, -.016, .009, -.004],
    **{name: [.14 * math.exp(-i / decay) * math.cos(math.tau * hz * i / RATE) for i in range(120)]
       for name, decay, hz in (("fast", 4, 8000), ("slow", 11, 6700), ("rattle", 28, 5200))}
}


def energy(samples):
    return math.fsum(x * x for x in samples)


def positions(samples):
    # Place the same ten perturbations across audible windows of every run.
    voiced = [i for i in range(0, len(samples) - WINDOW + 1, WINDOW)
              if energy(samples[i:i+WINDOW]) / WINDOW > 1e-6]
    if len(voiced) < 10:
        raise ValueError("This take needs more audible speech.")
    return [voiced[int((n+.5)*len(voiced)/10)] + WINDOW//2 for n in range(10)]


def run(executable, reference):
    profile = json.loads((reference / "mix.json").read_bytes())
    samples = array("f", (reference / "input.f32").read_bytes())
    if not profile["denoise"]["on"] or profile["denoise"]["model"] != "df3" or not profile["gate"]["on"]:
        raise ValueError("Enroll a take with DeepFilterNet3 and the gate enabled first.")

    def render(data, adaptive=True, gate=True):
        cfg = dict(profile, gate=dict(profile["gate"], on=gate))
        output, warnings = live.preview(data.tobytes(), cfg, [], smart=True, adaptive=adaptive)
        if warnings or len(output) != 4*len(data):
            raise ValueError("Incomplete test render.")
        return array("f", output)

    previous = live.EXE
    try:
        live.EXE = executable.resolve(strict=True)
        answer = {"standardIdentical": render(samples, False).tobytes() == (reference / "approved.f32").read_bytes()}
        clean = render(samples)
        places = positions(clean)
        for gain in (-15, -18):
            soft = array("f", (x * 10**(gain/20) for x in samples))
            control, gated = render(soft, gate=False), render(soft)
            losses = []
            for i in range(0, len(control) - WINDOW + 1, WINDOW):
                e = energy(control[i:i+WINDOW])
                if e / WINDOW > 10**(-65/10):
                    losses.append(10 * math.log10(e / max(energy(gated[i:i+WINDOW]), 1e-15)))
            answer[f"input{gain}dB"] = {"audibleWindows": len(losses),
                                        "lostOver6dB": sum(loss > 6 for loss in losses)}
        residuals = {}
        for name, impulse in PATTERNS.items():
            changed = samples[:]
            for n, start in enumerate(places):
                for i, value in enumerate(impulse):
                    changed[start+i] += (-1)**n * value
            noisy = render(changed)
            error = energy(a-b for a,b in zip(noisy, clean, strict=True))
            residuals[name] = round(10 * math.log10(max(error/energy(clean), 1e-15)), 2)
        answer["syntheticClickResidualDb"] = residuals
        return answer
    finally:
        live.EXE = previous


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--baseline", type=Path)
    p.add_argument("--candidate", type=Path, default=live.EXE)
    args = p.parse_args()
    ref = ROOT / ".voice-reference"
    result = {"candidate": run(args.candidate, ref)}
    if args.baseline:
        result["baseline"] = run(args.baseline, ref)
    print(json.dumps(result, indent=2))
