// Run node tools/test_meter_browser.js with Playwright Chromium. All signals are synthetic.
// No getUserMedia, speakers, app port, saved settings or installed plugins are used.
'use strict';
const { chromium } = require('playwright');
const fs = require('node:fs');
const http = require('node:http');
const path = require('node:path');
const { once } = require('node:events');

async function main() {
  const root = path.join(__dirname, '..');
  const resources = {
    '/': '<!doctype html><script src="/meter-engine.js"></script>',
    '/meter-engine.js': fs.readFileSync(path.join(root, 'meter-engine.js')),
    '/meter-worklet.js': fs.readFileSync(path.join(root, 'meter-worklet.js'))
  };
  const server = http.createServer((req, res) => {
    const content = resources[req.url];
    res.writeHead(content ? 200 : 404, {'Content-Type': req.url === '/' ? 'text/html' : 'text/javascript'});
    res.end(content);
  });
  let browser;
  try {
    server.listen(0, '127.0.0.1');
    await once(server, 'listening');
    browser = await chromium.launch({args: ['--mute-audio', '--autoplay-policy=no-user-gesture-required']});
    const page = await browser.newPage();
    const errors = [];
    page.on('pageerror', e => errors.push(e.message));
    await page.goto('http://127.0.0.1:' + server.address().port + '/');
    const results = await page.evaluate(async () => {
      const check = (ok, reason) => { if (!ok) throw Error(reason); };
      const delay = ms => new Promise(resolve => setTimeout(resolve, ms));
      const wait = async (test, reason) => {
        const start = performance.now();
        while (!test()) {
          if (performance.now() - start > 4000) throw Error(reason);
          await delay(20);
        }
      };
      const ctx = new AudioContext({sampleRate: 48000});
      await ctx.resume();
      const buf = ctx.createBuffer(2, ctx.sampleRate * 2, ctx.sampleRate);
      buf.getChannelData(0).fill(.5);
      buf.getChannelData(1).fill(-.25);
      buf.getChannelData(1)[24000] = -1;
      const source = ctx.createBufferSource();
      source.buffer = buf;
      const analyser = ctx.createAnalyser(); // independent spectrum tap must survive meter release
      source.connect(analyser);
      const reports = [];
      const meter = MicMeter.connect(ctx, source, f => reports.push(f));
      check(await meter.ready === 'worklet', 'AudioWorklet did not initialize');
      await delay(200);
      source.start();
      await wait(() => reports.some(f => f.p === .25 && f.R.pk === 20 * Math.log10(.25)), 'Incorrect channel levels');
      // Hold the UI thread over the one-sample transient, then inspect all pending reports.
      const until = performance.now() + 650;
      while (performance.now() < until) { /* intentionally simulate a busy app */ }
      await wait(() => reports.some(f => f.clips), 'Single sample overload was lost');
      const hit = reports.find(f => f.clips);
      check(hit.pk === 0 && hit.R.pk === 0 && hit.L.pk < -6 && hit.clips === 1, 'Transient on wrong channel');
      check(reports.every((f, i) => !i || Math.abs(f.time - reports[i-1].time - .02) < 1e-8), 'Missing sample window');
      check(meter.latest.clipCount === 1 && meter.latest.peakHold === 0, 'Overload count or hold failed');
      meter.reset();
      check(meter.latest === null, 'Reset should clear the previous frame immediately');
      await wait(() => meter.latest?.p === .25, 'No fresh samples after reset');
      check(meter.latest.clipCount === 0 && meter.latest.peakHold < -6, 'Reset restored a cleared clip');
      meter.disconnect();
      const count = reports.length;
      await delay(80);
      check(reports.length === count && meter.mode === 'closed', 'Meter reported after disconnect');
      const signal = new Float32Array(analyser.fftSize);
      analyser.getFloatTimeDomainData(signal);
      check(signal.some(v => v !== 0), 'Spectrum tap was disconnected');
      source.stop();
      analyser.disconnect();
      await ctx.close();

      const next = new AudioContext({sampleRate: 44100});
      await next.resume();
      const mono = next.createBufferSource();
      mono.buffer = next.createBuffer(1, 4410, 44100);
      mono.buffer.getChannelData(0).fill(.25);
      mono.loop = true;
      mono.start();
      const m = MicMeter.connect(next, mono, () => {});
      check(await m.ready === 'worklet', 'Mono worklet did not initialize');
      await wait(() => m.latest?.p === .0625, 'Missing mono signal');
      check(m.latest.channels === 1 && m.latest.L.rms === m.latest.R.rms, 'Mono signal did not mirror');
      m.disconnect();
      const fastClose = MicMeter.connect(next, mono, () => { throw Error('Cancelled graph sent a frame'); });
      fastClose.disconnect();
      check(await fastClose.ready === 'closed', 'Opening was not cancelled');
      // Exercise the actual MediaStreamAudioSourceNode path with a synthetic stream.
      const bus = next.createMediaStreamDestination();
      const wave = next.createConstantSource();
      wave.offset.value = .25;
      wave.connect(bus); wave.start();
      const input = next.createMediaStreamSource(bus.stream);
      const live = MicMeter.connect(next, input, () => {});
      check(await live.ready === 'worklet', 'Stream worklet did not initialize');
      await wait(() => live.latest?.p > .058 && live.latest?.p < .067, 'Synthetic media stream failed');
      check(live.latest.channels === 2, 'Unexpected stream channel count');
      live.disconnect();
      wave.stop(); bus.stream.getTracks().forEach(track => track.stop());
      await next.close();
      return {reports: count, impulse: hit.clips};
    });
    delete resources['/meter-worklet.js']; // exercise a real module fetch failure
    await page.evaluate(async () => {
      const ctx = new AudioContext({sampleRate: 48000});
      await ctx.resume();
      const source = ctx.createBufferSource();
      source.buffer = ctx.createBuffer(1, 4800, 48000);
      source.buffer.getChannelData(0).fill(.125);
      source.loop = true; source.start();
      const handle = MicMeter.connect(ctx, source, () => {});
      if (await handle.ready !== 'fallback') throw Error('Missing module did not use fallback');
      for (let i = 0; i < 100 && handle.latest?.p !== .015625; i++)
        await new Promise(resolve => setTimeout(resolve, 20));
      if (handle.latest?.p !== .015625 || handle.latest.channels !== 1) throw Error('Incorrect fallback reading');
      handle.reset();
      if (handle.latest !== null) throw Error('Fallback failed to clear');
      for (let i = 0; i < 100 && !handle.latest; i++)
        await new Promise(resolve => setTimeout(resolve, 20));
      if (handle.latest?.p !== .015625 || handle.latest.clipCount) throw Error('Fallback failed to resume');
      handle.disconnect();
      await ctx.close();
    });
    if (errors.length) throw Error(errors.join('\n'));
    console.log('Browser meter passed. Stereo, main-thread stall, mono, teardown and blocked module.', results);
  } finally {
    if (browser) await browser.close();
    server.close();
  }
}
main().catch(error => { console.error(error); process.exitCode = 1; });
