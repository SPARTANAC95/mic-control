"""Offline plugin installer tests. Never write into the installed plugins folder."""
import io
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import get_plugins as setup


class PluginSetup(unittest.TestCase):
    def setUp(self):
        self.dest = Path(self.enterContext(tempfile.TemporaryDirectory())) / 'Mic Control ü'
        self.enterContext(redirect_stdout(io.StringIO()))
        self.download = self.enterContext(patch.object(setup, 'get', return_value=b'tested'))
        manifest = {name: (setup.sha(b'tested'), url, how)
                    for name, (_, url, how) in setup.PLUGINS.items()}
        self.enterContext(patch.object(setup, 'PLUGINS', manifest))

    def install(self, *flags):
        with patch.object(sys, 'argv', ['setup', '--dest', str(self.dest), *flags]):
            return setup.main()

    def test_core_retry_and_full_upgrade(self):
        self.assertEqual(self.install('--core'), 0)
        self.assertEqual({p.name for p in self.dest.iterdir()}, setup.CORE)
        self.assertFalse((self.dest / 'TSE808.dll').exists())
        self.download.reset_mock()
        self.assertEqual(self.install('--core'), 0)
        self.download.assert_not_called()
        self.assertEqual(self.install(), 0)
        self.assertEqual({p.name for p in self.dest.iterdir()}, set(setup.PLUGINS))

    def test_unexpected_download_keeps_existing_plugin_and_continues(self):
        self.dest.mkdir()
        old = self.dest / 'rnnoise-mono.dll'
        old.write_bytes(b'previous')
        self.download.side_effect = lambda name, *_: b'changed' if name == old.name else b'tested'
        self.assertEqual(self.install('--core', '--force'), 1)
        self.assertEqual(old.read_bytes(), b'previous')
        self.assertEqual((self.dest / 'LoudMax64.dll').read_bytes(), b'tested')
