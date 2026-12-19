"""Offline comparison utilities. No real audio endpoints or plugin loads."""
from array import array
import json
from pathlib import Path
import struct
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import compare_engines as cmp


def wav_chunks(fmt, data, extra=b""):
    body = b"WAVE" + extra + b"fmt " + struct.pack("<IHHIIHH", 16, *fmt)
    body += b"data" + struct.pack("<I", len(data)) + data
    return b"RIFF" + struct.pack("<I", len(body)) + body


class OfflineChecks(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.wav = self.root / "audio.wav"
        self.samples = array("f", [.125, -.125] * 9600).tobytes()
        self.fmt = (3, 1, 48000, 192000, 4, 32)

    def test_pcm_and_float_are_level_matched_without_reprocessing(self):
        self.wav.write_bytes(wav_chunks(self.fmt, self.samples, b"JUNK\x01\0\0\0X\0"))
        self.assertEqual(cmp.dry_take(self.wav), self.samples)
        pcm = array("h", [4096, -4096] * 9600).tobytes()
        self.wav.write_bytes(wav_chunks((1, 1, 48000, 96000, 2, 16), pcm))
        self.assertEqual(cmp.dry_take(self.wav), self.samples)

    def test_truncated_short_nonfinite_and_multichannel_inputs_fail(self):
        for blob in (b"", wav_chunks(self.fmt, self.samples)[:-2], wav_chunks(self.fmt, b"\0" * 32),
                     wav_chunks(self.fmt, self.samples[:-4] + struct.pack("<f", float("nan"))),
                     wav_chunks((3, 2, 48000, 384000, 8, 32), self.samples)):
            self.wav.write_bytes(blob)
            with self.assertRaises(ValueError):
                cmp.dry_take(self.wav)

    def test_shift_is_reported_and_residual_stays_unaligned(self):
        a = array("f", [0.]) * 19200
        a[8000] = 1.
        b = array("f", [0.]) * 19200
        b[8047] = 1.
        report = cmp.difference(a.tobytes(), b.tobytes())
        self.assertEqual(report["compensatedOffsetFrames"], 47)
        self.assertAlmostEqual(report["relativeErrorDb"], 3.0103, places=4)
        self.assertFalse(report["exactMatch"])
        with self.assertRaises(ValueError):
            cmp.difference(a.tobytes(), bytes(len(b) * 4))

    def test_workers_use_same_take_no_live_mode_and_never_modify_settings(self):
        path = self.root / "custom.json"
        initial = json.dumps({"applied": {"gain": 4, "limiter": {"on": False}, "mute": True},
                              "live": {"smartGate": True}, "crashGuard": {"rnnoise": "blocked"}})
        path.write_text(initial)
        jobs = cmp.workers(path, self.samples)
        for name, (cmd, request) in jobs.items():
            self.assertEqual(cmd[-1], "--render")
            header, data = request.split(b"\n", 1)
            self.assertEqual(data, self.samples)
            config = json.loads(header)
            if name == "voiceLab":
                self.assertFalse(config["settings"]["mute"])
                self.assertEqual(config["disabled"], ["rnnoise"])
            else:
                self.assertAlmostEqual(config["gain"], 10 ** (.2))
        self.assertEqual(path.read_text(), initial)

    def test_alternation_startup_exclusion_and_output_variation(self):
        calls = []

        def render(key, job, size):
            calls.append(key)
            elapsed = 500 if len(calls) <= 2 else 25
            output = bytes(size) if len(calls) == 5 else self.samples
            return elapsed, 12, output

        with patch.object(cmp, "workers", return_value={"voiceLab": None, "rustLive": None}), \
                patch.object(cmp, "render", side_effect=render), patch.object(cmp, "difference", return_value={}):
            result = cmp.compare(self.samples, None, 2)
        self.assertEqual(calls, ["voiceLab", "rustLive", "rustLive", "voiceLab", "voiceLab", "rustLive"])
        self.assertFalse(result["voices"]["voiceLab"]["repeatable"])
        self.assertTrue(result["voices"]["rustLive"]["repeatable"])
        self.assertEqual(result["voices"]["voiceLab"]["medianWallMs"], 25)
        self.assertEqual(result["voices"]["rustLive"]["medianWorkerCpuMs"], 12)


if __name__ == "__main__":
    unittest.main()
