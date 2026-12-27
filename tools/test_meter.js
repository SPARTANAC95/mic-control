// Run node tools/test_meter.js. No browser, microphone or speaker required.
'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const script = name => fs.readFileSync(path.join(__dirname, '..', name), 'utf8');
function processor(sampleRate) {
  const packets = [];
  let Processor;
  const scope = {
    sampleRate, currentFrame: 0,
    AudioWorkletProcessor: class {
      constructor() { this.port = {postMessage: packet => packets.push(Array.from(packet))}; }
    },
    registerProcessor(name, implementation) {
      assert.equal(name, 'mic-window-meter');
      Processor = implementation;
    }
  };
  vm.runInNewContext(script('meter-worklet.js'), scope);
  const instance = new Processor();
  const render = (...channels) => {
    const active = instance.process([channels]);
    scope.currentFrame += channels[0]?.length ?? 0;
    return active;
  };
  return {render, packets, instance};
}

for (const rate of [32000, 44100, 48000, 88200, 96000, 192000]) {
  const {render, packets} = processor(rate);
  const l = new Float32Array(rate).fill(.5);
  const r = new Float32Array(rate).fill(-.25);
  const n = rate / 50;
  // Overlapping L/R overloads count once per sample position. Preserve short transients
  // immediately before and after the report boundary, and inside a later quiet window.
  l[n - 1] = -1; r[n - 1] = 1;
  r[n] = -1.25;
  l[n * 23 + 1] = .875;
  let position = 0, i = 0;
  const sizes = [128, 64, 256, 32, 2048];
  while (position < rate) {
    const end = Math.min(position + sizes[i++ % sizes.length], rate);
    assert.equal(render(l.subarray(position, end), r.subarray(position, end)), true);
    position = end;
  }
  assert.equal(packets.length, 50);
  for (const [j, row] of packets.entries()) {
    assert.deepEqual(row, [
      j === 0 ? 1 : j === 23 ? .875 : .5, j === 0 ? 1 : j === 1 ? 1.25 : .25,
      .25 + (j === 0 ? .75 : j === 23 ? .875 ** 2 - .25 : 0) / n,
      .0625 + (j === 0 ? .9375 : j === 1 ? 1.5 : 0) / n,
      j < 2 ? 1 : 0, 2, (j + 1) / 50, n
    ]);
  }
}
{
  const {render, packets, instance} = processor(48000);
  const mono = new Float32Array(960);
  mono[2] = NaN; mono[8] = Infinity; mono[15] = -.75;
  render(mono);
  assert.deepEqual(packets[0], [.75, .75, .5625 / 960, .5625 / 960, 0, 1, .02, 960]);
  render(new Float32Array(480).fill(1));
  assert.equal(render(), true);
  render(new Float32Array(960).fill(.25));
  assert.deepEqual(packets[1], [.25, .25, .0625, .0625, 0, 1, .05, 960]);
  instance.port.onmessage({data: 'close'});
  assert.equal(render(mono), false);
  assert.equal(packets.length, 2);
}
{
  const {render, packets} = processor(48000);
  const partial = new Float32Array(480).fill(1);
  const signal = new Float32Array(960).fill(.25);
  render(partial);
  render(signal, new Float32Array(960));
  render(partial, partial);
  render(signal);
  assert.deepEqual(packets, [
    [.25, 0, .0625, 0, 0, 2, .03, 960],
    [.25, .25, .0625, .0625, 0, 1, .06, 960]
  ], 'A channel change must start a fresh window');
}

async function wrapper() {
  let loads = 0, connected = 0, node;
  const ctx = {
    state: 'running', sampleRate: 48000,
    audioWorklet: {addModule: async () => { loads++; }},
    addEventListener() {}, removeEventListener() {}
  };
  class Tap {
    constructor(context, name, options) {
      assert.equal(options.numberOfOutputs, 0);
      this.port = {postMessage() {}, close() {}};
    }
    disconnect() {}
  }
  const source = {
    context: ctx,
    connect(tap) { connected++; node = tap; },
    disconnect(tap) { assert.equal(tap, node); connected--; }
  };
  const window = {AudioWorkletNode: Tap};
  vm.runInNewContext(script('meter-engine.js'), {window, AudioWorkletNode: Tap, setTimeout, clearTimeout});
  const dead = window.MicMeter.connect(ctx, source, () => assert.fail());
  dead.disconnect();
  assert.equal(await dead.ready, 'closed');
  const frames = [];
  const h = window.MicMeter.connect(ctx, source, f => frames.push(f));
  assert.equal(await h.ready, 'worklet');
  assert.equal(connected, 1);
  assert.equal(loads, 1);
  for (let i = 1; i <= 96; i++) {
    const pk = i === 1 ? 1 : i === 21 ? .5 : 0;
    node.port.onmessage({data: [pk, 0, pk * pk, 0, i === 1 ? 1 : 0, 2, i / 50, 960]});
  }
  assert.equal(frames[0].L.pk, 0);
  assert.equal(frames[0].R.rms, -120);
  assert.equal(frames[74].peakHold, 0);
  assert.equal(frames[75].peakHold, 20 * Math.log10(.5));
  assert.equal(frames[94].peakHold, 20 * Math.log10(.5));
  assert.equal(frames[95].peakHold, -120);
  assert.equal(h.latest.clipCount, 1);
  ctx.currentTime = 1.95;
  h.reset();
  for (const time of [1.94, 1.96]) {
    node.port.onmessage({data: [1, 0, 1, 0, 960, 2, time, 960]});
  }
  assert.equal(frames.length, 96, 'Queued and overlapping windows must not restore cleared overloads');
  assert.equal(h.latest, null);
  node.port.onmessage({data: [0, .25, 0, .0625, 0, 2, 2, 960]});
  assert.equal(h.latest.clipCount, 0);
  assert.equal(h.latest.rms, 20 * Math.log10(.25));
  assert.equal(h.latest.duration, .02);
  h.disconnect(); h.disconnect();
  assert.equal(connected, 0);
  assert.equal(node.port.onmessage, null);
}
wrapper().then(() => console.log('Meter DSP passed at six sample rates. Peak hold, reset, and teardown passed.'))
  .catch(e => { console.error(e); process.exitCode = 1; });
