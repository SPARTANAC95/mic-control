"""Synthetic dual-output check. AudioRelay is the outgoing bus, never the live Discord cable.

Briefly plays a quiet test tone through physical headphones. Captures are temporary.
No physical microphone is opened. Pass the app directory as the first argument to test staging.
"""
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import warnings
import wave
import numpy as np
from scipy.io import wavfile

ROOT = Path(__file__).resolve().parent.parent
APP = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else ROOT
sys.path.insert(0, str(APP))
from soundboard import Soundboard

stream = io.BytesIO()
with wave.open(stream, 'wb') as wav:
    wav.setparams((1, 2, 48000, 0, 'NONE', 'not compressed'))
    wav.writeframes((3000 * np.sin(np.arange(48000) * np.pi * 2 * 440 / 48000)).astype('<i2').tobytes())

def frequency(samples, rate, start, end, expected=None):
    block = samples[int(start*rate):int(end*rate)]
    if block.ndim == 2:
        block = block.mean(axis=1)
    spectrum = np.abs(np.fft.rfft(block * np.hanning(len(block))))
    frequencies = np.fft.rfftfreq(len(block), 1/rate)
    if expected is not None:
        # Headphones may also contain the user's game/chat. Detect the known narrow-band
        # synthetic tone above nearby content rather than demanding it be the loudest sound.
        band = (frequencies > expected-30) & (frequencies < expected+30)
        nearby = (np.abs(frequencies-expected)>12) & (np.abs(frequencies-expected)<60)
        assert spectrum[band].max() > 4 * np.median(spectrum[nearby]), 'Test tone not distinct from background audio'
        return float(frequencies[band][spectrum[band].argmax()])
    return float(frequencies[spectrum.argmax()])

with tempfile.TemporaryDirectory(dir=ROOT/'output') as tmp:
    a = Soundboard(APP, tmp)
    captures = []
    try:
        outputs = a.snapshot()['devices']['outputs']
        target = next(d['id'] for d in outputs if 'AudioRelay' in d['name'])
        headphones = next(d['id'] for d in outputs if 'HEADPHONES (Game-Audeze' in d['name'])
        c = a.add_file('Quiet test tone.wav', stream.getvalue())['clips'][0]
        a.handle('update', dict(id=c['id'], loop=True, fx={'volume':.12}))
        a.handle('listen', dict(on=True, output=headphones))
        a.handle('route', dict(on=True, output=target, mic=False))
        paths = []
        for name, device in [('outgoing', target), ('headphones', headphones)]:
            path = Path(tmp)/(name+'.wav');paths.append(path)
            proc = subprocess.Popen([str(ROOT/'output/device-tools/bin/DeviceTools.exe'),
                                     'loopback',device,str(path),'4000'],
                                    stdout=subprocess.PIPE,text=True,creationflags=0x08000000)
            captures.append(proc)
            assert proc.stdout.readline().strip() == 'READY'
        status = a.handle('play', dict(id=c['id']))['status']
        assert status['listening'] == [c['id']]
        assert len(status['playing']) == 1
        time.sleep(1.25)
        a.handle('update', dict(id=c['id'], fx={'volume':.12,'pitch':12}))
        time.sleep(1.25)
        # Toggling the same send stops its headphone copy too.
        status = a.handle('play', dict(id=c['id']))['status']
        assert not status['playing'] and not status['listening']
        for proc in captures:
            proc.communicate(timeout=8)
            assert proc.returncode == 0
        results = {}
        for path in paths:
            with warnings.catch_warnings():
                warnings.simplefilter('ignore'); rate, samples = wavfile.read(path)
            f1 = frequency(samples,rate,.6,1.1,440 if path.stem=='headphones' else None)
            f2 = frequency(samples,rate,1.8,2.3,880 if path.stem=='headphones' else None)
            assert abs(f1-440)<12, (path.name,f1)
            assert abs(f2-880)<18, (path.name,f2)
            if path.stem == 'outgoing':
                assert np.max(np.abs(samples[int(3.3*rate):])) < .001
            results[path.stem] = dict(originalHz=f1, shiftedHz=f2)

        # The rest of the lifecycle checks use silent clips.
        a.handle('update', dict(id=c['id'],fx={'volume':0}))
        a.handle('play', dict(id=c['id']))
        status = a.handle('listen', dict(on=False,output=headphones))['status']
        assert len(status['playing']) == 1 and not status['listening']
        a.handle('stop', {})
        a.handle('listen', dict(on=True,output=headphones))
        a.handle('play', dict(id=c['id']))
        status = a.handle('route', dict(on=False))['status']
        assert not status['playing'] and not status['listening']
        a.handle('route', dict(on=True,output=target,mic=False))
        a.listen_output = 'disconnected-headphones'
        a.configure()
        status = a.handle('play', dict(id=c['id']))['status']
        assert status['route'] and len(status['playing']) == 1
        assert status['listenError'] and not status['listening']
        a.handle('stop', {})
        a.handle('listen', dict(on=True,output=headphones))
        original = a.clips[0]
        a.clips += [{**original,'id':f'capacity-{i}'} for i in range(8)]
        a.configure()
        for clip in a.clips[:8]:
            status = a.handle('play', dict(id=clip['id']))['status']
        assert len(status['playing']) == 8 and len(status['listening']) == 8
        try:
            a.handle('play', dict(id=a.clips[8]['id']))
            raise AssertionError('Ninth sound should hit the limit')
        except ValueError as exc:
            assert 'maximum 8' in str(exc)
        status = a.handle('stop', {})['status']
        assert not status['playing'] and not status['listening']
        summary = dict(passed=True, outputs=results, pairedStop=True, monitoringOffKeepsChat=True,
                       routeOffStopsBoth=True, missingHeadphonesKeepsChat=True, eightPairedSounds=True)
        (ROOT/'output/hear-sent-audio-proof.json').write_text(json.dumps(summary,indent=2))
        print(json.dumps(summary))
    finally:
        a.close()
        for proc in captures:
            if proc.poll() is None:
                proc.kill();proc.wait()
