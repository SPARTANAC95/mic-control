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
const state = {ffmpeg:true, versions, names, effects:{}, jobs:{}, clips:[clip]};

// A short WAV that Chromium's decoder can open. Silence exercises the zero-data graph.
const raw = Buffer.alloc(44 + 8000 * 8 * 2);
raw.write('RIFF'); raw.writeUInt32LE(raw.length-8, 4); raw.write('WAVEfmt ', 8);
raw.writeUInt32LE(16,16); raw.writeUInt16LE(1,20); raw.writeUInt16LE(1,22);
raw.writeUInt32LE(8000,24); raw.writeUInt32LE(16000,28); raw.writeUInt16LE(2,32); raw.writeUInt16LE(16,34);
raw.write('data',36); raw.writeUInt32LE(raw.length-44,40);

(async () => {
  const browser = await chromium.launch({args:['--mute-audio']});
  try {
    const page = await browser.newPage();
    page.setDefaultTimeout(5000);
    const errors = [], holds = [];
    let broken = true, denyPlay = true, adds = 0;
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
      if (url.startsWith('/player/clip/')) return broken && url.endsWith('night.flac')
        ? reply({},404) : route.fulfill({contentType:'audio/wav', body:raw});
      if (url === '/api/player/state') return reply(state);
      if (url === '/api/ping') return reply({soundMode:'night', soundHeld:false});
      if (url === '/api/player/listen') {
        const body = req.postDataJSON();
        holds.push(body);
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
    await page.goto('http://127.0.0.1:47827/player');
    await page.waitForSelector('[data-retry]');
    broken = false;
    await page.click('[data-retry]');
    await page.waitForSelector('#play:enabled');
    assert.doesNotMatch(await page.innerText('#stats'), /NaN|Loading/);
    for (const width of [360, 390, 768, 930, 1120, 1240]) {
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
      assert.doesNotMatch(await page.innerText('#stats'), /LUFS|NaN|dB/);
    }
    await page.click('#reveal');
    assert.match(await page.innerText('#stats'), /LUFS/);
    await page.click('#play');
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
    page.once('dialog', d => d.accept('Renamed'));
    await page.click('#rename');
    await page.waitForFunction(() => document.querySelector('#clipName').textContent === 'Renamed');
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
    await page.click('[data-cancel]');
    await page.waitForSelector('[data-cancel]', {state:'detached'});
    assert.deepEqual(errors,[]);
    console.log('Sound Modes Player browser regressions passed.');
  } finally { await browser.close(); }
})().catch(error => { console.error(error); process.exitCode = 1; });
