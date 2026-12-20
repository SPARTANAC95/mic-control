"""Direct microphone, saved preferences and actual mono VST. No system audio."""
from array import array
import copy
import json
import math
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_engine_performance import isolated, server
import chain
import voice_render


class DirectGateTests(unittest.TestCase):
    def setUp(self):
        self.e, self.devices, _ = self.enterContext(isolated())
        e = self.e
        e.lib.files = {"MicDeepFilter3.dll", chain.SMART_DLL, chain.GATE_DLL}
        e.lib.smart_installed = True
        profile = chain.builtin_presets(e.lib)["Podcast Deep"]
        e.current = copy.deepcopy(profile)
        e.applied = copy.deepcopy(profile)
        e.write_mic(now=True)
        e.snapshot()
        self.profile = profile
        self.original = e.mic_file.read_text()

    def toggle(self, value):
        return self.e.handle("/api/direct-gate", {"on": value})

    def test_migration_is_once_and_explicit_off_survives(self):
        for prior in ("smartGate", "adaptive"):
            server.STATE_FILE.write_text(json.dumps({"live": {prior: True}, "applied": self.profile}))
            app = server.MicControl()
            self.assertTrue(app.lib.direct_smart)
            app.lib.direct_smart = False
            app.save()
            app = server.MicControl()
            self.assertFalse(app.lib.direct_smart)
            self.assertTrue(app.live.settings()[prior])
            self.assertEqual(app.applied, self.profile)

    def test_one_gate_rate_fallback_and_revert(self):
        e = self.e
        original_latency = e.snapshot()["latency"]
        self.assertIn("MicDeepFilter3.dll", self.original)
        state = self.toggle(True)
        self.assertTrue(state["apo"]["smartActive"])
        self.assertEqual(state["latency"], original_latency)
        self.assertFalse(e.live.active or e.live.smart or e.live.adaptive or e.detached)
        text = e.mic_file.read_text()
        first, fallback = text.split("Else:")
        self.assertIn("If: sampleRate == 48000", first)
        self.assertEqual(first.count(chain.SMART_DLL), 1)
        self.assertNotIn("MicDeepFilter3.dll", text)
        self.assertNotIn(chain.GATE_DLL, first)
        self.assertIn(chain.GATE_DLL, fallback.split("EndIf:")[0])
        self.assertIn('"Thresh" 0.5000000', first)
        self.assertEqual(e.current, self.profile)
        self.assertEqual(json.loads(server.STATE_FILE.read_text())["applied"], self.profile)
        self.devices[0]["rate"] = 44100
        self.assertFalse(e.snapshot(refresh=True)["apo"]["smartActive"])
        self.devices[0]["rate"] = 48000
        e.snapshot(refresh=True)
        self.assertFalse(self.toggle(False)["apo"]["smartActive"])
        self.assertEqual(e.mic_file.read_text(), self.original)

    def test_never_double_gate_or_change_guitar(self):
        lib = self.e.lib
        lib.direct_smart = True
        s = copy.deepcopy(self.profile)
        s["route"] = "guitar"
        s["guitar"].update(on=True, mute=False)
        text = chain.render(s, lib, "test", "plugins")
        self.assertNotIn(chain.SMART_DLL, text.split("Channel: R")[1])
        self.assertIn(chain.GATE_DLL, text.split("Channel: R")[1])
        self.assertNotIn(chain.SMART_DLL, chain.render(s, lib, "test", "plugins", True))
        for change in ({"gate": {"on": False}}, {"denoise": {"on": False}},
                       {"denoise": {"on": True, "model": "rnnoise", "strength": "light"}}, {"enabled": False}):
            self.assertNotIn(chain.SMART_DLL, chain.render(dict(s, **change), lib, "test", "plugins"))

    def test_crash_or_missing_combined_plugin_keeps_original_chain(self):
        e = self.e
        self.toggle(True)
        e.lib.smart_installed = False
        e.write_mic(now=True)
        self.assertEqual(e.mic_file.read_text(), self.original)
        e.lib.smart_installed = True
        e.write_mic(now=True)
        e.check_crashes([(12345, chain.SMART_DLL)])
        self.assertIn("smartgate", e.lib.disabled)
        self.assertEqual(e.mic_file.read_text(), self.original)
        self.assertFalse(e.snapshot()["apo"]["smartActive"])
        self.assertTrue(e.snapshot()["apo"]["smartGate"])
        e.handle("/api/crash-guard/clear", {"id": "smartgate"})
        self.assertTrue(e.snapshot()["apo"]["smartActive"])
        e.lib.disabled.add("df3")
        self.assertNotIn(chain.SMART_DLL, chain.render(e.current, e.lib, "test", "plugins"))

    def test_reject_changes_and_rollback_without_changing_sound(self):
        e = self.e
        for value in (1, "true", {}, None):
            with self.assertRaises(ValueError):
                self.toggle(value)
        with patch.object(e, "save", side_effect=OSError("disk full")), self.assertRaises(OSError):
            self.toggle(True)
        self.assertFalse(e.lib.direct_smart)
        self.assertEqual(e.mic_file.read_text(), self.original)
        e.current["gain"] += 1
        with self.assertRaises(ValueError):
            self.toggle(True)
        e.current = copy.deepcopy(e.applied)
        e.handle("/api/detach", {})
        with self.assertRaises(ValueError):
            self.toggle(True)
        self.assertFalse(e.live.active or e.lib.direct_smart)


class DirectVstTests(unittest.TestCase):
    @unittest.skipUnless(sys.platform == "win32" and (server.APP_DIR / "plugins" / chain.SMART_DLL).is_file(),
                         "Needs the direct Windows VST")
    def test_real_plugin_parameter_names_delay_and_range(self):
        from vsthost import Plugin
        path = server.APP_DIR / "plugins" / chain.SMART_DLL
        # DF3 removes a faint constant tone before the gate. Keep that case
        # and use a louder onset that actually reaches the threshold detector.
        def tone(level):
            return array("f", (level * math.sin(i * 0.04) for i in range(48000 + 131)))

        def apply(threshold, size):
            plugin = Plugin(str(path), block=size)
            try:
                self.assertEqual((plugin.n, plugin.ins, plugin.outs, plugin.latency), (5, 1, 1, 1920))
                controls = chain.smart_gate_params(dict(thresh=threshold, range=60, attack=1, hold=100, release=200))
                for name, value in controls.items():
                    i = plugin.index(name)
                    plugin.set(i, value)
                    self.assertAlmostEqual(plugin.get(i), value, places=6)
                return voice_render._process(plugin, x, "smartgate")
            finally:
                plugin.call(72)
                plugin.call(12, value=0)
                plugin.call(1)

        x = tone(0.005)
        self.assertEqual(max(map(abs, apply(-80, 480))), 0.0)
        x = tone(0.045)
        opened = apply(-80, 480)
        self.assertEqual(opened, apply(-80, 127))
        self.assertGreater(max(map(abs, opened)), 0.0001)
        self.assertEqual(max(map(abs, apply(-10, 512))), 0.0)


if __name__ == "__main__":
    unittest.main()
