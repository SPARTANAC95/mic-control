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

    @staticmethod
    def capture(config, channels, rate=48000):
        """Resolve the APO branches, using center for mono and L/R for stereo."""
        positions = ("C",) if channels == 1 else ("L", "R")
        variables = {"inputChannelCount": channels, "sampleRate": rate}
        stack = [True]
        selected = positions
        active = []
        for line in config.splitlines():
            if line.startswith("If: "):
                _, key, op, number = line.split()
                result = {"==": variables[key] == int(number), ">": variables[key] > int(number)}[op]
                stack.append(result)
            elif line == "Else:":
                stack[-1] = not stack[-1]
            elif line == "EndIf:":
                stack.pop()
            elif all(stack):
                if line.startswith("Channel: "):
                    label = line.split()[1]
                    selected = (positions if label == "all" else
                                (positions[int(label)-1],) if label.isdigit() else (label,))
                    assert set(selected) <= set(positions), (selected, channels)
                if channels == 1 and line.startswith("Copy:"):
                    assert line == "Copy: 1=0.0", line
                active.append((selected, line))
        assert stack == [True]
        return active

    def test_mono_focusrite_monitor_uses_the_actual_input(self):
        e = self.e
        self.devices[0]["channels"] = 1
        e.snapshot(refresh=True)
        self.toggle(True)
        e.handle("/api/mixer", {"guitarOn": True, "guitarMute": True})
        saved = e.mic_file.read_text()
        for model, dll in (("df3", chain.SMART_DLL), ("rnnoise", e.lib.plugins["rnnoise"]["file"]), ("off", None)):
            e.lib.files.add(e.lib.plugins["rnnoise"]["file"])
            draft = copy.deepcopy(e.current)
            draft["denoise"].update(on=model != "off", model=model if model != "off" else "df3")
            draft["gain"] = -9
            e.handle("/api/preview", {"settings": draft})
            active = self.capture(e.mic_file.read_text(), 1)
            self.assertIn((("C",), "Preamp: -9.0 dB"), active)
            for name in (chain.SMART_DLL, e.lib.plugins["rnnoise"]["file"]):
                self.assertEqual([pos for pos, line in active if name in line], [("C",)] if name == dll else [])
        e.handle("/api/revert", {})
        self.assertEqual(saved, e.mic_file.read_text())
        for muted in (True, False):
            e.handle("/api/mixer", {"micMute": muted})
            mono = self.capture(e.mic_file.read_text(), 1)
            self.assertEqual(mono[-1][1] == "Copy: 1=0.0", muted)

    def test_channel_routing_survives_format_changes_and_bypass(self):
        lib = self.e.lib
        lib.direct_smart = True
        lib.files.add(lib.plugins["loudmax"]["file"])
        for route in ("in1", "in2", "mix", "stereo", "guitar"):
            for mute in (True, False):
                for bypass in (True, False):
                    for guitar_mute in (True, False):
                        s = copy.deepcopy(self.profile)
                        s.update(route=route, mute=mute)
                        s["guitar"].update(on=route == "guitar", mute=guitar_mute)
                        text = chain.render(s, lib, "test", "plugins", bypass)
                        for n in (1, 2):
                            with self.subTest(route=route, mute=mute, bypass=bypass, guitar=guitar_mute, channels=n):
                                active = self.capture(text, n)
                                pos = ("C",) if n == 1 else (("L", "R") if route == "stereo" else ("L",))
                                for file in (chain.SMART_DLL, lib.plugins["loudmax"]["file"]):
                                    self.assertEqual([ch for ch, line in active if file in line], [] if bypass else [pos])
                                self.assertFalse(any(chain.SMART_DLL in line for _, line in self.capture(text, n, 44100)))
                                if n == 1:
                                    self.assertEqual(active[-1][1] == "Copy: 1=0.0", mute or route == "in2")
                                elif route != "stereo":
                                    self.assertEqual(active[-1][1], "Copy: R=L")
                                    if route == "guitar" and not guitar_mute:
                                        gain = 0 if mute else 1
                                        self.assertTrue(any(f"Copy: L={gain:.4f}*L+" in line for _,line in active))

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
