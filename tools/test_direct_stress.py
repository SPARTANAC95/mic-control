"""Regression checks for the generated Direct benchmark. No audio devices."""
from array import array
from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import direct_stress as stress


class DirectStress(unittest.TestCase):
    def run_benchmark(self, *options):
        args = ["direct_stress.py", "--seconds", "5", "--workers", "0", *options]
        output = io.StringIO()
        with patch.object(sys, "argv", args), redirect_stdout(output):
            stress.main()
        return output.getvalue()

    @unittest.skipUnless(sys.platform == "win32", "Requires the Windows Direct plugins")
    def test_generated_audio_survives_filter_warmup(self):
        lib = stress.chain.Library()
        files = [stress.chain.SMART_DLL]
        files += [lib.plugins[key]["file"] for key in ("nova", "kotelnikov", "loudmax")]
        if not all((stress.ROOT / "plugins" / name).is_file() for name in files):
            self.skipTest("Install the Direct plugins first")
        output = self.run_benchmark()
        line = next(s for s in output.splitlines() if s.startswith("Current: "))
        report = json.loads(line.split(": ", 1)[1])
        self.assertEqual(report["blocks"], 500)
        self.assertGreater(report["filterMedianMs"], 0)
        self.assertGreaterEqual(report["medianMs"], report["filterMedianMs"])
        self.assertGreaterEqual(report["filterP99Ms"], report["filterMedianMs"])

    def test_explicit_comparison_requires_exact_bytes(self):
        with tempfile.TemporaryDirectory() as folder:
            previous = Path(folder) / "previous.dll"
            previous.touch()
            first = ({}, array("f", [0.4, 0.]))
            second = ({}, array("f", [0.4, -0.]))
            with (patch.object(stress, "measure", side_effect=[first, second]) as measure,
                  patch.object(stress, "dry_take", return_value=array("f", [.1] * stress.N).tobytes()),
                  self.assertRaisesRegex(RuntimeError, "Output changed")):
                self.run_benchmark("--baseline", str(previous))
            self.assertEqual(measure.call_args_list[0].kwargs["gate_path"], previous.resolve())
            self.assertNotIn("gate_path", measure.call_args_list[1].kwargs)


if __name__ == "__main__":
    unittest.main()
