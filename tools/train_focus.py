"""Rebuild the optional 48 kHz neural mask with NumPy and synthetic mixtures.

This developer tool never reads recordings. Its only output is a compact
little-endian float32 table for include_bytes! in native/src/focus.rs.
"""
import os
os.environ["OPENBLAS_NUM_THREADS"] = "1"
from pathlib import Path
import numpy as np

SR, HOP, FFT = 48000, 480, 1024
EDGE = np.array([0,3,5,8,12,17,24,33,45,61,82,110,146,190,246,320,409,513])
B = len(EDGE)-1
WINDOW = np.sin((np.arange(HOP*2)+.5)*np.pi/(2*HOP))
PATH = Path(__file__).resolve().parents[1]/"native"/"src"/"focus.bin"


def mixture(rng, sec=4):
    """Voiced harmonics, formant sweeps and fricatives over independent noise."""
    n = SR*sec
    t = np.arange(n)/SR
    voice = np.zeros(n)
    base = rng.uniform(83,245)
    gain = 10**(rng.uniform(-50,-23)/20)
    i = int(rng.uniform(0,.65)*SR)
    while i < n:
        size = min(n-i, int(rng.uniform(.05,.35)*SR))
        x = t[:size]
        f = base*rng.uniform(.8,1.24)
        phase = 2*np.pi*f*x*(1 + rng.uniform(-.5,.5)*x)
        if rng.random()<.76:
            fm = rng.uniform([240,820,2100],[880,2320,3850])
            sound = np.zeros(size)
            for k in range(1, min(88, int(7800/f))):
                resonant = np.exp(-.5*((k*f-fm)/[125,220,340])**2)
                strength = (.07+resonant.sum())/k**.79
                sound += strength*np.sin(k*phase+rng.uniform(0,6.28))
            sound += rng.normal(size=size)*rng.uniform(.0003,.009)
        else:
            fr = np.fft.rfftfreq(size,1/SR)
            shape = np.exp(-.5*((fr-rng.uniform(1150,8400))/rng.uniform(740,3900))**2)
            sound = np.fft.irfft(np.fft.rfft(rng.normal(size=size))*shape,n=size)*rng.uniform(.008,.16)
        env = np.minimum(1,np.minimum(x, size/SR-x)/rng.uniform(.006,.035))
        voice[i:i+size] = gain*sound*env*rng.uniform(.24,1.6)
        i += size+int(SR*rng.choice([rng.uniform(0,.04),rng.uniform(.08,.4)],p=[.76,.24]))
    # Independent, coloured airflow, fan blades, hum and desk transients.
    fr = np.fft.rfftfreq(n,1/SR)
    shape = (1+(fr/rng.uniform(200,6000))**2)**(-rng.uniform(.2,1.6))
    bg = np.fft.irfft(np.fft.rfft(rng.normal(size=n))*shape,n=n)
    f = rng.uniform(47,250)
    for k in range(1,6):
        bg += np.sin(2*np.pi*k*f*t+rng.uniform(0,6.28))*rng.uniform(0,.6)/k
    bg *= 10**(rng.uniform(-84,-38)/20)/np.std(bg)
    for _ in range(rng.integers(0,22)):
        start = rng.integers(0,n)
        x = t[:min(n-start,5400)]
        tap = rng.normal(size=len(x))*rng.uniform(.08,1.2)
        for frequency in rng.uniform([90,430,1000],[650,2600,8100]):
            tap += np.sin(2*np.pi*frequency*x)*rng.uniform(.05,.9)
        bg[start:start+len(x)] += tap*np.exp(-x*rng.uniform(55,410))*10**(rng.uniform(-48,-18)/20)
    return voice, bg


def spectra(samples):
    windows = np.lib.stride_tricks.sliding_window_view(samples,2*HOP)[::HOP]
    power = abs(np.fft.rfft(windows*WINDOW,n=FFT))**2 * (2/(FFT*HOP))
    bands = np.add.reduceat(power, EDGE[:-1], axis=1)
    peaks = np.maximum.reduceat(power,EDGE[:-1],axis=1)
    return bands, peaks


def features(samples):
    power, peaks = spectra(samples)
    db = 10*np.log10(np.maximum(1e-12,power))
    total = 10*np.log10(np.maximum(1e-12,power.sum(1,keepdims=True)))
    prev = np.concatenate((db[:1], db[:-1]))
    floor = np.minimum(db[0],-55)
    snr = np.empty_like(db)
    for i,row in enumerate(db):
        snr[i] = row-floor
        floor = np.clip(floor+np.clip(row-floor,-3.,.16),-95,-46)
    last = np.concatenate((snr[:1],snr[:-1]))
    delta = db-prev
    lower = np.maximum(np.arange(B)-1,0)
    upper = np.minimum(np.arange(B)+1,B-1)
    tonal = peaks*np.diff(EDGE)/np.maximum(power,1.e-12)
    rows = [(total+45)/22, (db-total+16)/16, np.arange(B)/8-1, snr/20,
            snr[:,lower]/20, snr[:,upper]/20, last/20, delta/14,
            np.mean(snr,axis=1,keepdims=True)/16, np.max(snr[:,:7],axis=1,keepdims=True)/24,
            np.mean(delta,axis=1,keepdims=True)/12, np.max(delta,axis=1,keepdims=True)/24,
            (db-.5*(db[:,lower]+db[:,upper]))/12, (tonal-3)/5,
            np.mean(snr[:,9:],axis=1,keepdims=True)/16, (db+60)/25]
    return np.clip(np.stack(np.broadcast_arrays(*rows),axis=-1),-2,2).reshape(-1,16)


def data(rng):
    voice,noise = mixture(rng)
    v,_ = spectra(voice)
    n,_ = spectra(noise)
    target = np.sqrt(v/(v+n+1.e-12))
    return np.column_stack((features(voice+noise),target.reshape(-1))).astype('f4')


def fit():
    rng=np.random.default_rng(57103)
    test=np.concatenate([data(rng) for _ in range(8)])
    train=np.concatenate([data(rng) for _ in range(75)])
    print('Training on',len(train),'synthetic band frames',flush=True)
    pars=[]
    for a,b in ((16,24),(24,12),(12,1)):
        pars += [rng.normal(size=(a,b)).astype('f4')*np.float32(np.sqrt(2/a)),np.zeros(b,'f4')]
    w1,b1,w2,b2,w3,b3=pars
    def predict(x):
        h1=np.maximum(x@w1+b1,0)
        h2=np.maximum(h1@w2+b2,0)
        return h1,h2,1/(1+np.exp(-np.clip(h2@w3+b3,-20,20)))
    m=[np.zeros_like(p) for p in pars]
    v=[np.zeros_like(p) for p in pars]
    step=0
    for epoch in range(14):
        rng.shuffle(train)
        for i in range(0,len(train),1536):
            batch=train[i:i+1536]
            x,y=batch[:,:-1],batch[:,-1:]
            h1,h2,p=predict(x)
            # Soft cross-entropy, penalize missed speech more than a little leak.
            d=(p-y)*(1+1.4*y)/len(batch)
            g2=(d@w3.T)*(h2>0)
            g1=(g2@w2.T)*(h1>0)
            grad=[x.T@g1,g1.sum(0),h1.T@g2,g2.sum(0),h2.T@d,d.sum(0)]
            step+=1
            for j,g in enumerate(grad):
                m[j]=.9*m[j]+.1*g
                v[j]=.999*v[j]+.001*g*g
                lr=.003 if epoch<10 else .001
                pars[j]-=lr*(m[j]/(1-.9**step))/(np.sqrt(v[j]/(1-.999**step))+1.e-7)
        err=abs(predict(test[:,:-1])[-1]-test[:,-1:]).mean()
        print('Epoch',epoch+1,'validation mask MAE',round(float(err),5),flush=True)
    if not err<.235:raise RuntimeError("Unexpected validation error")
    np.concatenate([p.T.ravel() for p in pars]).astype('<f4').tofile(PATH)


if __name__=="__main__":
    fit()
