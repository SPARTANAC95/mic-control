"""Synthetic tests for Voice Lab. Never touch capture, output or live APO config."""
import array
import math
from pathlib import Path
import random
import subprocess
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import chain
import live_engine
import voice_render as vr


def tone(amp=.1, hz=240, n=19200):
    return array.array("f", (amp * math.sin(math.tau * hz * i / vr.RATE) for i in range(n)))


def flat(**overrides):
    return {"version": 2, "lowcut": {"on": False}, "limiter": {"on": False}, **overrides}


def rms(x):
    return math.sqrt(sum(v * v for v in x) / len(x))


class GainPrecisionTests(unittest.TestCase):
    def check_gain_steps(self, render):
        # At its center frequency the peaking EQ contributes exactly its
        # configured gain. Measure complete cycles after the filter settles.
        x = tone(.02, hz=4000)
        start = len(x) // 2
        reference = rms(x[start:])
        for gain, band in [(4.25, 0), (4.26, 0), (0, -2.04), (19.01, .03)]:
            with self.subTest(preamp=gain, presence=band):
                settings = flat(gain=gain, presence={"freq": 4000, "gain": band})
                pcm, warnings = render(x.tobytes(), settings, [])
                self.assertEqual(warnings, [])
                self.assertEqual(len(pcm), len(x) * x.itemsize)
                ratio = rms(array.array("f", pcm)[start:]) / reference
                self.assertAlmostEqual(20 * math.log10(ratio), gain + band, delta=.001)

    def test_voice_preview_preserves_gain_hundredths(self):
        self.check_gain_steps(vr.render)

    @unittest.skipUnless(sys.platform == "win32" and live_engine.EXE.is_file(), "Needs the offline Rust renderer")
    def test_rust_live_preserves_gain_hundredths(self):
        self.check_gain_steps(live_engine.preview)


@unittest.skipUnless(sys.platform == "win32" and chain.Library().usable("slickeq"),
                     "Needs the bundled Windows SlickEQ effect")
class WarmthTests(unittest.TestCase):
    def check_deep_stage(self, render):
        # A misconfigured Live stage still advertises Deep and zero latency
        # but passes a sine through unchanged. Measure the third harmonic in
        # the settled half of a whole-second signal, away from the startup fade.
        hz = 120
        samples = tone(10 ** (-9 / 20), hz=hz, n=vr.RATE)
        pcm, warnings = render(samples.tobytes(), flat(warmth={"on": True, "drive": 11}), [])
        self.assertFalse(warnings)
        output = array.array("f", pcm)
        self.assertEqual(len(samples), len(output))
        steady = output[vr.RATE // 2:]

        def amplitude(harmonic):
            step = math.tau * hz * harmonic / vr.RATE
            x = math.fsum(v * math.cos(step * i) for i, v in enumerate(steady))
            y = math.fsum(v * math.sin(step * i) for i, v in enumerate(steady))
            return 2 * math.hypot(x, y) / len(steady)

        fundamental = amplitude(1)
        self.assertAlmostEqual(fundamental, 10 ** (-9 / 20), delta=.025)
        ratio = amplitude(3) / fundamental
        self.assertGreater(ratio, .002, "Warmth did not add the Deep stage's harmonics")
        self.assertLess(ratio, .01)

    def test_direct_preview_warmth(self):
        self.check_deep_stage(vr.render)

    @unittest.skipUnless(live_engine.EXE.is_file(), "Needs the offline Rust renderer")
    def test_rust_preview_warmth(self):
        self.check_deep_stage(live_engine.preview)


class VoiceRenderTests(unittest.TestCase):
    def test_native_and_fallback_are_sample_identical(self):
        if not vr._native():
            self.skipTest("Optional Rust core is not available")
        rng = random.Random(81)
        data = array.array('f', (rng.uniform(-.7, .7) for _ in range(57123)))
        def session():
            samples = vr._apply_gain(data[:], 10 ** (4 / 20))
            for key, freq, q, db in (('HPQ', 80, .54, 0), ('HPQ', 85, 1.31, 0),
                                      ('LSC', 150, .6, 5), ('PK', 4100, 1.3, -3),
                                      ('HSC', 9100, .71, 2), ('LPQ', 12000, .71, 0)):
                vr._biquad(samples, key, freq, q, db)
            return samples.tobytes()
        native = session()
        with patch.object(vr, "_native", return_value=None):
            self.assertTrue(native == session(), "The accelerated preview changed PCM samples")

    def test_size_and_config_limits_before_worker(self):
        with patch.object(vr.subprocess, "run") as run:
            for raw in (b"", bytes(vr.MIN_BYTES - 4), bytes(vr.MIN_BYTES + 1), bytes(vr.MAX_BYTES + 4)):
                with self.subTest(size=len(raw)), self.assertRaises(ValueError):
                    vr.render(raw, flat(), [])
            for settings in (None, {"gain": math.inf}, {"unknown": "x" * vr.MAX_HEADER}):
                with self.assertRaises(ValueError):
                    vr.render(bytes(vr.MIN_BYTES), settings, [])
            run.assert_not_called()

    def test_unsafe_signal_rejected(self):
        for sample in (math.nan, math.inf, -math.inf, 1e30):
            samples = tone()
            samples[-1] = sample
            with self.subTest(sample=sample), self.assertRaisesRegex(ValueError, "invalid audio"):
                vr._render_pcm(samples.tobytes(), flat(), [], vr.RATE)

    def test_timeout_crash_and_truncation_are_errors_without_payloads(self):
        secret = b"private sample"
        raw = bytes(vr.MIN_BYTES)
        with patch.object(vr.subprocess, "run", side_effect=subprocess.TimeoutExpired(secret, 22)):
            with self.assertRaisesRegex(ValueError, "timed out"):
                vr.render(raw, flat(), [])
        for status, output in ((1, secret), (0, secret), (0, b"[]\n" + raw[:-4])):
            with patch.object(vr.subprocess, "run", return_value=subprocess.CompletedProcess([], status, output)) as run:
                with self.assertRaises(ValueError) as caught:
                    vr.render(raw, flat(), [])
                self.assertNotIn("private sample", str(caught.exception))
                self.assertEqual(run.call_args.kwargs["timeout"], vr.TIMEOUT)
                self.assertEqual(run.call_args.kwargs["stderr"], subprocess.DEVNULL)
                self.assertNotIn(raw, run.call_args.args[0])

    def test_invalid_worker_output_cannot_reach_player(self):
        for sample in (math.nan, math.inf, 35):
            output = tone()
            output[-1] = sample
            response = subprocess.CompletedProcess([], 0, b"[]\n" + output.tobytes())
            with patch.object(vr.subprocess, "run", return_value=response), self.assertRaisesRegex(ValueError, "unsafe"):
                vr.render(bytes(vr.MIN_BYTES), flat(), [])

    def test_bypass_mute_and_arbitrary_rack_paths(self):
        raw = tone(n=20137).tobytes()
        self.assertEqual(vr.render(raw, flat(), [])[0], raw)
        self.assertEqual(vr.render(raw, flat(gain=12, enabled=False), [])[0], raw)
        self.assertEqual(vr.render(raw, flat(mute=True), [])[0], bytes(len(raw)))
        bypassed, _ = vr.render(raw, flat(rack=[{"plugin": "../unknown.dll"}]), [])
        self.assertEqual(bypassed, raw)

    def test_crash_guard_and_original_device_rate(self):
        raw = tone().tobytes()
        settings = flat(denoise={"on": True}, gate={"on": True}, comp={"on": True}, limiter={"on": True},
                        rack=[{"plugin": "df-room", "on": True}])
        disabled = ["rnnoise", "reagate", "kotelnikov", "loudmax", "df-room"]
        output, warnings = vr.render(raw, settings, disabled)
        self.assertEqual(output, raw)
        self.assertEqual(len(warnings), 5)
        self.assertTrue(all("crash protection" in w for w in warnings))
        output, warnings = vr.render(raw, flat(denoise={"on": True}), [], rate=44100)
        self.assertEqual(output, raw)
        self.assertIn("48 kHz", warnings[0])

    def test_gain_clamping_and_unclipped_float_output(self):
        x = tone()
        y, warnings = vr.render(x.tobytes(), flat(gain=99), [])
        self.assertAlmostEqual(max(array.array("f", y)), .1 * 10 ** (24 / 20), places=5)
        self.assertIn("0 dBFS", warnings[0])

    def test_eq_matches_expected_frequency_response(self):
        # Measure after transients on complete cycles of the test frequency.
        for hz, settings, db in [
            (20, flat(lowcut={"on": True, "freq": 80}), -48.17),
            (4000, flat(lowcut={"on": True}), 0),
            (18000, flat(hicut={"on": True, "freq": 16000}), -6.76),
            (20, flat(bass={"gain": 6}), 6),
            (300, flat(mud={"gain": -4}), -4),
            (4000, flat(presence={"gain": 6}), 6),
            (7000, flat(sibilance={"gain": -6}), -6),
            (18000, flat(air={"gain": 6}), 5.92),
        ]:
            with self.subTest(hz=hz, db=db):
                x = tone(hz=hz)
                pcm, warnings = vr._render_pcm(x.tobytes(), settings, [], vr.RATE)
                self.assertEqual(warnings, [])
                ratio = rms(array.array("f", pcm)[9600:]) / rms(x[9600:])
                self.assertAlmostEqual(20 * math.log10(ratio), db, delta=.05)

    def test_non_block_aligned_lookahead_preserves_last_sample(self):
        class Delayed:
            block, ins, outs, eff = 512, 4, 2, object()
            def __init__(self, delay):
                self.latency = delay
                self.state = [0.0] * delay
            def _proc(self, effect, inputs, outputs, n):
                assert inputs[0][:n] == inputs[1][:n]
                assert not any(inputs[2][:n]) and not any(inputs[3][:n])
                self.state.extend(inputs[0][:n])
                for i in range(n):
                    outputs[0][i] = self.state[i]
                del self.state[:n]
        x = tone(n=19217)
        x[-1] = .75
        for delay in (0, 60, 184, 1074):
            with self.subTest(delay=delay):
                self.assertEqual(vr._process(Delayed(delay), x, "test"), x)


@unittest.skipUnless(sys.platform == "win32" and chain.Library().usable("rnnoise")
                     and chain.Library().has_file(chain.GATE_DLL), "Needs the local Windows VSTs")
class VoicePluginIntegrationTests(unittest.TestCase):
    def test_real_gate_opens_and_releases(self):
        quiet, voice = tone(.0001, n=12000), tone(.2, n=12000)
        raw = (quiet + voice + quiet).tobytes()
        settings = flat(gate={"on": True, "range": 60, "thresh": -35, "hold": 0, "release": 25})
        y, warnings = vr.render(raw, settings, [])
        output = array.array("f", y)
        self.assertFalse(warnings)
        self.assertLess(rms(output[:10000]), 1e-7)
        self.assertGreater(rms(output[13000:22000]), .1)
        self.assertLess(rms(output[-9000:]), 1e-7)

    def test_real_limiter_handles_above_full_scale_and_compensates_latency(self):
        settings = flat(gain=12, limiter={"on": True, "ceiling": -6})
        raw = tone(.98, hz=400, n=48000).tobytes()
        y, warnings = vr.render(raw, settings, [])
        self.assertFalse(warnings)
        self.assertAlmostEqual(max(map(abs, array.array("f", y))), 10 ** (-6 / 20), delta=.005)
        pulses = array.array("f", [0]) * 25013
        pulses[1000] = pulses[-1] = .2
        y, warnings = vr.render(pulses.tobytes(), flat(limiter={"on": True}, deesser={"on": True},
                                                        comp={"on": True}, warmth={"on": True}), [])
        self.assertFalse(warnings)
        output = array.array("f", y)
        self.assertEqual(len(output), len(pulses))
        self.assertGreater(output[1000], .1)
        self.assertGreater(output[-1], .1)

    def test_rnnoise_real_frame_alignment(self):
        rng = random.Random(42)
        x = array.array("f", (.1 * rng.uniform(-1, 1) if 100 <= i <= 1200 else 0 for i in range(19200)))
        y, warnings = vr.render(x.tobytes(), flat(denoise={"on": True, "strength": "light"}), [])
        self.assertFalse(warnings)
        z = array.array("f", y)
        self.assertGreater(max(z), 0)
        self.assertLess(rms(z), rms(x) * .5)
        offsets = range(-100, 1301)
        lag = max(offsets, key=lambda d: sum(x[i] * z[i + d] for i in range(100, 1200)))
        self.assertEqual(lag, 0)

    def test_rack_order_and_bypass(self):
        x = tone(.25, n=24581)
        lib = chain.Library()
        a = {"plugin": "tse808", "on": True}
        b = {"plugin": "loudmax", "on": True, "values": chain.limiter_values(lib, {"drive": 12, "ceiling": -3})}
        first, warnings_a = vr.render(x.tobytes(), flat(rack=[a, b]), [])
        second, warnings_b = vr.render(x.tobytes(), flat(rack=[b, a]), [])
        bypassed, _ = vr.render(x.tobytes(), flat(rack=[dict(a, on=False), dict(b, on=False)]), [])
        self.assertEqual(warnings_a + warnings_b, [])
        self.assertNotEqual(first, second)
        self.assertEqual(bypassed, x.tobytes())


def benchmark():
    """Optional end-to-end timing for a 20 s take, with worker startup included."""
    import time
    raw = tone(.12, hz=220, n=vr.RATE * 20).tobytes()
    for name, settings in chain.builtin_presets(chain.Library()).items():
        start = time.perf_counter()
        audio, warnings = vr.render(raw, settings, [])
        elapsed = time.perf_counter() - start
        assert len(audio) == len(raw) and not warnings, (name, warnings)
        print(f"{name:<18} {elapsed:.2f} s, {20 / elapsed:.1f} times real time", flush=True)


if __name__ == "__main__":
    if sys.argv[1:] == ["--benchmark"]:
        benchmark()
    else:
        unittest.main()
