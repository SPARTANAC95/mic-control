"""End-to-end synthetic test through VB-CABLE. Never records a physical mic.

Requires the validation capture utility at output/device-tools/bin/DeviceTools.exe.
"""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import warnings
import numpy as np
from scipy.io import wavfile
sys.path.insert(0,str(Path(__file__).resolve().parent.parent))
from soundboard import Soundboard
from test_soundboard import tone

app=Path(__file__).resolve().parent.parent
def peak_frequency(data,rate,start,end):
    block=data[int(start*rate):int(end*rate)]
    if block.ndim==2:block=block[:,0]
    spectrum=np.abs(np.fft.rfft(block*np.hanning(len(block))))
    return np.fft.rfftfreq(len(block),1/rate)[spectrum.argmax()]

with tempfile.TemporaryDirectory(dir=app/'output') as tmp:
    a=Soundboard(app,Path(tmp)/'sender'); b=Soundboard(app,Path(tmp)/'recorder')
    try:
        devices=a.snapshot()['devices']
        out=next(d['id'] for d in devices['outputs'] if d['name'].startswith('CABLE Input'))
        inp=next(d['id'] for d in devices['inputs'] if d['name'].startswith('CABLE Output'))
        c=a.add_file('Synthetic 440Hz.wav',tone())['clips'][0]
        a.handle('update',dict(id=c['id'],start=.1,end=.7,loop=True,fx={'volume':.3}))
        a.handle('route',dict(on=True,output=out,mic=False))
        path=app/'output'/'soundboard-cable-proof.wav'
        proc=subprocess.Popen([str(app/'output/device-tools/bin/DeviceTools.exe'),'capture',inp,str(path),'3600'],
                              stdout=subprocess.PIPE,text=True,creationflags=0x08000000)
        assert proc.stdout.readline().strip()=='READY'
        a.handle('play',dict(id=c['id']))
        time.sleep(1.2)
        a.handle('update',dict(id=c['id'],fx={'volume':.3,'pitch':12}))
        time.sleep(1.2)
        a.handle('stop',{})
        proc.communicate(timeout=7)
        assert proc.returncode==0
        with warnings.catch_warnings():
            warnings.simplefilter('ignore');rate,data=wavfile.read(path)
        f1=peak_frequency(data,rate,.5,1)
        f2=peak_frequency(data,rate,1.8,2.2)
        assert abs(f1-440)<12,(f1,f2)
        assert abs(f2-880)<18,(f1,f2)
        assert np.max(np.abs(data[int(3*rate):]))<.001,'Stop all left audio playing'
        # Verify the actual capture -> save -> library -> FX path against synthetic loopback.
        listen=next(d['id'] for d in devices['outputs'] if 'AudioRelay' in d['name'])
        a.handle('route',dict(on=True,output=listen,mic=False))
        b.handle('route',dict(on=True,output=out,mic=False))
        state=b.handle('record-start',dict(output=listen))
        assert state['status']['route'] and state['status']['recording']
        a.handle('play',dict(id=c['id']))
        time.sleep(1.1)
        captured=b.handle('record-stop',{})['clips'][0]
        a.handle('stop',{})
        assert captured['duration']>.5
        with warnings.catch_warnings():
            warnings.simplefilter('ignore');_,recorded=wavfile.read(b.root/captured['file'])
        assert np.max(np.abs(recorded))>.001
        b.handle('update',dict(id=captured['id'],loop=True,fx={'robot':.7,'echo':.3}))
        summary=dict(passed=True,cableInput=out,cableOutput=inp,originalHz=float(f1),livePitchHz=float(f2),
                     savedCaptureSeconds=captured['duration'],stopAllSilent=True)
        (app/'output'/'soundboard-audio-proof.json').write_text(json.dumps(summary,indent=2))
        print(json.dumps(summary))
    finally:
        a.close();b.close()
