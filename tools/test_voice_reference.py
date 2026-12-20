"""Optional personal regression. No hardware, service, network or mutable app settings.

Enroll one dry 48 kHz take and a frozen Podcast Deep mix locally. The approved
render is used for waveform comparison. Neither voice nor settings enter Git.
"""
from array import array
import argparse
import json
import math
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
from compare_engines import dry_take, live_engine as live, chain

REFERENCE = ROOT / ".voice-reference"
WINDOW = 2400  # 50 ms
FLOOR = 10 ** (-50 / 10)


def render(dry, profile, gated=True):
    settings = dict(profile, gate=dict(profile["gate"], on=gated))
    output, warnings = live.preview(dry, settings, [], smart=True)
    if warnings or len(output) != len(dry):
        raise ValueError("Unexpected warnings or incomplete voice render.")
    return array("f", output)


def power(x):
    return math.fsum(v*v for v in x) / len(x)


def check_signal(x):
    if not x or not all(math.isfinite(v) for v in x) or max(map(abs, x)) >= 1:
        raise ValueError("Missing, clipped or non-finite audio.")
    if power(x) < FLOOR:
        raise ValueError("The recording needs clear speech.")


def loss(reference, candidate):
    """Measure extra attenuation of audible sections and waveform error."""
    check_signal(reference)
    check_signal(candidate)
    if len(reference) != len(candidate):
        raise ValueError("Render length changed.")
    worst = 0.
    count = lost = 0
    for i in range(0, len(reference) - WINDOW + 1, WINDOW):
        level = power(reference[i:i+WINDOW])
        if level >= FLOOR:
            count += 1
            diff = 10 * math.log10(level / max(power(candidate[i:i+WINDOW]), 1e-15))
            worst = max(worst, diff)
            lost += diff > 6
    if not count:
        raise ValueError("No qualifying speech windows.")
    error = math.fsum((a-b)**2 for a, b in zip(reference, candidate)) / len(candidate)
    return count, lost, worst, 10 * math.log10(max(error / power(reference), 1e-15))


def enroll(wav, settings):
    if REFERENCE.exists():
        raise FileExistsError("Reference already enrolled. Move it aside to explicitly replace it.")
    dry = dry_take(wav)
    doc = json.loads(settings.read_bytes())
    if doc.get("crashGuard"):
        raise ValueError("Resolve paused plugins before enrolling a reference.")
    profile = chain.sanitize(doc["applied"], chain.Library())
    if not (profile["enabled"] and profile["gate"]["on"] and profile["denoise"]["on"]
            and profile["denoise"]["model"] == "df3" and doc.get("live", {}).get("smartGate")):
        raise ValueError("Choose DeepFilterNet3 with effects, noise gate and Smart gate enabled.")
    approved = render(dry, profile)
    check_signal(approved)
    # Publish the three private files together, never replace a known-good take.
    (ROOT / "output").mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=ROOT / "output") as stage:
        folder = Path(stage) / "voice"
        folder.mkdir()
        (folder / "input.f32").write_bytes(dry)
        (folder / "approved.f32").write_bytes(approved.tobytes())
        (folder / "mix.json").write_text(json.dumps(profile), encoding="utf8")
        folder.rename(REFERENCE)


class ReferenceMetrics(unittest.TestCase):
    def test_cut_word_clipping_invalid_samples_and_tone_change(self):
        a = array("f", [.1, -.1] * WINDOW)
        b = array("f", [0.] * WINDOW) + a[WINDOW:]
        self.assertEqual(loss(a, b)[:2], (2, 1))
        self.assertGreater(loss(a, array("f", (-v for v in a)))[3], 0)
        self.assertLess(loss(a, a)[3], -100)
        for bad in [1., -1., float("nan"), float("inf")]:
            with self.assertRaises(ValueError):
                check_signal(array("f", [.1, bad]))


class ReferenceVoice(unittest.TestCase):
    def test_direct_smart_gate_preserves_speech(self):
        if not REFERENCE.is_dir():
            self.skipTest("No personal speech sample enrolled on this PC")
        if not (ROOT / "plugins" / chain.SMART_DLL).is_file():
            self.skipTest("Build the direct Smart Gate VST first")
        import voice_render
        dry = (REFERENCE / "input.f32").read_bytes()
        profile = json.loads((REFERENCE / "mix.json").read_bytes())
        approved = array("f", (REFERENCE / "approved.f32").read_bytes())
        for db in (0, -12):
            with self.subTest(input_db=db):
                data = dry if db == 0 else array("f", (v*10**(db/20) for v in array("f", dry))).tobytes()
                baseline = dict(profile, gate=dict(profile["gate"], on=False))
                ungated, notices = voice_render.render(data, baseline, [])
                self.assertFalse(notices)
                audio, notices = voice_render.render(data, profile, [], direct_smart=True)
                self.assertFalse(notices)
                audio = array("f", audio)
                count, lost, worst, _ = loss(array("f", ungated), audio)
                self.assertGreater(count, 10)
                self.assertEqual(lost, 0, f"{lost}/{count} speech windows attenuated, worst {worst:.1f} dB")
                if db == 0:
                    _, missing, _, error = loss(approved, audio)
                    self.assertEqual(missing, 0)
                    self.assertLess(error, -35., f"Direct voice changed. Relative error {error:.1f} dB")

    def test_voice_at_normal_and_lower_level(self):
        if not REFERENCE.is_dir():
            self.skipTest("No personal speech sample enrolled on this PC")
        dry = (REFERENCE / "input.f32").read_bytes()
        approved = array("f", (REFERENCE / "approved.f32").read_bytes())
        profile = json.loads((REFERENCE / "mix.json").read_bytes())
        for db in (0, -6):
            with self.subTest(input_db=db):
                data = dry if db == 0 else array("f", (v*10**(-6/20) for v in array("f", dry))).tobytes()
                audio = render(data, profile)
                control = render(data, profile, gated=False)
                count, lost, worst, _ = loss(control, audio)
                self.assertGreater(count, 10)
                self.assertEqual(lost, 0, f"{lost}/{count} sections down over 6 dB, worst {worst:.1f} dB")
                if db == 0:
                    _, missing, _, error = loss(approved, audio)
                    self.assertEqual(missing, 0)
                    self.assertLess(error, -35., f"Waveform changed. Relative error {error:.1f} dB")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--enroll", nargs=2, type=Path)
    parser.add_argument("--candidate", type=Path)
    args, extra = parser.parse_known_args()
    if args.candidate:
        live.EXE = args.candidate.resolve(strict=True)
    if args.enroll:
        enroll(*args.enroll)
    unittest.main(argv=[sys.argv[0], *extra])
