'use strict';
const assert=require('node:assert/strict');
const {compare}=require('../call-check.js');
const rate=48000;
function speech(seed) {
  const samples=new Float32Array(8*rate);
  let gain=0;
  for(let i=0;i<samples.length;i++) {
    if(i%5760===0) {
      seed=(seed*16807)%2147483647;
      gain=.002+.2*(seed/2147483647)**2;
    }
    samples[i]=gain*Math.sin(i*Math.PI/120);
  }
  return samples;
}
const a=speech(31);
const b=new Float32Array(9*rate);
b.set(a.map(v=>v*.5),rate);
b.fill(0,rate*4,rate*4.26);
const before=a.slice();
const c=compare(a,b);
assert.equal(c.lag,50);
assert.equal(c.duration,8);
assert.ok(Math.abs(c.delta+6.02)<.01);
assert.ok(c.dips.some(d=>Math.abs(d.at-3)<.1));
assert.equal(compare(b,a).lag,-50);
// Soft speech 25 dB below the loudest phrase, surrounded by natural pauses.
const soft=a.slice();
for(let i=3*rate;i<3.4*rate;i++)soft[i]=.009*Math.sin(i*Math.PI/120);
const received=soft.slice();
received.fill(0,3*rate,3.4*rate);
assert.ok(compare(soft,received).dips.some(d=>Math.abs(d.at-3)<.08));
assert.deepEqual(compare(soft,soft).dips,[]);
assert.ok(c.gains.every((g,i)=>g*c.peaks[i]<=.841));
assert.deepEqual(a,before);
assert.throws(()=>compare(a,speech(101)),/No clear match/);
assert.throws(()=>compare(a,new Float32Array(4*rate)),/pauses/);
assert.throws(()=>compare(a,b.slice(0,rate)),/2 to 20/);
assert.throws(()=>compare(a,b.fill(NaN,200,201)),/2 to 20/);
console.log('Call comparison passed for offset, gain, missing audio, unrelated clips, invalid samples, duration and silence.');
