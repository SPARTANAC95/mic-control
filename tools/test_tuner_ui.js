// Run with node tools/test_tuner_ui.js and Playwright Chromium installed.
// All requests are fulfilled in memory. No mic, speakers or running app needed.
'use strict';
const {chromium} = require('playwright');
const assert = require('node:assert/strict');
const path = require('node:path');

const html = '<!doctype html><meta charset="utf-8"><style>@font-face{font-family:Lexend;src:url("/fonts/Lexend.ttf")}' +
  '*{box-sizing:border-box}body{background:#0b0e13;margin:0}</style><link rel="stylesheet" href="/tuner.css">' +
  '<main id="tuner"></main><script src="/tuner.js"></script>';
async function run() {
  const browser = await chromium.launch({ args:['--mute-audio', '--use-fake-device-for-media-stream'] });
  try {
    const page = await browser.newPage({viewport:{width:1024,height:400}});
    const errors = [];
    page.on('pageerror', e => errors.push(e.message));
    await page.route('**/*', route => {
      const file = new URL(route.request().url()).pathname.slice(1);
      if (!file) return route.fulfill({contentType:'text/html', body:html});
      if (/^(tuner(-worker)?\.js|tuner\.css|fonts\/Lexend\.ttf)$/.test(file))
        return route.fulfill({path:path.resolve(__dirname, '..', file)});
      return route.abort();
    });
    await page.goto('https://tuner.test/');
    await page.evaluate(() => {
      window.micRequests = 0;
      navigator.mediaDevices.getUserMedia = () => { ++window.micRequests; throw Error('Mic requested'); };
      const ctx = window.audio = new AudioContext();
      const osc = window.wave = ctx.createOscillator();
      osc.frequency.value = 110;
      const volume = window.amplifier = ctx.createGain();
      volume.gain.value = .14;
      const dest = ctx.createMediaStreamDestination();
      osc.connect(volume).connect(dest);
      osc.start();
      const source = window.source = ctx.createMediaStreamSource(dest.stream);
      window.releases = 0;
      window.tunerUI = GuitarTuner.mount(document.querySelector('#tuner'), {
        async onStart(attach) {
          if (window.deny) return false;
          window.attach = attach;
          if (window.pending) await new Promise(resolve => {window.ready = resolve;});
          await ctx.resume();
          return attach(ctx,source);
        },
        onStop() { window.releases++; }
      });
    });
    const show = async label => {
      if (process.env.TUNER_SHOT) await page.locator('#tuner').screenshot({path:process.env.TUNER_SHOT + label + '.png'});
    };
    const start = page.locator('.gt-start'), strings = page.locator('.gt-strings button');
    const reference = page.getByLabel('Reference frequency'), tuning = page.getByLabel('Guitar tuning');
    const note = (name, action) => page.waitForFunction(([n,a]) =>
      document.querySelector('.gt-note').textContent === n && document.querySelector('.gt-action').textContent === a,
      [name,action], {timeout:3500});
    await page.evaluate(() => document.fonts.ready);
    assert.equal(await reference.inputValue(),'440');
    assert.match(await strings.nth(1).innerText(), /82\.4 Hz/);
    assert.equal(await page.evaluate(() => tunerUI.setSource(audio,source)),false);
    assert.equal(page.workers().length,0);
    await page.evaluate(() => tunerUI.setGuitar(false,false));
    assert.match(await page.locator('.gt-hint').innerText(), /Enable Guitar/);
    await page.evaluate(() => tunerUI.setGuitar(true,true));
    assert.match(await page.locator('.gt-hint').innerText(), /Unmute Guitar/);
    await page.evaluate(() => tunerUI.setGuitar(true,false));
    await show('idle');
    await start.click();
    await note('A2','In tune');
    assert.equal(page.workers().length,1);
    await show('live');
    assert.equal(await strings.nth(2).evaluate(b => b.classList.contains('gt-detected')),true);
    await page.evaluate(() => { wave.frequency.value = 109; });
    await note('A2','Tune up');
    await page.evaluate(() => { wave.frequency.value = 112; });
    await note('A2','Tune down');
    await strings.nth(1).click();
    await note('E2','Check string');
    assert.equal(await page.locator('.gt-strings [aria-pressed=true]').count(), 1);
    assert.equal(await strings.nth(1).getAttribute('aria-pressed'), 'true');
    assert.equal(await page.locator('.gt-detected').count(), 0);
    assert.match(await page.locator('.gt-hz').innerText(), /^A2/);
    await tuning.selectOption({label:'Drop D'});
    await note('D2','Check string');
    await page.evaluate(() => { wave.frequency.value = 73.416; });
    await note('D2','In tune');
    assert.equal(await strings.nth(1).evaluate(b => b.classList.contains('gt-detected')),true);
    await page.evaluate(() => audio.suspend());
    await note('D2','Listening');
    assert.equal(await page.locator('.gt-detected').count(), 0);
    await page.evaluate(() => audio.resume());
    await note('D2','In tune');
    await reference.selectOption('432');
    await note('D2','Tune down');
    await tuning.selectOption({label:'Half step down'});
    await note('E♭2','Tune up');
    // Exercise a four-digit frequency with an accidental and a large delta.
    await page.evaluate(() => { wave.frequency.value = 1088.6; });
    await note('E♭2','Check string');
    assert.match(await page.locator('.gt-hz').innerText(), /^D♭6/);
    for (const width of [1200, 940, 852, 768, 590, 480, 401, 400, 360, 320, 290, 240]) {
      await page.setViewportSize({width,height:450});
      const overflow = await page.evaluate(() => [...document.querySelectorAll('body,main,.gt-frame,.gt-panel,.gt-strings button,.gt-readout')]
        .filter(el => el.scrollWidth > el.clientWidth+1).map(el => el.className));
      assert.deepEqual(overflow,[],width + 'px overflow in ' + overflow);
      if ([768,320].includes(width)) await show(width);
    }
    await strings.first().click();
    await page.evaluate(() => { amplifier.gain.value = 0; });
    await note('—','Listening');
    await page.evaluate(() => { tunerUI.setVisible(false); });
    await note('—','Off');
    assert.equal(page.workers().length,0);
    await start.click();
    assert.equal(await page.evaluate(() => tunerUI.active), false);
    await page.evaluate(() => { tunerUI.setVisible(true); window.deny = true; });
    await start.click();
    await note('—','Unavailable');
    await page.evaluate(() => { window.deny = false; window.pending = true; });
    await start.click();
    assert.equal(await start.textContent(),'Cancel');
    await page.evaluate(() => { window.staleAttach = window.attach; });
    await start.click();
    await page.evaluate(() => { window.ready(); });
    await note('—','Off');
    assert.equal(await page.evaluate(() => window.releases),3);
    await page.evaluate(() => { window.pending = false; amplifier.gain.value = .14; wave.frequency.value = 432; });
    await start.click();
    await note('A4','In tune');
    assert.equal(await page.evaluate(() => window.staleAttach(audio,source)), false);
    await page.evaluate(() => { tunerUI.stop(); });
    await note('—','Off');
    assert.equal(await page.evaluate(() => window.releases),3);
    await start.click();
    await note('A4','In tune');
    await start.click();
    await note('—','Off');
    assert.equal(await page.evaluate(() => window.releases),4);
    await page.evaluate(() => { window.pending = true; });
    await start.click();
    await page.evaluate(() => { tunerUI.setVisible(false); window.ready(); });
    await note('—','Off');
    assert.equal(await page.evaluate(() => window.releases),5);
    assert.equal(page.workers().length,0);
    // Closing the context while live must release its own worker exactly once.
    await page.evaluate(() => { tunerUI.setVisible(true); window.pending = false; });
    await start.click();
    await note('A4','In tune');
    await page.evaluate(() => audio.close());
    await note('—','Unavailable');
    assert.equal(await page.evaluate(() => window.releases),6);
    assert.equal(await page.evaluate(() => tunerUI.active),false);
    assert.equal(await start.getAttribute('aria-pressed'), 'false');
    assert.equal(await page.evaluate(() => source.mediaStream.active), true);
    assert.equal(await page.evaluate(() => window.micRequests),0);
    await page.reload();
    await page.evaluate(() => GuitarTuner.mount(document.querySelector('#tuner'),{}));
    assert.equal(await reference.inputValue(),'432');
    assert.equal(await tuning.inputValue(),'Half step down');
    assert.deepEqual(errors,[]);
    console.log('Tuner UI passed: synthetic MediaStream, note and cents, setup, cancel, visibility, 12 widths, saved settings.');
  } finally {
    await browser.close();
  }
}
run().catch(error => { console.error(error); process.exitCode = 1; });
