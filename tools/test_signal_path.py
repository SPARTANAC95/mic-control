"""Pure signal path checks. No plugin DLLs or audio devices required."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import chain


class DelayEstimates(unittest.TestCase):
    def setUp(self):
        self.lib = chain.Library()
        self.lib.files = {p["file"] for p in self.lib.plugins.values()}

    def test_quality_matches_on_both_racks(self):
        for quality, expected in [('Live', 0), ('Eco', .3), ('Full', 3.8)]:
            with self.subTest(quality=quality):
                slot = {'plugin': 'slickeq', 'values': {'Quality': self.lib.norm('slickeq', 'Quality', quality)}}
                s = chain.sanitize({'route': 'guitar', 'rack': [slot], 'guitar': {'rack': [slot]},
                                    'limiter': {'on': False}}, self.lib)
                self.assertEqual(chain.chain_latency_ms(s, self.lib), expected)
                self.assertEqual(chain.guitar_latency_ms(s, self.lib), expected)

    def test_factory_guitar_racks_round_trip_without_precision_changes(self):
        for name, preset in chain.builtin_guitar_presets(self.lib).items():
            with self.subTest(name=name):
                stored = chain.sanitize({'version': 2, 'guitar': preset}, self.lib)
                self.assertEqual(stored['guitar']['rack'], preset['rack'])

    def test_guitar_rate_and_mute(self):
        s = chain.sanitize({'route': 'guitar', 'guitar': {'rack': [{'plugin': 'graillon'}]}}, self.lib)
        for rate in (44100, 48000, 96000):
            self.assertEqual(chain.guitar_latency_ms(s, self.lib, rate),
                             round(sum(self.lib.latency_ms(p, rate) for p in ('graillon', 'loudmax')), 1))
        s['guitar']['mute'] = True
        self.assertEqual(chain.guitar_latency_ms(s, self.lib), 0)

    def test_live_quality_does_not_hide_other_inserts(self):
        rack = [{'plugin': 'slickeq'}, {'plugin': 'graillon'}, {'plugin': 'slickeq', 'on': False}]
        s = chain.sanitize({'rack': rack, 'limiter': {'on': False}}, self.lib)
        self.assertEqual(chain.chain_latency_ms(s, self.lib), round(self.lib.latency_ms('graillon'), 1))
        self.lib.disabled.add('graillon')
        self.assertEqual(chain.chain_latency_ms(s, self.lib), 0)
