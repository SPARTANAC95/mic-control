// Run with "node tools/player_smoke.js" and Playwright installed. No server or speakers needed.
const { chromium } = require('playwright');
const assert = require('node:assert/strict');
const path = require('node:path');

const root = path.join(__dirname, '..');
const names = {original:'Original', movie:'Movie', night:'Night', game:'Game',
  competitive:'Competitive', voice:'Voice', music:'Music'};
const versions = Object.keys(names);
const clip = {id:'abcd12345678', name:'Demo', source:'A'.repeat(100) + '.wav', length:8, start:0,
  versions:Object.fromEntries(versions.map((v,i) => [v, {lufs:-24+i, lra:3}])),
  curve:{step:0.5, values:Object.fromEntries(versions.map(v => [v, [-70,-70,-70,-70]]))}};
const state = {libraryVersion:"initial", ffmpeg:true, versions, names, effects:{}, jobs:{}, clips:[clip]};

// Silence exercises the zero-data graph. Decode real WAVs in Chromium at the player's rate.
function silentWave(seconds, channels=1) {
  const rate = 8000, frame = channels * 2;
  const raw = Buffer.alloc(44 + rate * seconds * frame);
  raw.write('RIFF'); raw.writeUInt32LE(raw.length-8, 4); raw.write('WAVEfmt ', 8);
  raw.writeUInt32LE(16,16); raw.writeUInt16LE(1,20); raw.writeUInt16LE(channels,22);
  raw.writeUInt32LE(rate,24); raw.writeUInt32LE(rate*frame,28); raw.writeUInt16LE(frame,32); raw.writeUInt16LE(16,34);
  raw.write('data',36); raw.writeUInt32LE(raw.length-44,40);
  return raw;
}
const raw = silentWave(8);
const long = {...clip, id:'cdef12345678', name:'Long scene', length:180};
const longWave = silentWave(180, 2);

(async () => {
  const browser = await chromium.launch({args:['--mute-audio','--use-fake-device-for-media-stream']});
  try {
    const page = await browser.newPage();
    page.setDefaultTimeout(5000);
    const errors = [], holds = [], reads = [], syncs = [];
    let broken = true, misaligned = false, denyPlay = true, adds = 0;
    let unconfirmed = false, delayHold = false, releaseHold, delayRead = false, releaseRead;
    page.on('pageerror', e => errors.push(e.message));
    await page.addInitScript(() => {
      window.AudioContext = class extends AudioContext {
        constructor(options) { super({...options, sinkId: {type:'none'}}); }
      };
    });
    await page.route('**/*', async route => {
      const req = route.request();
      const url = new URL(req.url()).pathname;
      const reply = (json, status = 200) => route.fulfill({json, status});
      if (url === '/player') return route.fulfill({path:path.join(root,'player.html')});
      if (/^\/fonts\/Lexend(Exa)?\.ttf$/.test(url)) return route.fulfill({path:path.join(root,url)});
      if (url.startsWith('/player/clip/')) {
        const revision = new URL(req.url()).searchParams.get('rev');
        reads.push({url, revision});
        if (delayRead && url.endsWith('night.flac')) {
          delayRead = false;
          await new Promise(resolve => { releaseRead = resolve; });
        }
        if (broken && url.endsWith('night.flac')) return reply({},404);
        if (misaligned && url.endsWith('voice.flac'))
          return route.fulfill({contentType:'audio/wav', body:silentWave(7)});
        return route.fulfill({contentType:'audio/wav', body:url.includes(long.id) ? longWave : raw});
      }
      if (url === '/api/player/sync') {
        const version = req.postDataJSON().libraryVersion;
        syncs.push(version);
        return reply(version === state.libraryVersion ? {libraryVersion:version, jobs:state.jobs} : state);
      }
      if (url === '/api/player/state') return reply(state);
      if (url === '/api/ping') return reply({soundMode:'night', soundHeld:false});
      if (url === '/api/player/listen') {
        const body = req.postDataJSON();
        holds.push(body);
        if (delayHold && body.on) {
          delayHold = false;
          await new Promise(resolve => { releaseHold = resolve; });
        }
        if (unconfirmed && body.on) return reply({mode:'night', held:false});
        return denyPlay && body.on ? reply({error:'Could not pause live mode'},400)
          : reply({mode:'night', held:body.on});
      }
      if (url === '/api/player/pick') return reply({path:'demo.wav', name:'Demo', duration:70, codec:'wav'});
      if (url === '/api/player/add') {
        adds++;
        await new Promise(resolve => setTimeout(resolve,100));
        state.jobs['12345678abcd'] = {step:'Waiting', name:'New clip', progress:0};
        return reply(state);
      }
      if (url === '/api/player/delete') return reply({error:'Disk full'},400);
      if (url === '/api/player/cancel') {
        state.jobs = {};
        return reply(state);
      }
      if (url === '/api/player/rename') { clip.name = req.postDataJSON().name; return reply(state); }
      return route.abort();
    });
    await page.goto('http://127.0.0.1:47934/player');
    await page.waitForSelector('[data-retry]');
    broken = false;
    await page.click('[data-retry]');
    await page.waitForSelector('#play:enabled');
    assert.doesNotMatch(await page.innerText('#stats'), /NaN|Loading/);
    // No gain boost for a silent measurement, no gain above true-peak headroom,
    // and no fabricated measurements when one version is damaged.
    await page.click('[data-v="movie"]');
    const gainChecks = await page.evaluate(() => {
      const saved = clip.versions.movie;
      clip.versions.movie = {lufs:-70, peak:-70, lra:0};
      const silence = levelGain('movie');
      clip.versions.movie = {lufs:-40, peak:-1, lra:3};
      const gain = 20 * Math.log10(levelGain('movie'));
      const limited = stats().includes('limited');
      delete clip.versions.movie;
      render();
      const missing = stats().includes('unavailable') && document.querySelector('#matchTg').disabled;
      clip.versions.movie = saved;
      render();
      return {silence, gain, limited, missing};
    });
    assert.equal(gainChecks.silence, 1);
    assert.ok(Math.abs(gainChecks.gain - 1) < .001);
    assert.ok(gainChecks.limited && gainChecks.missing);
    const movieButton = await page.locator('.mode[data-v=movie]').elementHandle();
    await page.keyboard.press('3');
    assert.equal(await movieButton.evaluate(el => el.isConnected), true);
    assert.equal(await page.locator('.mode[aria-pressed=true]').count(), 1);
    assert.equal(await page.evaluate(() => document.activeElement.dataset.v), 'night');
    await page.keyboard.press('a');
    assert.equal(await page.evaluate(() => document.activeElement.dataset.v), 'movie');
    await page.keyboard.press('1');
    for (const width of [320, 360, 390, 521, 610, 768, 901, 930, 1120, 1171, 1221, 1240]) {
      await page.setViewportSize({width,height:820});
      const overflows = await page.evaluate(() => [...document.querySelectorAll('main, .clip-row, .clips, .mode, .modes')]
        .filter(el => el.scrollWidth > el.clientWidth + 1).map(el => el.className));
      assert.deepEqual(overflows, [], 'Overflow at ' + width + ': ' + overflows);
    }
    await page.click('#matchTg');
    await page.click('#blindTg');
    for (const key of ['1','2','3','4','5','6','7']) {
      await page.keyboard.press(key);
      assert.equal(await page.isVisible('#legendNow'), false);
      assert.equal(await page.isDisabled('#compare'), true);
      assert.doesNotMatch(await page.innerText('#stats'), /LUFS|NaN|dB/);
    }
    await page.click('#reveal');
    assert.match(await page.innerText('#stats'), /LUFS/);
    await page.focus('.mode[aria-pressed=true]');
    await page.keyboard.press('Space');
    await page.waitForFunction(() => document.querySelector('#toast').textContent.includes('Could not pause'));
    assert.equal(await page.getAttribute('#play','aria-label'),'Play');
    denyPlay = false;
    await page.click('#play');
    await page.waitForSelector('[aria-label="Pause"]');
    await page.click('#fwd');
    await page.waitForFunction(() => document.querySelector('#time').textContent.startsWith('0:05'));
    await page.click('#play');
    await page.waitForFunction(() => document.querySelector('#live').textContent.includes('Night'));
    assert.deepEqual(holds.map(h => h.on), [true,false,true,false]);
    assert.ok(holds[0].session && holds.every(h => h.session === holds[0].session));
    await page.keyboard.press('b'); // end the blind test
    await page.keyboard.press('l');
    await page.keyboard.press('1');
    await page.keyboard.press('2');
    assert.equal(await page.evaluate(() => active === 'movie' && levelGain('movie') < 1), true);
    const graph = await page.locator('#cv').boundingBox();
    const x = fraction => graph.x + 44 + fraction * (graph.width - 58);
    const y = graph.y + graph.height/2;
    async function drag(from, to) {
      await page.mouse.move(x(from), y);
      await page.mouse.down();
      await page.mouse.move(x(to), y, {steps:6});
      await page.mouse.up();
    }
    await drag(.25, .5);
    assert.equal(await page.isVisible('#region'), true);
    await drag(.5, .32); // trim a handle
    let region = await page.evaluate(() => ({...loop}));
    assert.ok(Math.abs(region.start - 2) < .02 && Math.abs(region.end - 2.56) < .02);
    await page.click('#play');
    await page.waitForFunction(() => playing && ctx.currentTime - startedAt > loop.end + .08);
    const origin = await page.evaluate(() => startedAt);
    assert.equal(await page.evaluate(() => Object.values(nodes).every(({src}) =>
      src.loop && src.loopStart === loop.start && src.loopEnd === loop.end)), true);
    await page.keyboard.press('a');
    assert.equal(await page.evaluate(() => active), 'original');
    await page.click('#compare');
    assert.equal(await page.evaluate(() => active), 'movie');
    assert.equal(await page.evaluate(() => startedAt), origin);
    assert.equal(await page.evaluate(() => position() >= loop.start && position() < loop.end), true);
    await page.click('#play');
    await page.waitForFunction(() => !playing && document.querySelector('#live').textContent.includes('Night'));
    assert.deepEqual(holds.slice(4).map(h => h.on), [true,false]);
    // Keep only the latest intention while a live-mode request is pending.
    // A cancelled rapid Play must never re-pause the system output later.
    const rapid = holds.length;
    delayHold = true;
    const started = page.waitForRequest('**/api/player/listen');
    await page.click('#play'); await started;
    await page.evaluate(() => {
      for (let i = 0; i < 5; i++) { pause(); play(); }
      pause();
    });
    assert.ok(releaseHold); releaseHold();
    await page.evaluate(() => pendingListen);
    assert.deepEqual(holds.slice(rapid).map(h => h.on), [true,false]);
    assert.equal(await page.evaluate(() => !playing && !starting && !holdOutstanding), true);
    unconfirmed = true;
    await page.evaluate(() => play());
    assert.equal(await page.evaluate(() => playing || starting), false, 'Missing hold cannot start playback');
    await page.evaluate(() => pendingListen);
    assert.match(await page.innerText('#toast'), /confirm/);
    unconfirmed = false;
    await page.keyboard.press('r');
    assert.equal(await page.isVisible('#region'), false);
    await page.keyboard.press('r');
    assert.equal(await page.isVisible('#region'), true);
    await page.keyboard.press('Escape');
    assert.equal(await page.isVisible('#clearLoop'), false);
    await page.mouse.click(x(.125), y);
    await page.keyboard.press('i');
    await page.mouse.click(x(.75), y);
    await page.keyboard.press('o');
    region = await page.evaluate(() => ({...loop}));
    assert.ok(Math.abs(region.start - 1) < .02 && Math.abs(region.end - 6) < .02);
    await page.mouse.click(x(.85), y);
    assert.equal(await page.isVisible('#region'), false);
    const beforeRename = reads.length;
    page.once('dialog', d => d.accept('Renamed'));
    await page.click('#rename');
    await page.waitForFunction(() => document.querySelector('#clipName').textContent === 'Renamed');
    assert.equal(reads.length, beforeRename);
    page.once('dialog', d => d.accept());
    await page.click('[data-del]');
    await page.waitForFunction(() => document.querySelector('#toast').textContent.includes('Disk full'));
    assert.equal(await page.innerText('#clipName'),'Renamed');
    await page.click('#addBtn');
    await page.click('#pickBtn');
    await page.waitForSelector('#goBtn:enabled');
    for (const bad of ['','1::2','3:62','1:2:3:4','-1']) {
      await page.fill('#startIn',bad);
      await page.click('#goBtn');
      assert.match(await page.innerText('#formError'), /start time/);
    }
    await page.fill('#startIn','0:05');
    await page.fill('#lenIn','181');
    await page.click('#goBtn');
    assert.match(await page.innerText('#formError'), /180/);
    await page.fill('#lenIn','30');
    await page.evaluate(() => { const go = document.querySelector('#goBtn'); go.click(); go.click(); });
    await page.waitForSelector('[data-cancel]');
    assert.equal(adds,1);
    const syncStart = syncs.length;
    const originalButton = await page.locator('.clip[aria-current=true]').elementHandle();
    const cancelButton = await page.locator('[data-cancel]').elementHandle();
    state.jobs['12345678abcd'].progress = .42;
    await page.evaluate(() => poll());
    assert.equal(syncs[syncStart], state.libraryVersion);
    assert.match(await page.innerText('.job'), /42%/);
    assert.equal(await originalButton.evaluate(el => el.isConnected), true);
    assert.equal(await cancelButton.evaluate(el => el.isConnected), true);
    await page.click('[data-cancel]');
    await page.waitForSelector('[data-cancel]', {state:'detached'});
    // Visiting a cached clip and renaming it must not cause another decode.
    const other = {...clip, name:'Other clip', id:'deadbeef0000'};
    state.clips.push(other, long);
    state.libraryVersion = 'added';
    await page.evaluate(() => poll());
    await page.click('[data-clip="' + other.id + '"]');
    await page.waitForSelector('#play:enabled');
    const rows = await page.evaluate(() => {
      let reads = 0;
      const item = S.clips[0];
      const source = item.source;
      Object.defineProperty(item,'source',{configurable:true,get(){ reads++; return source; }});
      for (let i=0;i<12;i++) select(i%2 ? 'original' : 'movie');
      Object.defineProperty(item,'source',{configurable:true,writable:true,value:source});
      return reads;
    });
    assert.equal(rows, 0, 'Mode switches should not rebuild an unchanged library');
    const beforeCache = reads.length;
    await page.click('[data-clip="' + clip.id + '"]');
    await page.waitForSelector('#play:enabled');
    assert.equal(reads.length, beforeCache);
    assert.equal(await page.evaluate(() => cacheSize > 0 && cacheSize <= cacheLimit), true);
    state.libraryVersion = 'rerendered';
    clip.revision = '1234567890ab';
    await page.evaluate(() => poll());
    await page.waitForSelector('#play:enabled');
    assert.deepEqual(reads.slice(beforeCache).map(r => r.revision), versions.map(() => clip.revision));

    // The longest clip keeps two stereo versions, including after a third one is auditioned.
    await page.keyboard.press('2');
    await page.keyboard.press('1');
    const beforeLong = reads.length;
    await page.click('[data-clip="' + long.id + '"]');
    await page.waitForSelector('#play:enabled', {timeout:20000});
    assert.equal(reads.length, beforeLong + 2);
    assert.equal(await page.evaluate(() => cacheSize), 0);
    const pcmBytes = () => page.evaluate(() => Object.values(buffers).reduce((n,b) => n + bytes(b), 0));
    const retained = await pcmBytes();
    assert.equal(retained, 2 * 180 * 48000 * 2 * 4);
    await page.click('#play');
    await page.waitForFunction(() => playing);
    const originalClock = await page.evaluate(() => startedAt);
    delayRead = true;
    const pendingRead = page.waitForRequest('**/night.flac?*');
    await page.keyboard.press('3');
    await pendingRead;
    await page.keyboard.press('3');
    assert.ok(releaseRead); releaseRead();
    await page.waitForFunction(() => active === 'night', {}, {timeout:20000});
    assert.equal(await pcmBytes(), retained);
    await page.keyboard.press('a');
    assert.equal(await page.evaluate(() => active === 'original' && playing), true);
    assert.equal(await page.evaluate(() => startedAt), originalClock);
    assert.equal(reads.length, beforeLong + 3);
    await page.click('#play');
    await page.waitForFunction(() => ctx.state === 'suspended');

    // A bad channel length must never drift out of phase or poison the next retry.
    misaligned = true;
    await page.click('[data-clip="' + clip.id + '"]');
    await page.waitForSelector('[data-retry]');
    assert.match(await page.innerText('#stats'), /differ in length/);
    assert.equal(await page.isDisabled('#play'), true);
    misaligned = false;
    await page.click('[data-retry]');
    await page.waitForSelector('#play:enabled');
    assert.equal(await page.evaluate(() => Object.keys(buffers).length), 7);
    // Leaving immediately after pausing must still release live processing.
    await page.click('#play');
    await page.waitForFunction(() => playing);
    const released = page.waitForRequest(req => req.url().endsWith('/api/player/listen') &&
      !req.postDataJSON().on && req.postDataJSON().session === holds[0].session);
    await page.evaluate(() => {
      pause();
      window.dispatchEvent(new PageTransitionEvent('pagehide', {persisted:true}));
    });
    await released;
    assert.ok(await page.evaluate(() => !playing && !starting && !holdOutstanding));
    await page.evaluate(() => window.dispatchEvent(new PageTransitionEvent('pageshow', {persisted:true})));
    await page.waitForSelector('[aria-label="Play"]:enabled');
    state.clips = [];
    state.libraryVersion = 'cleared';
    await page.evaluate(() => poll());
    assert.equal(await page.isVisible('#empty'), true);
    assert.equal(await page.evaluate(() => cacheSize === 0 && duration() === 0), true);
    assert.deepEqual(errors,[]);
    console.log(`Three-minute stereo clip: ${retained} decoded bytes retained, two initial reads.`);
    console.log('Sound Modes Player browser regressions passed.');
  } finally { await browser.close(); }
})().catch(error => { console.error(error); process.exitCode = 1; });
