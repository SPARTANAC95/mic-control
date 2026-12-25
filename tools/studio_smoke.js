// Synthetic devices only. Run on the isolated server, as in tools/ui_smoke.js.
async page => {
  if (new URL(page.url()).port !== '47827') throw Error('Use the isolated server.');
  const errors = [];
  page.on('pageerror', e => errors.push(e.message));
  const check = (result, message) => { if (!result) throw Error(message); };
  const read = () => page.evaluate(async () => (await fetch('/api/state')).json());
  const idle = () => page.waitForFunction(() => !document.querySelector('.app').inert);
  await page.addInitScript(() => {
    window.media = { tracks: [], delay: false, playCount: 0 };
    Object.defineProperty(navigator, 'mediaDevices', { value: {
      async enumerateDevices() {
        return [{kind:'audioinput', deviceId:'mock', label:'Analogue 1 + 2 (Focusrite USB Audio)'}];
      },
      async getUserMedia() {
        if (media.delay) await new Promise(r => { media.release = r; });
        const ctx = new AudioContext(), test = ctx.createMediaStreamDestination().stream;
        const track=test.getAudioTracks()[0], format=track.getSettings();
        track.getSettings=()=>({...format,deviceId:"mock"});
        media.tracks.push(...test.getTracks());
        window.addEventListener('pagehide', () => ctx.close());
        return test;
      }
    } });
    HTMLMediaElement.prototype.play = () => { media.playCount++; return Promise.reject(Error('Silent test')); };
  });
  await page.reload(); await idle();
  await page.click('[data-go=mic]');
  const twoClicks = await page.evaluate(() => {
    const presets = document.querySelectorAll('#micBuiltins button');
    presets[0].click();
    const before = JSON.stringify(cur);
    presets[1].click();
    document.querySelector('#undoBtn').click();
    return JSON.stringify(cur) === before;
  });
  check(twoClicks, 'Undo merged separate preset clicks');
  await page.evaluate(() => {
    document.querySelector('#micBuiltins button:nth-child(2)').click();
    document.querySelector('[data-go=sound]').click();
    document.querySelector('#modeGrid [aria-pressed=false]').click();
  });
  await idle();
  check(await page.evaluate(() => document.querySelector('#micBuiltins button:nth-child(2)').getAttribute('aria-pressed') === 'true'),
    'Selecting an output mode dropped the pending mic edit');
  await page.click('[data-go=mic]');
  await page.click('#revertBtn'); await idle();
  await page.click('#micRack .add-fx');
  await page.click('[data-p=supermassive]');
  await page.evaluate(() => {
    document.querySelector('#micRack [data-a=del]').click();
    document.querySelector('#applyBtn').click();
  });
  await idle();
  check((await read()).applied.rack.length === 0, 'Apply kept a removed effect');
  await page.fill('#micPresetName','Temporary test preset');
  await page.click('#micSave');
  await page.click('#micCustom .del');
  await page.click('#toast button');
  await page.locator('#micCustom .pitem').filter({hasText:'Temporary test preset'}).waitFor();
  await page.click('#micCustom .del');
  await page.evaluate(() => media.delay = true);
  await page.click('#autoLevelBtn'); await page.click('[data-w=start]');
  await page.waitForFunction(() => !!media.release);
  await page.keyboard.press('Escape');
  await page.evaluate(() => { media.delay = false; media.release(); });
  await page.waitForFunction(() => media.tracks.length && media.tracks.every(t => t.readyState === 'ended'));
  await idle();
  check(!(await read()).bypass, 'Cancelled mic request still bypassed the effects');
  check(await page.evaluate(() => media.tracks.every(t => t.readyState === 'ended')), 'Mic stayed on after cancelling');
  await page.click('#autoLevelBtn'); await page.click('[data-w=start]');
  await page.locator('.wiz-meter').waitFor();
  await page.evaluate(() => stream.getAudioTracks()[0].dispatchEvent(new Event('ended')));
  await idle();
  check(!(await read()).bypass, 'Disconnected mic left effects bypassed');
  await page.click('#stTest');
  await page.locator('#stTest.red').waitFor();
  await page.waitForTimeout(250);
  await page.click('#stTest');
  await page.waitForFunction(() => document.querySelector('#stTest span').textContent === 'Test');
  check(await page.evaluate(() => media.tracks.every(t => t.readyState === 'ended')), 'Test left the microphone on');
  await page.click('#meterBtn');
  await page.waitForFunction(() => document.querySelector('#meterBtn').getAttribute('aria-pressed') === 'true');
  await page.click('#autoLevelBtn'); await page.click('[data-w=start]');
  await page.locator('.wiz-meter').waitFor();
  await page.keyboard.press('Escape'); await idle();
  check(await page.evaluate(() => stream?.active), 'Cancelling Auto level switched off a pre-existing meter');
  check(!(await read()).bypass, 'Cancel left effects bypassed');
  await page.click('#meterBtn');
  // Cancel while comparing the original signal. The wizard must restore that exact A/B state.
  await page.click('#abBtn'); await idle();
  await page.click('#autoLevelBtn'); await page.click('[data-w=start]');
  await page.locator('.wiz-meter').waitFor();
  await page.keyboard.press('Escape'); await idle();
  check((await read()).bypass, 'Cancel turned processing on during A/B');
  await page.click('#abBtn'); await idle();

  // A stale explicit sink must never play on default speakers. Simulate the unplug before stop.
  await page.click('#stTest');
  await page.locator('#stTest.red').waitFor();
  await page.waitForTimeout(300);
  const heard = await page.evaluate(() => {
    state.monitor.output = 'unplugged';
    document.querySelector('#stTest').click();
    return media.playCount;
  });
  await page.waitForFunction(() => !recorder);
  check(await page.evaluate(() => media.playCount) === heard, 'Playback fell back to default speakers');
  await page.evaluate(() => { state.monitor.output = 'default'; });

  // A failed monitor mode change must revert the segmented control to its prior selection.
  await page.click('[data-go=settings]');
  await page.route('**/api/monitor', r => r.fulfill({status:400,json:{error:'Monitor settings were not saved'}}));
  await page.click('#monDetails > summary');
  await page.click('#monModeSeg [data-v=shared]');
  await page.locator('#toast').filter({hasText:'Monitor settings were not saved'}).waitFor();
  check(await page.getAttribute('#monModeSeg [data-v=auto]', 'aria-pressed') === 'true', 'Monitor rollback missing');
  await page.unroute('**/api/monitor');
  await page.click('[data-go=mic]');
  check(!errors.length, errors.join('\n'));
}
