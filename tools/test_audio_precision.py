"""Offline delay and peak checks. No microphone, playback device or Windows configuration."""
from array import array
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import chain
import live_engine as live


def slick(quality):
    return {"plugin": "slickeq", "values": {"Quality": quality}}


def voice(*rack, deep=True):
    return {"version": 2, "denoise": {"on": deep, "model": "df3"},
            "comp": {"on": True}, "deesser": {"on": True}, "limiter": {"on": True},
            "rack": list(rack)}


class PreviewPeaks(unittest.TestCase):
    def test_full_scale_notice_is_independent_of_sign_and_duration(self):
        for peak, warn in ((0., False), (-0., False), (10 ** (-.1 / 20), False),
                           (-.99999, False), (1., True), (-1., True)):
            pcm = bytes(19199 * 4) + array("f", [peak]).tobytes()
            result = subprocess.CompletedProcess([], 0, pcm)
            with self.subTest(peak=peak), patch.object(live.subprocess, "run", return_value=result):
                rendered, notes = live.preview(pcm, {"enabled": False}, [])
                self.assertEqual(rendered, pcm)
                self.assertEqual(bool(notes), warn)
                if warn:
                    self.assertIn("0 dBFS", notes[0])

    @unittest.skipUnless(sys.platform == "win32" and live.EXE.is_file(), "Needs the offline Rust renderer")
    def test_real_worker_reports_clipped_last_sample_beyond_twenty_seconds(self):
        pcm = bytes(48000 * 20 * 4) + array("f", [-.8]).tobytes()
        settings = {"gain": 6, "limiter": {"on": False}, "lowcut": {"on": False}}
        output, notes = live.preview(pcm, settings, [])
        self.assertEqual(len(output), len(pcm))
        self.assertEqual(memoryview(output).cast("f")[-1], -1.)
        self.assertIn("0 dBFS", notes[0])


class DelayTests(unittest.TestCase):
    def setUp(self):
        self.lib = chain.Library()
        self.lib.files = {p["file"] for p in self.lib.plugins.values()}

    def test_reported_delay_at_supported_device_rates(self):
        # VST initialDelay after configuring the bundled DLLs. These are buffer
        # sizes, not the group delay of the filters or a hardware measurement.
        for rate, comp, nova, full, eco, isp, pitch in (
                (32000, 184, 184, 183, 16, 46, 1074),
                (44100, 184, 184, 183, 16, 61, 1074),
                (48000, 184, 184, 183, 16, 66, 1074),
                (64000, 184, 25, 171, 8, 86, 2148),
                (88200, 8, 25, 171, 8, 116, 2148),
                (96000, 8, 25, 171, 8, 126, 2148),
                (176400, 8, 0, 0, 0, 226, 4296),
                (192000, 8, 0, 0, 0, 246, 4296)):
            with self.subTest(rate=rate):
                delay = self.lib.latency_frames
                self.assertEqual(delay("kotelnikov", rate), comp)
                self.assertEqual(delay("nova", rate), nova)
                self.assertEqual(delay("slickeq", rate, {"Quality": 0}), full)
                self.assertEqual(delay("slickeq", rate, {"Quality": .5}), eco)
                self.assertEqual(delay("slickeq", rate, {"Quality": 1}), 0)
                self.assertEqual(delay("graillon", rate), pitch)
                self.assertEqual(delay("loudmax", rate), isp)
                self.assertEqual(delay("loudmax", rate, {}), isp - 6)
                self.assertEqual(chain.sound_latency_ms(self.lib, "voice", rate),
                                 round((2 * comp + isp) * 1000 / rate, 1))

    def test_both_racks_use_actual_normalized_positions_and_round_only_once(self):
        slots = [slick(.249999), slick(.25), slick(.749999), slick(.75),
                 {"plugin": "loudmax", "values": {"ISP Detection": .5}},
                 {"plugin": "loudmax", "values": {"ISP Detection": .500001}}]
        s = chain.sanitize({"version": 2, "route": "guitar", "rack": slots,
                            "guitar": {"rack": slots}}, self.lib)
        for rate, rack, fixed in ((48000, 183 + 16 + 16 + 60 + 66, 66),
                                  (96000, 171 + 8 + 8 + 120 + 126, 126)):
            with self.subTest(rate=rate):
                self.assertEqual(chain.rack_latency_frames(s["rack"], self.lib, rate), rack)
                expected = round((rack + fixed) * 1000 / rate, 1)
                self.assertEqual(chain.chain_latency_ms(s, self.lib, rate), expected)
                self.assertEqual(chain.guitar_latency_ms(s, self.lib, rate), expected)

    def test_catalog_defaults_differ_from_fixed_stages(self):
        catalog = self.lib.public()
        self.assertEqual(catalog["slickeq"]["latency"], 0)
        self.assertEqual(catalog["loudmax"]["latency"], 60)
        self.assertEqual(catalog["rnnoise"]["latency"], 960)
        self.assertFalse(self.lib.hosts)
        s = chain.sanitize(voice(), self.lib)
        self.assertEqual(chain.chain_latency_ms(s, self.lib), round((1920 + 184 + 184 + 66) / 48, 1))
        self.assertEqual(chain.chain_latency_ms(s, self.lib, 96000), round((25 + 8 + 126) / 96, 1))

    def test_delay_details_follow_parallel_paths_plugin_modes_and_the_crash_guard(self):
        s = chain.sanitize(dict(voice(slick(.15), slick(.5), slick(.9)), route="guitar",
                                guitar={"rack": [slick(.5)]}), self.lib)
        for rate in (32000, 44100, 48000, 96000, 192000):
            for guitar, expected in [(False, chain.chain_latency_ms), (True, chain.guitar_latency_ms)]:
                result = chain.delay_breakdown(s, self.lib, rate, guitar=guitar)
                self.assertEqual(round(result["frames"] * 1000 / rate, 1), expected(s, self.lib, rate))
                self.assertTrue(all(row["frames"] > 0 for row in result["stages"]))
                if rate == 48000:
                    self.assertEqual([row["frames"] for row in result["stages"]],
                                     [16, 66] if guitar else [1920, 184, 184, 183, 16, 66])
        self.lib.disabled.add("nova")
        s["rack"][1]["on"] = False
        self.assertEqual([row["frames"] for row in chain.delay_breakdown(s, self.lib, 48000)["stages"]],
                         [1920, 184, 183, 66])
        self.assertFalse(self.lib.hosts)

    def test_native_budget_uses_exact_hops_even_without_direct_dll(self):
        self.lib.files.remove(self.lib.plugins["df3"]["file"])
        self.assertEqual(live.LATENCY, 39.375)
        for quality in (.25, .72):
            # 1440 + 184 + 184 + 16 + 66 fits Standard exactly. Adaptive
            # needs another 16, so the same rack must fail before handoff.
            live.graph(voice(slick(quality)), self.lib)
            with self.assertRaisesRegex(ValueError, "delay budget"):
                live.graph(voice(slick(quality)), self.lib, adaptive=True)
        live.graph(voice(slick(.75)), self.lib, adaptive=True)
        self.lib.disabled.add("df3")
        with self.assertRaisesRegex(ValueError, "crash protection"):
            live.graph(voice(), self.lib)

    def test_one_frame_over_budget_is_caught_before_handoff(self):
        # 16 + 184 + 184 + 184 + 183 + 1074 + 66 = 1891.
        s = voice({"plugin": "nova"}, slick(0), {"plugin": "graillon"}, deep=False)
        live.graph(s, self.lib)
        with self.assertRaisesRegex(ValueError, "delay budget"):
            live.graph(s, self.lib, adaptive=True)
        s["rack"][1] = slick(.25)
        live.graph(s, self.lib, adaptive=True)

    @unittest.skipUnless(sys.platform == "win32" and live.EXE.is_file(), "Needs the offline Rust renderer")
    def test_guard_matches_native_boundary_in_both_directions(self):
        lib = chain.Library()
        if not all(lib.usable(pid) for pid in ("nova", "kotelnikov", "slickeq", "loudmax")):
            self.skipTest("Needs the supported local VSTs")
        for quality, adaptive, fits in ((.25, False, True), (.72, True, False), (.75, True, True)):
            with self.subTest(quality=quality, adaptive=adaptive):
                s = voice(slick(quality))
                if fits:
                    graph = live.graph(s, lib, adaptive=adaptive)
                else:
                    with self.assertRaisesRegex(ValueError, "delay budget"):
                        live.graph(s, lib, adaptive=adaptive)
                    # Independently verify the worker rejects this graph.
                    with patch.object(live, "ALIGN_FRAMES", 10000):
                        graph = live.graph(s, lib, adaptive=adaptive)
                raw = bytes(19217 * 4)
                proc = subprocess.run([str(live.EXE), "--render"], input=live.encode(graph) + raw,
                                      capture_output=True, cwd=live.ROOT, creationflags=live.HIDDEN, timeout=22)
                if fits:
                    self.assertEqual(proc.returncode, 0, proc.stderr)
                    self.assertEqual(len(proc.stdout), len(raw))
                else:
                    self.assertNotEqual(proc.returncode, 0)
                    self.assertIn(b"delay budget", proc.stderr)


if __name__ == "__main__":
    unittest.main()
