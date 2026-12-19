"""Offline checks for the selected suppressor and both local audio routes."""
from array import array
import math
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import chain
import live_engine as live
import voice_render


class DeepFilterTests(unittest.TestCase):
    def setUp(self):
        self.lib = chain.Library()
        self.podcast = chain.builtin_presets(self.lib)["Podcast Deep"]

    def test_default_and_saved_sounds(self):
        self.assertEqual(chain.sanitize({}, self.lib)["denoise"]["model"], "df3")
        self.assertTrue(self.podcast["denoise"]["on"])
        self.assertEqual(self.podcast["denoise"]["model"], "df3")
        self.assertEqual(chain.sanitize(self.podcast, self.lib), self.podcast)
        legacy = {"denoise": {"on": True, "strength": "light"}}
        self.assertEqual(chain.sanitize(legacy, self.lib)["denoise"]["model"], "rnnoise")

    def test_one_suppressor_in_both_graphs(self):
        self.lib.files = {p["file"] for p in self.lib.plugins.values()} | {chain.GATE_DLL}
        apo = chain.render(self.podcast, self.lib, "test", live.ROOT / "plugins")
        self.assertEqual(apo.count("MicDeepFilter3.dll"), 1)
        self.assertNotIn(self.lib.plugins["rnnoise"]["file"], apo)
        for adaptive in (False, True):
            graph = live.graph(self.podcast, self.lib, adaptive=adaptive, focus=adaptive)
            self.assertEqual(graph["stages"].count({"kind": "deepfilter"}), 1)
            self.assertNotIn(self.lib.plugins["rnnoise"]["file"], str(graph))
            if adaptive:
                self.assertIn({"kind": "cleanup", "params": None}, graph["stages"])

    def test_paused_and_bypass(self):
        self.lib.disabled.add("df3")
        with self.assertRaisesRegex(ValueError, "paused"):
            live.graph(self.podcast, self.lib)
        self.assertEqual(live.graph(dict(self.podcast, enabled=False), self.lib)["stages"], [])

    def test_native_and_plugin_match_with_partial_last_frame(self):
        if not (sys.platform == "win32" and live.EXE.is_file() and self.lib.usable("df3")):
            self.skipTest("Needs the Windows native build and the bundled DeepFilterNet3 VST")
        settings = chain.sanitize({"denoise": self.podcast["denoise"], "lowcut": {"on": False},
                                   "limiter": {"on": False}}, self.lib)
        samples = array("f", (0.13 * math.sin(i * .04) + .05 * math.cos(i * .074)
                              for i in range(24000 + 127)))
        audio = samples.tobytes()
        native, notes = live.preview(audio, settings, [])
        self.assertFalse(notes)
        plugin, notes = voice_render.render(audio, settings, [])
        self.assertFalse(notes)
        self.assertEqual(len(native), len(audio))
        self.assertEqual(len(plugin), len(audio))
        a, b = array("f", native), array("f", plugin)
        self.assertGreater(max(map(abs, a)), 1e-5)
        self.assertNotEqual(native, audio)
        self.assertTrue(all(abs(x - y) < 1e-5 for x, y in zip(a, b)))


if __name__ == "__main__":
    unittest.main()
