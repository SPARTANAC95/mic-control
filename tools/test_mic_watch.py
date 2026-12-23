"""The voice-level watcher: arithmetic on synthetic meter readings and its engine hooks. No Windows audio."""
import math
from pathlib import Path
import random
import sys
import threading
import unittest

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
