"""Offline 48 kHz timing of the actual direct Podcast Deep VSTs.
Uses no audio endpoint or live configuration. The saved dry clip is opt-in.
Runs blocks back-to-back, excluding device latency and native APO EQ.
Use --baseline path/to/MicDeepGate3.dll to time a trusted previous build
and require bit-identical final samples with the same downstream plugins.
"""
from array import array
import argparse
from contextlib import contextmanager, ExitStack
import ctypes as C
import json
import math
import multiprocessing as mp
import os
from pathlib import Path
import statistics
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))
import chain
import voice_render as vr
from compare_engines import dry_take
from vsthost import Plugin

N = 480


def busy(stop, ready):
    # Independent integer/float work and memory traffic, bounded even if the
    # parent exits. No data from the voice sample is sent to another process.
    until = time.monotonic()+90
    mem = bytearray(2**20)
    val = 42
    ready.set()
    while not stop.is_set() and time.monotonic() < until:
        for _ in range(12000):
            val = (val * 1664525 + 1013904223) & 0xffffffff
            mem[val >> 12] ^= val & 255


@contextmanager
def load(workers):
    stop = mp.Event()
    processes = []
    try:
        for _ in range(workers):
            ready = mp.Event()
            job = mp.Process(target=busy, args=(stop, ready), daemon=True)
            job.start()
            processes.append(job)
            if not ready.wait(10):
                raise RuntimeError("Could not start load worker")
        yield
        if any(not p.is_alive() for p in processes):
            raise RuntimeError("Worker stopped before the test completed")
    finally:
        stop.set()
        for p in processes:
            p.join(2)
            if p.is_alive():
                p.terminate()
                p.join(2)


def release(p):
    p.call(72)
    p.call(12, value=0)
    p.call(1)


def measure(samples, profile, seconds, *, gate_path=None):
    lib = chain.Library()
    buf = C.c_float*N
    left = buf()
    silence = buf()
    nodes = []
    with ExitStack() as stack:
        plugins = [('smartgate', chain.smart_gate_params(profile['gate']))]
        for key, pid, mapper in [('deesser','nova',chain.deesser_values),
                                 ('comp','kotelnikov',chain.kotelnikov_values),
                                 ('limiter','loudmax',chain.limiter_values)]:
            if profile[key]['on']:
                plugins.append((pid, mapper(lib,profile[key])))
        for pid, params in plugins:
            if pid == 'smartgate':
                path = gate_path or ROOT/'plugins'/chain.SMART_DLL
            else:
                path = ROOT/'plugins'/lib.plugins[pid]['file']
            p = Plugin(str(path), block=N)
            stack.callback(release,p)
            if pid == 'smartgate':
                for k,v in params.items():
                    p.set(p.index(k),v)
            else:
                for q in lib.plugins[pid]['params']:
                    p.set(q['index'], params.get(q['name'], q['default']))
            outs = [buf() for _ in range(max(2,p.outs))]
            pin = (vr.FP*max(2,p.ins))(left,left,*([silence]*(max(2,p.ins)-2)))
            pout = (vr.FP*len(outs))(*outs)
            nodes.append((p._proc,p.eff,pin,pout,left,outs))
            left=outs[0]
        costs, gate, result = [], [], array('f')
        src = samples.buffer_info()[0]
        block_count = len(samples)//N
        for i in range(100+seconds*100):
            C.memmove(nodes[0][4],src+(i%block_count)*N*4,N*4)
            start=time.perf_counter_ns()
            for j,(call,eff,pin,pout,_,_) in enumerate(nodes):
                call(eff,pin,pout,N)
                if not j:
                    mid=time.perf_counter_ns()
            end=time.perf_counter_ns()
            if i>=100:
                costs.append((end-start)/1e6)
                gate.append((mid-start)/1e6)
                result.frombytes(bytes(left))
        if not all(map(math.isfinite,result)) or max(map(abs,result)) >= 1 or max(map(abs,result)) < 0.001:
            raise RuntimeError('Invalid, silent or clipped output')
        return dict(blocks=len(costs), meanMs=round(statistics.mean(costs),4),
                    medianMs=round(statistics.median(costs),4),
                    filterMedianMs=round(statistics.median(gate),4), maxMs=round(max(costs),4),
                    filterP99Ms=round(sorted(gate)[math.ceil(len(gate)*.99)-1],4),
                    p99Ms=round(sorted(costs)[math.ceil(len(costs)*.99)-1],4),
                    over10ms=sum(t>=10 for t in costs)),result


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--reference', type=Path, help='Private local .voice-reference folder')
    parser.add_argument('--baseline', type=Path, help='Trusted previous Smart Gate DLL for exact comparison')
    parser.add_argument('--workers',type=int,default=min(6,max(1,(os.cpu_count() or 2)//2)))
    parser.add_argument('--seconds',type=int,default=30)
    args=parser.parse_args()
    if not 0<=args.workers<=min(os.cpu_count() or 1,16) or not 5<=args.seconds<=120:
        parser.error('Use 5-120 seconds and up to 16 workers')
    if args.baseline:
        if not args.baseline.is_file() or args.baseline.suffix.lower() != '.dll':
            parser.error('Supply a trusted previous Smart Gate DLL')
        args.baseline = args.baseline.resolve()
        if args.baseline.samefile(ROOT/'plugins'/chain.SMART_DLL):
            parser.error('The baseline must be a separate DLL')
    if args.reference:
        x=array('f',(args.reference/'input.f32').read_bytes())
        profile=chain.sanitize(json.loads((args.reference/'mix.json').read_bytes()),chain.Library())
    else:
        # Steady tones are correctly removed by DF3 after warmup. Exercise
        # actual open/close cycles with the same voiced fixture as the A/B test.
        x=array('f',dry_take(None))
        profile=chain.builtin_presets(chain.Library())['Podcast Deep']
    if (len(x)<N or not all(map(math.isfinite,x)) or not profile['gate']['on'] or
            not profile['denoise']['on'] or profile['denoise']['model']!='df3'):
        parser.error('Expected a 48 kHz dry take with DeepFilterNet3 and gate enabled')
    x=vr._apply_gain(x,10**(profile['gain']/20))
    if profile['lowcut']['on']:
        for q in (.54,1.31):
            vr._biquad(x,'HPQ',profile['lowcut']['freq'],q)
    print('VST timing only, excluding Windows and EQ. 10 ms per block.',flush=True)
    legacy = ROOT/'plugins/MicDeepGate.dll'
    if args.baseline or (legacy.is_file() and chain.SMART_DLL != legacy.name):
        old, previous=measure(x,profile,args.seconds,gate_path=args.baseline or legacy)
        print('Previous:',json.dumps(old),flush=True)
    base,out=measure(x,profile,args.seconds)
    print('Current:',json.dumps(base),flush=True)
    if args.baseline:
        if memoryview(out).cast('B') != memoryview(previous).cast('B'):
            raise RuntimeError('Output changed from the previous build')
        print(f'Identical audio across builds ({len(out)} samples).',flush=True)
    if args.workers:
        with load(args.workers):
            report,loaded=measure(x,profile,args.seconds)
        print('Loaded:',args.workers,json.dumps(report),flush=True)
        if memoryview(out).cast('B') != memoryview(loaded).cast('B'):
            raise RuntimeError('Output changed under load')
        print('Identical audio under load.')


if __name__ == '__main__':
    main()
