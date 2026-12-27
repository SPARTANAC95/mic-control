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
import package_windows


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

    def test_check_does_not_download_and_normal_setup_repairs_corruption(self):
        self.dest.mkdir()
        broken = self.dest / 'LoudMax64.dll'
        broken.write_bytes(b'broken')
        self.assertEqual(self.install('--check'), 1)
        self.download.assert_not_called()
        self.assertEqual(self.install(), 0)
        self.assertEqual(broken.read_bytes(), b'tested')

    def test_unverified_unpacker_never_runs(self):
        with patch.object(setup, 'fetch', return_value=b'untrusted'), self.assertRaisesRegex(ValueError, 'innoextract'):
            setup.innoextract_exe(self.dest)

    def test_private_files_and_build_paths_cannot_ship(self):
        for name in ['settings.json', 'settings.backup.json', '.voice-reference/input.f32', 'player/clips.json',
                     'mic-control.log', 'soundboard-data/library.json', 'backups/settings.json', 'plugins/TSE808.dll']:
            with self.assertRaises(ValueError):
                package_windows.check_file(name, b'local')
        for encoding in ['utf-8', 'utf-16le']:
            with self.assertRaisesRegex(ValueError, 'Local path'):
                package_windows.check_file('tray/bin/MicTray.dll', r'D:\Users\Example\project.pdb'.encode(encoding))
            with self.assertRaisesRegex(ValueError, 'Local path'):
                package_windows.check_file('MicControl.exe', r'C:\AI\Codex-Tasks\build.pdb'.encode(encoding))

    def test_runtime_includes_offline_comparison(self):
        self.assertIn('tools/compare_engines.py', package_windows.FILES)
        self.assertTrue({'voice_render.py', 'chain.py', 'live_engine.py', 'vsthost.py',
                         'native/bin/MicLive.exe', 'voice/bin/VoiceCore.dll'} <= package_windows.FILES)
