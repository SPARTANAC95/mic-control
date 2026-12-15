// Offline regression tests. Run with node tools/test_tuner.js.
'use strict';
const assert = require('node:assert/strict');
const {detectPitch} = require('../tuner-worker.js');

let seed = 777;
function noise() {
  seed = (Math.imul(seed, 1664525) + 1013904223) >>> 0;
  return seed / 2147483648 - 1;
}
function block(rate, voice) {
  const size = 2 ** Math.ceil(Math.log2(rate * .075));
  return Float32Array.from({length:size}, (_, i) => voice(i/rate));
}

let count = 0, worst = 0, cpuTime = 0;
for (const rate of [44100, 48000, 88200, 96000, 192000]) {
  // Idle, DC, white noise, impulse, and a tone below the noise gate.
  for (const input of [() => 0, () => .3, noise, t => +(t === 0), t => .0001 * Math.sin(690*t)]) {
    assert.equal(detectPitch(block(rate, input), rate), 0);
  }

  // Includes all six open strings, drop tunings, bends, high frets and non-A440 tunings.
  for (let midi = 33; midi <= 88; midi++) {
    const hz = 440 * 2 ** ((midi - 69) / 12) * (1 + .014 * noise());
    const phase = Math.PI * noise();
    const samples = block(rate, t => {
      const p = 2 * Math.PI * hz * t + phase;
      // Simulated pluck with a louder second harmonic, decay, DC and noise.
      const signal = .14*Math.sin(p) + .32*Math.sin(2*p+.7) + .12*Math.sin(3*p) + .08*Math.sin(4*p);
      return signal * Math.exp(-3*t) + .015*noise() + .05;
    });
    const start = performance.now();
    const result = detectPitch(samples, rate);
    cpuTime += performance.now() - start;
    const error = Math.abs(1200 * Math.log2(result / hz));
    assert.ok(error < 1, rate + ' Hz sample rate, expected ' + hz + ' Hz, got ' + result);
    worst = Math.max(error, worst);
    count++;
  }
}
console.log(count + ' plucks passed, max absolute error ' + worst.toFixed(3) +
  ' cents, ' + (cpuTime/count).toFixed(2) + ' ms per detection on average.');

// Check heavily distorted strings, missing fundamentals and low-level mains hum.
for (const midi of [36,38,40,45,50,55,59,64,69,76]) {
  const hz = 440 * 2 ** ((midi - 69) / 12);
  for (const voice of [
    p => Math.tanh(8 * (Math.sin(p) + .9*Math.sin(2*p) + .4*Math.sin(3*p))),
    p => .5*Math.sin(2*p) + .2*Math.sin(3*p),
    (p,t) => .4*Math.sin(p) + .05*Math.sin(2*Math.PI*50*t),
    (p,t) => .4*Math.sin(p) + .05*Math.sin(2*Math.PI*60*t),
    (p,t) => .4*Math.sin(p) + .05*Math.cos(2*Math.PI*60*t)
  ]) {
    const samples = block(48000, t => voice(2*Math.PI*hz*t, t));
    const detected = detectPitch(samples, 48000);
    assert.ok(Math.abs(1200 * Math.log2(detected / hz)) < 3, 'Expected ' + hz + ' Hz, got ' + detected);
  }
}
console.log('50 distortion, missing-fundamental and hum cases passed within three cents.');

for (const rate of [32000, 44100, 48000, 96000, 192000]) {
  for (const hz of [1600, 1760, 2200]) {
    const input = block(rate, t => .25 * Math.sin(2 * Math.PI * hz * t));
    assert.equal(detectPitch(input, rate), 0, 'Out-of-range tone aliased at ' + hz + ' Hz');
  }
  for (const a4 of [415, 440, 465]) {
    for (const midi of [36, 40, 45, 50, 55, 59, 64, 88]) {
      const hz = a4 * 2 ** ((midi - 69) / 12);
      const input = block(rate, t => .25 * Math.sin(2 * Math.PI * hz * t));
      assert.ok(Math.abs(1200 * Math.log2(detectPitch(input, rate) / hz)) < 1);
    }
  }
}
for (const invalid of [null, -1, Infinity, NaN, 0]) {
  assert.equal(detectPitch(new Float32Array(8192), invalid), 0);
}
console.log('Reference pitch extremes and out-of-range rejection passed.');
