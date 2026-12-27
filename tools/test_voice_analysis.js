// Deterministic, synthetic mono PCM. Run with node tools/test_voice_analysis.js.
'use strict';
const assert = require('node:assert/strict');
require('../voice-analysis.js');
const {analyze, analyzeMeter, analyzeProcessed, comparisonGains, createMatcher, playbackGains, reviewSaved} = globalThis.VoiceAnalysis;
const rate = 48000;
const amp = db => 10 ** (db / 20);
const close = (actual, expected, precision = .001) =>
  assert.ok(Math.abs(actual - expected) < precision, 'expected ' + expected + ', received ' + actual);
const option = (report, path) => report.recommendations.find(r => r.path === path);
const includes = (warnings, pattern) => assert.ok(warnings.some(w => pattern.test(w)), JSON.stringify(warnings));
const defaults = Object.freeze({
  gain: 0, gate: Object.freeze({on: true, thresh: -50}),
  denoise: Object.freeze({on: false, strength: 'light'})
});

// Given a frame index, return an exact RMS level in dBFS. 200 and 6500 Hz
// complete integer cycles in a 20 ms frame. No codec, hardware or speech data.
function clip({seconds = 9, hz = rate, room = () => -50, speech = () => -30, bright = () => false} = {}) {
  const x = new Float32Array(seconds * hz);
  for (let i = 0; i < seconds * 50; ++i) {
    const gain = Math.SQRT2 * amp(i < 150 ? room(i) : speech(i - 150));
    const freq = i >= 150 && bright(i - 150) ? 6500 : 200;
    for (let j = Math.round(i * hz / 50); j < Math.round((i + 1) * hz / 50); ++j)
      x[j] = gain * Math.sin(2 * Math.PI * j * freq / hz);
  }
  return x;
}

for (const hz of [16000, 22050, 44100, 48000, 96000]) {
  const pcm = clip({hz, speech: i => i % 100 < 80 ? -30 : -50});
  const prev = pcm.slice();
  const r = analyze(pcm, defaults, hz);
  assert.equal(r.valid, true);
  close(r.noise, -50);
  close(r.speech, -30);
  close(r.snr, 20);
  close(r.peak, -30 + 10 * Math.log10(2), .01);
  close(r.voicedSeconds, 4.8);
  assert.equal(r.gain, 8);
  assert.equal(r.gate, -36);
  assert.equal(option(r, 'gain').selected, true);
  assert.equal(option(r, 'gate.thresh').selected, true);
  assert.deepEqual(pcm, prev, 'PCM changed');
  assert.deepEqual(analyze(pcm, {...defaults, gain: 8, gate: {on: true, thresh: -36}}, hz).recommendations, []);
}

const quiet = clip({seconds: 20, room: () => -71});
const noSuppression = option(analyze(quiet,{...defaults,denoise:{on:true,strength:'light'}}),'denoise.on');
assert.equal(noSuppression.value,false);
assert.equal(noSuppression.selected,false);
const useLight = option(analyze(clip({room:()=>-46}),defaults),'denoise.on');
assert.equal(useLight.value,true);
assert.equal(useLight.selected,false);
const quietResult = analyze(quiet, {gain: 9, gate: {on: false}, denoise: {on: true, strength: 'strong'}});
assert.equal(quietResult.valid, true);
assert.equal(quietResult.gain, 8, 'measurement must not subtract current boost');
assert.equal(option(quietResult, 'gate.thresh').selected, false);
assert.equal(option(quietResult, 'denoise.strength').value, 'light');
assert.equal(option(quietResult, 'denoise.strength').selected, false);
includes(quietResult.warnings, /Discord/);
assert.equal(analyze(quiet, {levelTarget: -25}).gain, 5);
const longer = new Float32Array(21 * rate);
longer.set(quiet);
longer.fill(1, quiet.length);
assert.deepEqual(analyze(longer), analyze(quiet));

for (const bad of [null, [], new Float32Array(0), new Float32Array(7 * rate), quiet.slice(0, 3 * rate),
  clip({speech: () => -49}), clip({speech: i => i < 59 ? -30 : -50}),
  clip({speech: i => i % 4 ? -50 : -12}), quiet.slice().fill(.1, 3 * rate)]) {
  const report = analyze(bad, defaults);
  assert.equal(report.valid, false);
  assert.ok(report.reason);
  assert.deepEqual(report.recommendations, []);
  assert.ok(['speech', 'noise', 'peak', 'snr'].every(k => Number.isFinite(report[k])));
}
for (const invalid of [NaN, Infinity, -Infinity]) {
  const bad = quiet.slice();
  bad[4 * rate] = invalid;
  assert.equal(analyze(bad).valid, false);
  assert.equal(analyze(quiet, {}, invalid).valid, false);
}
const noise = quiet.slice();
let seed = 91;
for (let i = rate * 3; i < noise.length; i++) {
  seed = (Math.imul(seed, 1664525) + 1013904223) >>> 0;
  noise[i] = .1 * (seed / 2147483648 - 1);
}
assert.equal(analyze(noise).valid, false);

const unstable = analyze(clip({room: i => i >= 125 ? -18 : -55}), defaults);
assert.equal(unstable.valid, true);
assert.equal(option(unstable, 'gate.thresh'), undefined);
includes(unstable.warnings, /Room level/);
const silent = analyze(clip({room: () => -Infinity}), defaults);
assert.equal(silent.valid, true);
assert.equal(option(silent, 'gate.thresh'), undefined);
includes(silent.warnings, /nearly silent/);
const noisy = analyze(clip({room: () => -40}), defaults);
assert.equal(noisy.valid, true);
assert.equal(option(noisy, 'gate.thresh'), undefined);
assert.equal(option(noisy, 'denoise.strength'), undefined);
assert.equal(option(noisy, 'gain').selected, false);
includes(noisy.warnings, /Move closer/);

const clipped = quiet.slice();
clipped[4 * rate] = 1;
clipped[5 * rate] = -1;
const overloaded = analyze(clipped, defaults);
assert.equal(overloaded.clipCount, 2);
assert.equal(overloaded.gain, -3);
assert.ok(!overloaded.recommendations.some(item => item.selected));
includes(overloaded.warnings, /full scale/);
const faint = clip({room: () => -80, speech: () => -55});
faint[rate * 4] = .8;
const bump = analyze(faint);
assert.ok(bump.valid);
assert.ok(bump.peakAfterGain <= -3);
assert.equal(bump.gain, -1.5);
assert.equal(analyze(clip({room: () => -78, speech: () => -55})).gain, 24);
assert.equal(analyze(clip({speech: () => -8})).gain, -12);

const syllables = i => i % 60 < 45 ? -36 + 18 * (i % 15) / 14 : -64;
const dry = clip({room: () => -64, speech: syllables});
const bright = clip({room: () => -64, speech: syllables, bright: i => i % 15 >= 11});
const sharp = analyze(bright, {sibilance: {gain: 2}});
includes(sharp.warnings, /sharp S/);
assert.equal(option(sharp, 'sibilance.gain').selected, false);
assert.equal(analyze(dry, {sibilance: {gain: 2}}).recommendations.some(r => r.path === 'sibilance.gain'), false);

const compressed = clip({room: () => -64, speech: i => syllables(i) < -50 ? -64 : -28 + (syllables(i) + 28) * .15});
const chopped = clip({room: () => -64, speech: i => i % 60 < 9 ? -90 : syllables(i)});
const louder = dry.map(x => x * 2), softer = dry.map(x => x / 3);
const delayed = new Float32Array(dry.length);
delayed.set(louder.subarray(0, louder.length - 2880), 2880);
for (const other of [dry, louder, softer, delayed]) assert.deepEqual(analyzeProcessed(dry, other, defaults), []);
includes(analyzeProcessed(dry, compressed, defaults), /compression/);
includes(analyzeProcessed(dry, compressed.map(x => .2 * x), defaults), /compression/);
includes(analyzeProcessed(dry, chopped, defaults), /syllables/);
// A shout can exclude the quieter words from the main loudness estimate.
// Still check those words for a closing gate, without flagging room tone.
const varying = clip({room: () => -72, speech: i =>
  i < 100 ? -43 : i < 130 ? -72 : i < 240 ? -56 : -25});
const gateCheck = thresh => analyze(varying, {gain: 12, gate: {on: true, thresh}}).warnings;
includes(gateCheck(-36), /cut off quiet/);
const smart = analyze(varying, {gain: 12, gate: {on: true, thresh: -36}, smartGate: true});
assert.ok(!smart.warnings.some(w => /cut off quiet/.test(w)));
assert.equal(option(smart, 'gate.thresh'), undefined);
assert.equal(option(analyze(quiet, {...defaults, smartGate:true}), 'gate.thresh'), undefined);
includes(analyzeProcessed(dry, chopped, {...defaults, smartGate:true}), /syllables/);
assert.ok(!gateCheck(-45).some(w => /cut off quiet/.test(w)));
function attenuate(from, to, dB) {
  const y = varying.slice();
  for (let i = from * rate; i < to * rate; i++) y[i] *= amp(-dB);
  return y;
}
includes(analyzeProcessed(varying, attenuate(6, 6.3, 25), defaults), /6\.0 s/);
assert.deepEqual(analyzeProcessed(varying, attenuate(5, 5.5, 25), defaults), []);
assert.deepEqual(analyzeProcessed(varying, attenuate(6, 6.04, 25), defaults), []);
assert.deepEqual(analyzeProcessed(varying, varying.map(x => x * .05), defaults), []);
includes(analyzeProcessed(dry, bright, defaults), /high frequencies/);
includes(analyzeProcessed(quiet, clipped), /full scale/);
const flatTops = dry.map(x => Math.max(-.06, Math.min(.06, x)) / 2);
includes(analyzeProcessed(dry, flatTops), /flat peaks/);
assert.deepEqual(analyzeProcessed(flatTops, flatTops.map(x => x * 2)), []);
includes(analyzeProcessed(dry, new Float32Array(dry.length)), /silent/);
includes(analyzeProcessed(dry, dry.slice(0, 4 * rate)), /ends early/);

const [a,b,c,d] = comparisonGains([dry, louder, softer, delayed]);
close(a, b * 2);
close(a, c / 3);
close(a, d * 2, .02);
// A short import containing only words should use the entire clip.
const words = dry.slice(3 * rate, 5 * rate);
const hot = louder.slice(3 * rate, 5 * rate);
assert.deepEqual(analyzeProcessed(words, hot, defaults, rate, false), []);
const [wordGain, hotGain] = comparisonGains([words, hot], rate, false);
close(wordGain, hotGain * 2);
includes(analyzeProcessed(words, compressed.slice(3 * rate, 5 * rate), defaults, rate, false), /compression/);
const [original, test, silentGain] = comparisonGains([quiet, clipped, new Float32Array(quiet.length)]);
assert.ok(test <= amp(-1));
assert.ok(original <= amp(12));
close(silentGain, 1);
assert.deepEqual(comparisonGains([]), []);
assert.deepEqual(comparisonGains([null, new Float32Array()]), [1, 1]);
const scaled = comparisonGains([dry, dry.map(x => x / 100)]);
close(scaled[1], amp(12));
close(scaled[0], scaled[1] / 100);
// Saved comparisons measure untrimmed, sample-aligned renders. The opening
// room, a uniform gain change and a short transient should never mark a dip.
for (const hz of [22050, 48000]) {
  const saved = new Float32Array(hz * 12);
  saved.fill(.0001, 0, hz * 3);
  saved.fill(.08, hz * 3, hz * 6);
  saved.fill(.012, hz * 6, hz * 9);
  saved.fill(.17, hz * 9);
  const same = reviewSaved(saved, saved.slice(), hz);
  assert.ok(same.identical);
  assert.deepEqual(same.dips, []);
  assert.ok(same.quiet.start >= 3 && same.quiet.start < 7 && same.quiet.end > 8);
  assert.ok(same.loud.start >= same.quiet.end && same.loud.end <= 12);
  const changed = saved.map(v => v * .25);
  changed.fill(0, 0, 3 * hz);
  changed.fill(0, 4 * hz, 4.08 * hz);
  const scaled = reviewSaved(saved, changed, hz);
  assert.equal(scaled.identical, false);
  assert.deepEqual(scaled.dips, []);
  close(scaled.gain, 20 * Math.log10(.25));
  for (let i = hz * 7; i < Math.round(hz * 7.4); i++) changed[i] *= amp(-25);
  changed.fill(.003, 7.2 * hz, 7.22 * hz);
  changed.fill(0, hz * 8, 8.2 * hz);
  const lost = reviewSaved(saved, changed, hz);
  assert.deepEqual(lost.quiet, same.quiet);
  assert.deepEqual(lost.loud, same.loud);
  assert.equal(lost.dips.length, 2);
  close(lost.dips[0].first, 7);
  close(lost.dips[0].last, 7.4);
  close(lost.dips[0].loss, 25);
  close(lost.dips[1].first, 8);
  assert.ok(lost.dips.every(d => d.start < d.first && d.last < d.end && d.end <= 12));
}
const flat = new Float32Array(22 * rate).fill(.02), muted = new Float32Array(flat.length);
const tail = flat.slice();
tail.fill(0, 21 * rate);
const long = reviewSaved(flat, tail, rate, false);
assert.equal(long.quiet, null);
assert.equal(long.loud, null);
assert.equal(long.dips[0].first, 21);
assert.equal(long.dips[0].end, 22);
assert.deepEqual(reviewSaved(muted, flat, rate, false).dips, []);
assert.equal(reviewSaved(flat, muted, rate, false).dips[0].start, 0);
assert.throws(() => reviewSaved(flat, muted.subarray(0, 24)));
assert.throws(() => reviewSaved(flat, tail.fill(NaN, tail.length - 1), rate, false));
console.log('Saved sound checks passed. Cues, gain compensation, sustained dips, silence and invalid audio.');
console.log('Voice analysis passed. Five rates, room and speech validation, gain, gate, suppression, brightness, dynamics, delay and playback matching.');

// A meter sees no PCM. Its peak/power values should still give the same gain,
// noise and conservative gate decisions as a Voice Lab take.
function metered(x, settings=defaults, hz=rate) {
  const frames=[];
  for (let i=0; i<Math.floor(x.length*50/hz); i++) {
    const start=Math.round(i*hz/50), end=Math.round((i+1)*hz/50);
    let p=0, pk=0;
    for (let j=start;j<end;j++) {p+=x[j]*x[j];pk=Math.max(pk,Math.abs(x[j]));}
    frames.push({p:p/(end-start),pk});
  }
  return analyzeMeter(frames.slice(0,150),frames.slice(150),settings);
}
for (const hz of [16000, 22050, 44100, 48000, 96000]) {
  const take=clip({hz,room:()=>-68,speech:i=>i<100?-35:i<155?-50:-30});
  const raw=analyze(take,defaults,hz), meter=metered(take,defaults,hz);
  assert.equal(raw.trusted,true);
  assert.ok(raw.quietAt>=5 && raw.quietAt<6);
  for(const key of ['valid','trusted','speech','noise','snr','gain','gate','peak','limited','gateSafe','voicedSeconds'])
    assert.equal(meter[key],raw[key],key);
  const adaptive=metered(take,{...defaults,smartGate:true},hz);
  assert.equal(adaptive.gateSafe,false);
  assert.equal(option(adaptive,'gate.thresh'),undefined);
}
for(const report of [silent,unstable,noisy,bump,overloaded,metered(faint),metered(clipped),metered(noise),
    metered(quiet.slice().fill(.06,3*rate)),metered(quiet,{...defaults, route:'guitar',guitar:{mute:false}}),
    analyzeMeter([],[]),analyzeMeter(Array(140).fill({pk:.01,p:.1}),Array(280).fill({pk:.02,p:1e-5})),
    analyzeMeter(Array(140).fill({pk:NaN,p:1e-5}),Array(280).fill({pk:.1,p:.005}))]){
  assert.equal(report.trusted,false,JSON.stringify(report));
  assert.ok(report.guidance || report.reason);
  assert.ok(!report.recommendations.some(r=>r.selected));
}
const near=quiet.slice();near[rate*3+2]=.97;
for(const report of [analyze(near),metered(near)]){
  assert.equal(report.trusted,false);
  assert.equal(report.clipCount,0);
  assert.match(report.guidance,/nearly/);
  assert.equal(report.peakAt,3);
}
const clicks=clip({room:()=>-71,speech:()=>-43});
for(const frame of [80,101,113,205,222])clicks[rate*3+960*frame]=.6;
for(const report of [analyze(clicks),metered(clicks)]){
  assert.equal(report.trusted,false);
  assert.match(report.guidance,/peak/);
  close(report.speech,-43);
  assert.ok(report.peakAfterGain<=-3);
}
const gentle=clip({room:()=>-71,speech:()=>-39});
gentle[rate*6]=amp(-17.9);
for(const report of [analyze(gentle,{...defaults,gain:19}),metered(gentle,{...defaults,gain:19})]){
  assert.equal(report.trusted,true);
  assert.equal(report.optionalTrim,true);
  assert.equal(report.gain,14.5);
  assert.ok(!report.recommendations.some(r=>r.selected));
}
assert.equal(option(analyze(quiet,{...defaults,denoise:{on:true,model:'df3',strength:'light'}}),'denoise.on'),undefined);
for(const hasRoom of [false,true]){
  const versions=[dry,softer,delayed,chopped,clipped.slice(0,dry.length),louder,new Float32Array(dry.length)];
  const incremental=createMatcher(rate,hasRoom), metrics=[];
  for(let i=0;i<versions.length;i++){
    metrics.push(incremental(versions[i]));
    assert.deepEqual(playbackGains(metrics),comparisonGains(versions.slice(0,i+1),rate,hasRoom));
  }
  metrics.splice(2,1);versions.splice(2,1);
  assert.deepEqual(playbackGains(metrics),comparisonGains(versions,rate,hasRoom));
}
console.log('Meter/PCM agreement, optional trim, quiet cue, noisy takes, peak protection and incremental playback matching passed.');

// Run the real audio worklet code against mock input buffers. Never open an
// audio endpoint or substitute the left microphone for a missing right one.
const fs=require('node:fs'),vm=require('node:vm'),path=require('node:path');
let Capture;
const fakeRate=8000;
vm.runInNewContext(fs.readFileSync(path.join(__dirname,'..','voice-capture.js'),'utf8'),{
  sampleRate:fakeRate,registerProcessor:(_,processor)=>Capture=processor,
  AudioWorkletProcessor:class {constructor(){this.messages=[];this.port={postMessage:data=>this.messages.push(data)};}}
});
const inputNode=(input,seconds=20)=>{
  const node=new Capture({processorOptions:{seconds}});
  node.port.onmessage({data:{arm:true,input}});
  return node;
};
const left=new Float32Array(fakeRate).fill(.5),right=new Float32Array(fakeRate).fill(-.25);
let node=inputNode(2);
assert.equal(node.process([[left]]),false);
assert.match(node.messages[0].error,/Input 2/);
for(const channel of [0,1,2]){
  const node=inputNode(channel);
  for(let i=0;i<7;i++)assert.equal(node.process([[left,right]]),true);
  node.port.onmessage({data:'finish'});
  const pcm=node.messages.at(-1).samples;
  assert.equal(pcm.length,fakeRate*7-Math.round(fakeRate*.65));
  assert.ok(pcm.every(x=>x===[.125,.5,-.25][channel]));
  assert.equal(node.process([[left,right]]),false);
}
for(const badInput of [[],[[left]],[[left,right.slice().fill(NaN)]]]){
  const node=inputNode(2);
  node.process([[left,right]]);
  assert.equal(node.process(badInput),false);
  assert.ok(node.messages.at(-1).error);
}
node=inputNode(0,8);
for(let i=0;i<9;i++)node.process([[left,right]]);
assert.equal(node.messages.at(-1).samples.length,8*fakeRate);
console.log('Capture channel isolation, discontinuity handling, early finish and cable duration passed.');
