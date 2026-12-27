"""Isolated server for run_ui_checks.js. The parent closes stdin to stop it."""
import os
from pathlib import Path
import sys
import tempfile
import threading


def main(folder):
    root = Path(__file__).resolve().parents[1]
    sys.path.insert(0, str(root))
    os.environ.update(MICCONTROL_HOME=str(folder), MICCONTROL_APO_CONFIG=str(folder / 'apo'))
    import server

    # Keep the off-screen WPF smoke test independent of browser UI checks.
    server.PORT = 47828 if '--desktop-test' in sys.argv else 47827
    server.URL = f'http://127.0.0.1:{server.PORT}/'
    server.ALLOWED_HOSTS = {f'127.0.0.1:{server.PORT}'}
    server.apo_paths = lambda: (folder, folder / 'apo')
    server.capture_devices = lambda: [dict(
        id='{11111111-1111-1111-1111-111111111111}', name='Analogue 1 + 2', adapter='Focusrite USB Audio',
        apo=True, channels=2, rate=48000, apoKey='fake')]
    server.playback_devices = lambda: [dict(id='out', name='Headphones', adapter='Maxwell', apo=True,
                                            channels=2, rate=48000, apoKey='fake')]
    server.key_mtime = lambda key: None
    server.autostart_enabled = lambda: False
    server.Monitor.list_outputs = lambda self, **kw: self.outputs
    server.Monitor.sync = lambda *args: None
    # The real personal recordings are never available to this server.
    from array import array
    reference = folder / ".voice-reference"
    reference.mkdir()
    for key, peak in (("input", .0625), ("approved", .125)):
        raw = array("f", [0.]) * (48000 * 3)
        for level in (peak, peak / 6):
            raw.extend(array("f", [level, -level] * 80 + [0.] * 80) * 400)
        (reference / (key + ".f32")).write_bytes(raw.tobytes())
    server.app = server.MicControl()
    server.app.startup()
    server.players = server.player.Player(root, folder, server.log)
    server.board = server.soundboard.Soundboard(root, folder)
    engine_call = server.board.call

    def silent(op, **data):
        if op == 'devices':
            return dict(inputs=[], outputs=[
                dict(id='out', name='HEADPHONES (Game-Audeze Maxwell)', default=True),
                dict(id='other', name='Speakers'), dict(id='virt', name='CABLE Input (VB-Audio Virtual Cable)')])
        if op not in ('status', 'configure', 'probe', 'stop'):
            raise ValueError("No live audio in this test server.")
        return engine_call(op, **data)

    server.board.call = silent
    handle = server.app.handle

    def isolated(path, body):
        if path == '/api/desktop-check':
            return {"received": body}
        if path == '/api/live/check' or (path == '/api/live' and body.get('start')):
            raise ValueError("Live capture disabled in tests.")
        if path in ('/api/autostart', '/api/monitor', '/api/restart') or path.startswith('/api/open-'):
            raise ValueError("Desktop actions disabled in tests.")
        return handle(path, body)

    server.app.handle = isolated
    for name, data in [('tone.wav', server.soundboard.starter_audio('Level up')),
                       ('broken.wav', b'bad audio'), ('wrong.txt', b'bad format')]:
        (Path('output') / ('soundboard-' + name)).write_bytes(data)
    with server.Server(('127.0.0.1', server.PORT), server.Handler) as server.server:
        threading.Thread(target=server.server.serve_forever, daemon=True).start()
        print('READY', flush=True)
        try:
            sys.stdin.buffer.read(1)
        finally:
            server.server.shutdown()
            server.board.close()
            server.app.finalize()


if __name__ == '__main__':
    with tempfile.TemporaryDirectory(prefix='mic-ui-') as work:
        main(Path(work))
