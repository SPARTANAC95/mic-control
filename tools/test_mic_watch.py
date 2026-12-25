"""The voice-level watcher: arithmetic on synthetic meter readings and its engine hooks. No Windows audio."""
import math
from pathlib import Path
import random
import sys
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_engine_performance import isolated, server
import chain
import mic_watch as w

amp = lambda db: 10 ** (db / 20)


def talk(level, seconds, peak_db, room=-80.0, seed=1):
    """Speech at the meter: 1.5 s phrases with 0.5 s pauses, 12 dB of natural movement."""
    rng = random.Random(seed)
    for i in range(int(seconds / w.POLL)):
        speaking = i % 40 < 30
        level.feed(amp(peak_db - rng.random() * 12 if speaking else room + rng.random() * 3), i * w.POLL)


class Arithmetic(unittest.TestCase):
    def test_estimate_follows_the_voice_and_ignores_boost(self):
        for peak in (-15, -30, -45):
            v = w.VoiceLevel()
            talk(v, 60, peak)
            e = v.estimate()
            self.assertAlmostEqual(e["speech"], peak - 5 - w.CREST, delta=1.5)
            self.assertAlmostEqual(e["peak"], peak, delta=.5)

    def test_says_nothing_without_enough_speech(self):
        v = w.VoiceLevel()
        self.assertIsNone(v.estimate())
        talk(v, 15, -30)
        self.assertIsNone(v.estimate())
        for i in range(4000):                       # silence, room noise and nobody recording
            v.feed(amp(-80) if i % 2 else 0.0, i)
        self.assertIsNone(v.estimate())
        for bad in (math.nan, math.inf, -1.0):
            v.feed(bad)

    def test_typing_is_not_speech(self):
        v = w.VoiceLevel()
        for i in range(12000):                      # ten minutes of key presses, five a second
            v.feed(amp(-20 if i % 4 == 0 else -80), i * w.POLL)
        self.assertEqual(len(v.speech), 0)

    def test_scattered_breaths_never_add_up(self):
        v = w.VoiceLevel()
        for i in range(36000):                      # half an hour: a one second noise every 20 seconds
            v.feed(amp(-50 if i % 400 < 20 else -80), i * w.POLL)
            if i % 2000 == 0:
                self.assertIsNone(v.estimate())
        talk(v, 60, -25)
        heard = v.estimate()
        self.assertIsNotNone(heard)
        for i in range(400):
            v.feed(amp(-80), 5000 + i * w.POLL)
        self.assertEqual(v.estimate(), heard)       # a pause does not take the answer away

    def test_a_quieter_mic_is_noticed_within_a_minute_of_talking(self):
        v = w.VoiceLevel()
        talk(v, 120, -20)
        before = v.estimate()["speech"]
        talk(v, 100, -32)
        self.assertAlmostEqual(before - v.estimate()["speech"], 12, delta=1)

    def test_advice(self):
        quiet = {"speech": -46.5, "peak": -30.0}
        self.assertEqual(w.advice(quiet, 5, -22)["status"], "quiet")
        self.assertEqual(w.advice(quiet, 5, -22)["boost"], 24)
        self.assertEqual(w.advice(quiet, 15, -22)["status"], "ok")            # the user's own choice, close enough
        self.assertEqual(w.advice(quiet, 15, -22, was_quiet=True)["status"], "quiet")  # but no flicker at the edge
        self.assertEqual(w.advice({"speech": -40, "peak": -14}, 0, -22)["boost"], 8)   # headroom first
        self.assertIsNone(w.advice(None, 5, -22))
        self.assertEqual(w.advice(None, 5, -22, clipping=True)["status"], "clipping")

    def test_a_mic_too_quiet_even_for_full_boost_is_reported(self):
        # A real reading: +24 is all the app can add, and +15 used to pass as fine because only 9 dB were "left".
        a = w.advice({"speech": -52.5, "peak": -31.7}, 15, -22)
        self.assertEqual((a["status"], a["boost"], a["knob"]), ("quiet", 24, True))
        a = w.advice({"speech": -62, "peak": -45}, 24, -22)
        self.assertEqual((a["status"], a["boost"], a["short"]), ("quiet", 24, 15))
        self.assertFalse(w.advice({"speech": -30, "peak": -16}, 8, -22)["knob"])

    def test_clipping_needs_repetition_and_expires(self):
        v = w.VoiceLevel()
        for i in range(12):
            v.feed(1.0, i)
        v.floor = -80
        for i in range(20):
            v.flags.append(True)
            v.feed(1.0, 20 + i * .1)
        self.assertTrue(v.clipping(25))
        self.assertFalse(v.clipping(200))


class Explained(unittest.TestCase):
    """The history has to say why a level changed, and to admit when it can't."""
    def tell(self, *points, events=(), source="live"):
        return w.History.summary([{"t": i * 86400, "speech": s, "room": r, "gain": 5, "source": source} for i, (s, r) in enumerate(points)],
                                 [{"t": e * 86400, "text": ""} for e in events], -22)

    def test_reasons(self):
        real = self.tell((-42.2, -68.9), (-46.5, -75.9), source="auto")          # the user's own two measurements
        self.assertEqual(real["title"], "Your voice is 4 dB quieter than at the start")
        self.assertIn("turned down", real["why"])
        self.assertIn("gain knob or a changed mic format", real["why"])
        self.assertIn("likely reason", self.tell((-30, -70), (-36, -76), events=[0.5])["why"])
        self.assertIn("further from it", self.tell((-30, -70), (-38, -70.5))["why"])
        self.assertIn("turned up", self.tell((-40, -75), (-30, -65))["why"])
        self.assertIn("not enough data", self.tell((-30, None), (-38, None))["why"])
        self.assertIn("not enough data", self.tell((-30, -70), (-38, -67))["why"])  # quieter voice, louder room: unclear
        self.assertIn("steady", self.tell((-30, -70), (-32, -70))["title"])
        self.assertIn("gain knob", self.tell((-50, -80), (-51, -80))["why"])        # steady, but too low
        self.assertEqual(self.tell()["title"], "No readings yet")
        self.assertEqual(self.tell((-30, -70))["title"], "One reading so far")

    def test_file_survives_damage_limits_and_other_mics(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "voice-history.json"
            for junk in ("{broken", "[]", '{"points": [1, {"t": "x"}, {"t": NaN}], "events": []}', '{"points": 5, "events": 5}'):
                path.write_text(junk)
                self.assertEqual(w.History(path).points, [])
            h = w.History(path)
            for i in range(h.KEEP + 50):
                h.add(t=i * 3600, speech=-30, room=-70, gain=5, source="live", device="usb", channels=1)
            self.assertFalse(h.add(t=1, speech=float("nan"), room=None, gain=5, source="live", device="usb", channels=1))
            h.add(t=9e6, speech=-20, room=None, gain=0, source="auto", device="other", channels=2)
            path.write_text(h.text())
            again = w.History(path)
            self.assertLessEqual(len(again.points), h.KEEP)
            self.assertEqual([p["source"] for p in again.public("other", -22)["points"]], ["auto"])
            self.assertEqual(again.public("usb", -22)["limit"], -46)

    def test_points_are_spaced_but_a_jump_comes_sooner(self):
        h = w.History(Path("does-not-exist"))
        add = lambda t, s: h.due("usb", s, t) and h.add(t=t, speech=s, room=-70, gain=5, source="live", device="usb", channels=1)
        self.assertTrue(add(1000, -30))
        self.assertFalse(add(1300, -40))
        self.assertTrue(add(1700, -40))
        self.assertFalse(add(3000, -41))
        self.assertTrue(add(3600, -41))
        self.assertTrue(h.due("usb", -41, 10))                 # the PC clock was set back


class Thread(unittest.TestCase):
    def test_survives_device_errors_and_switches_devices(self):
        opened, closed, logged = [], [], []
        ready = threading.Event()
        target = ["a"]

        class Fake:
            def __init__(self, guid):
                opened.append(guid)
                if len(opened) == 1:
                    raise OSError("unplugged")

            def peak(self):
                if len(opened) >= 3:
                    ready.set()
                else:
                    target[0] = "b"
                return .1

            def close(self):
                closed.append(1)

        watch = w.MicWatch(lambda: target[0], logged.append, Fake)
        wait = watch.stop.wait
        watch.stop.wait = lambda t: wait(.001)
        watch.start()
        self.assertTrue(ready.wait(5))
        watch.stop.set()
        self.assertEqual(opened[:3], ["a", "a", "b"])
        self.assertEqual(len(logged), 1)            # one line, not one every five seconds


class Engine(unittest.TestCase):
    def setUp(self):
        self.app, self.inputs, _ = self.enterContext(isolated())
        self.app.snapshot()

    def hear(self, speech, peak=-30, clipping=False):
        self.app.mic_watch.read = lambda: ({"speech": speech, "peak": peak}, clipping)

    def test_ping_and_state_carry_the_advice(self):
        a = self.app
        self.assertIsNone(a.ping()["voice"])
        self.hear(-46.5)
        self.assertEqual(a.ping()["voice"]["status"], "quiet")
        self.assertEqual(a.snapshot()["voice"]["boost"], 24)
        self.assertIn("mic level: quiet", server.LOG_FILE.read_text(encoding="utf-8"))
        a.handle("/api/mixer", {"micMute": True})
        self.assertIsNone(a.ping()["voice"])
        a.handle("/api/mixer", {"micMute": False})
        a.level = {"speech": -46.5, "noise": -76, "peak": -30, "gain": 24, "when": "x"}
        self.hear(-61.5)                            # far below the known voice: somebody breathing
        self.assertIsNone(a.ping()["voice"])

    def test_notes_the_voice_only_while_it_is_heard(self):
        import json, time
        a = self.app
        a.note_voice()
        self.assertEqual(a.voice_history.points, [])
        talk(a.mic_watch._level, 60, -25)
        a.note_voice()                                         # measured, but long ago
        self.assertEqual(a.voice_history.points, [])
        a.mic_watch._level.heard_at = time.monotonic()
        a.mic_watch._level.speech[-1] = (time.monotonic(), -25)
        a.note_voice(now=5000)
        a.note_voice(now=5100)
        saved = json.loads(a.voice_history.path.read_text())["points"]
        self.assertEqual([(p["t"], p["source"], p["device"], p["channels"]) for p in saved], [(5000, "live", "usb", 2)])
        self.assertAlmostEqual(saved[0]["room"], -90, delta=4)
        self.inputs[0]["channels"] = 1
        a.refresh_devices()
        self.assertEqual(a.voice_history.public("usb", -22)["events"][0]["text"], "2 channels, 48 kHz to 1 channel, 48 kHz")

    def test_old_level_checks_are_recovered_once(self):
        import json
        folder = server.history_dir(); folder.mkdir(exist_ok=True)
        level = lambda when, speech: {"device": "usb", "level": {"speech": speech, "noise": -70, "peak": -25, "gain": 20, "when": when}}
        (folder / "settings-2026-11-20.json").write_text(json.dumps(level("2026-11-10 14:51", -42.2)))
        (folder / "settings-2026-11-21.json").write_text(json.dumps(level("2026-11-10 14:51", -42.2)))
        (folder / "settings-2026-12-20.json").write_text(json.dumps(level("2026-12-15 01:36", -46.5)))
        (folder / "settings-2026-12-21.json").write_text("{broken")
        self.app.recover_history()
        self.assertEqual([p["speech"] for p in self.app.voice_history.points], [-42.2, -46.5])
        self.app.voice_history.points.clear()
        self.app.recover_history()                             # the file exists now: never import again
        self.assertEqual(self.app.voice_history.points, [])

    def test_dismissed_until_clearly_worse(self):
        a = self.app
        self.hear(-46.5)
        self.assertFalse(a.ping()["voice"]["dismissed"])
        a.handle("/api/voice-level/dismiss", {})
        self.assertTrue(a.ping()["voice"]["dismissed"])
        self.assertEqual(server.MicControl().quiet_ok, a.quiet_ok)      # survives a restart
        self.hear(-46.5 - 5, -36)
        self.assertFalse(a.ping()["voice"]["dismissed"])

    def test_boost_is_live_and_saved_and_leaves_edits_alone(self):
        a = self.app
        a.current["bass"]["gain"] = 5                                   # an unapplied edit in Studio
        a.handle("/api/boost", {"gain": 21})
        self.assertEqual((a.current["gain"], a.applied["gain"]), (21, 21))
        self.assertEqual((a.current["bass"]["gain"], a.applied["bass"]["gain"]), (5, 0))
        self.assertIn("Preamp: 21.0 dB", a.mic_file.read_text())
        for bad in (None, "loud", True):
            with self.assertRaises(ValueError):
                a.handle("/api/boost", {"gain": bad})
        with patch.object(a, "save", side_effect=OSError("disk full")), self.assertRaises(OSError):
            a.handle("/api/boost", {"gain": 3})
        self.assertEqual((a.current["gain"], a.applied["gain"]), (21, 21))
        self.assertIn("Preamp: 21.0 dB", a.mic_file.read_text())        # Windows got the old sound back

    def test_preset_switch_never_costs_the_boost(self):
        a = self.app
        a.handle("/api/presets/save", {"name": "Low", "kind": "mic", "settings": {**a.applied, "gain": 5, "bass": {"gain": 7}, "gate": {"on": True, "thresh": -39}}})
        a.handle("/api/presets/save", {"name": "Near", "kind": "mic", "settings": {**a.applied, "gain": 14, "bass": {"gain": 2}}})
        a.handle("/api/boost", {"gain": 18})
        a.handle("/api/mixer", {"micMute": True})
        thresh = a.applied["gate"]["thresh"]
        for name, builtin, gain, bass in (("Podcast Deep", True, 18, 4), ("Low", False, 18, 7), ("Near", False, 14, 2)):
            s = a.handle("/api/presets/use", {"name": name, "builtin": builtin})
            self.assertEqual((a.applied["gain"], a.applied["bass"]["gain"]), (gain, bass), name)
            self.assertEqual(a.current, a.applied)
            self.assertTrue(a.applied["mute"])                          # a preset never unmutes
            self.assertEqual(s["voicePreset"], name)
            self.assertEqual(a.applied["gate"]["thresh"], thresh)
            a.applied["gain"] = a.current["gain"] = 18
        with self.assertRaises(ValueError):
            a.handle("/api/presets/use", {"name": "Gone", "builtin": False})
        a.current["bass"]["gain"] = -3
        with self.assertRaisesRegex(ValueError, "unsaved"):
            a.handle("/api/presets/use", {"name": "Low", "builtin": False})

    def test_format_change_is_reported_until_dismissed(self):
        a = self.app
        a.mic_watch._level.speech.extend([(0, -30.0)] * 500)
        self.assertIsNotNone(a.mic_watch.read()[0])
        self.inputs[0]["channels"] = 1
        a.refresh_devices()
        self.assertEqual(a.ping()["inputChange"], {"from": "2 channels, 48 kHz", "to": "1 channel, 48 kHz"})
        self.assertIsNone(a.mic_watch.read()[0])    # what was heard before no longer counts
        a.refresh_devices()
        self.assertIsNotNone(a.snapshot()["inputChange"])
        a.handle("/api/notice/clear", {})
        self.assertIsNone(a.snapshot()["inputChange"])

    def test_replugging_the_same_mic_is_not_a_format_change(self):
        a = self.app
        mic = self.inputs.pop()
        a.refresh_devices()
        self.inputs.append(mic)
        a.refresh_devices()
        self.assertIsNone(a.input_change)

    def test_watches_only_a_connected_mic(self):
        a = self.app
        self.assertEqual(a.watched_mic(), "usb")
        a.handle("/api/detach", {})
        self.assertIsNone(a.watched_mic())


if __name__ == "__main__":
    unittest.main()
