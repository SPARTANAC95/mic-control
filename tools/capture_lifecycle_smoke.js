// Cancelled permissions, device changes and hidden windows. Synthetic input only.
async page => {
  if (new URL(page.url()).port !== '47827') throw Error('Use the isolated server.');
  const check = (ok, message) => { if (!ok) throw Error(message); };
  await page.addInitScript(() => {
    const test = window.synthetic = {streams:[], contexts:[], played:0, hidden:false};
    Object.defineProperty(document, 'hidden', {get:() => test.hidden});
    test.hide = hidden => { test.hidden = hidden; document.dispatchEvent(new Event('visibilitychange')); };
    Object.defineProperty(navigator, 'mediaDevices', {value:{
      async enumerateDevices() {
        return [{kind:'audioinput', deviceId:'tone', label:'Analogue 1 + 2 (Focusrite USB Audio)'}];
      },
      async getUserMedia() {
        if (test.delay) {
          test.delay = false;
          await new Promise(resolve => { test.grant = resolve; });
        }
        const ac = new AudioContext({sinkId:{type:'none'}});
        const src = ac.createOscillator(), dest = ac.createMediaStreamDestination();
        src.connect(dest); src.start();
        const track = dest.stream.getAudioTracks()[0];
        track.getSettings = () => ({deviceId:'tone'});
        test.streams.push(dest.stream); test.contexts.push(ac);
        await ac.resume();
        return dest.stream;
      }
    }});
    HTMLMediaElement.prototype.play = async () => { ++test.played; };
    window.addEventListener('pagehide', () => test.contexts.forEach(ac => ac.close()));
  });
  await page.reload();
  const idle = () => page.waitForFunction(() => !document.querySelector('.app').inert && !actionBusy && !pingPending);
  const hide = on => page.evaluate(on => synthetic.hide(on), on);
  const meter = () => page.waitForFunction(() => stream?.active && meterTap?.latest && !micOpening);
  const released = () => page.waitForFunction(() => !stream && !meterTap && !micOpening && !recorder &&
    !cancelTest && !document.querySelector('#stTest').disabled && synthetic.streams.every(s => !s.active));
  await idle();
  await page.click('[data-go=mic]');

  // A permission reply may arrive after cancellation and after the next meter started.
  await page.evaluate(() => synthetic.delay = true);
  await page.click('#stTest');
  await page.waitForFunction(() => typeof synthetic.grant === 'function');
  await hide(true);
  await released();
  await hide(false);
  await page.click('#meterBtn'); await meter();
  await page.evaluate(() => synthetic.grant());
  await page.waitForFunction(() => synthetic.streams.length === 2 && !synthetic.streams[1].active);
  check(await page.evaluate(() => stream === synthetic.streams[0] && stream.active && !recorder), 'Late permission stole the newer meter');

  // A test borrowing an explicit meter must give it back. The hidden window
  // should neither keep recording nor start playback in another app.
  await page.click('#stTest');
  await page.waitForFunction(() => recorder?.state === 'recording');
  await hide(true);
  check(await page.evaluate(() => !recorder && stream?.active && !synthetic.played), 'Test owned the wrong input');
  await hide(false);
  await idle();
  await page.evaluate(() => ctx.close());
  await released();
  await page.click('#meterBtn'); await meter();

  // A new device selected from a second window cannot leave Meter showing
  // the previous input under the new label.
  await page.evaluate(() => {
    const stale = clone(state);
    stale.deviceId = 'another-input';
    takeState(stale);
  });
  await released();
  await page.evaluate(async () => takeState(await api('/api/state')));
  await page.click('#stTest');
  await page.waitForFunction(() => recorder?.state === 'recording');
  await hide(true);
  await released();
  await hide(false); await idle();

  // Hiding halfway through Auto level releases the temporary bypass now.
  const originalMute = await page.evaluate(() => cur.mute);
  if (originalMute) await page.evaluate(() => mixer({micMute:false}));
  await page.click('#autoLevelBtn');
  await page.click('[data-w=start]');
  await page.waitForFunction(() => bypass && document.querySelector('.wiz-meter'));
  await hide(true);
  await idle();
  await released();
  check(await page.evaluate(async () => !bypass && !(await api('/api/state')).bypass &&
    !document.querySelector('.wiz') && !synthetic.played), 'Hidden calibration left mic processing off');
  await hide(false);
  if (originalMute) await page.evaluate(() => mixer({micMute:true}));
  await idle();

  // A late setSinkId on a cancelled take must never redirect a newer
  // recording to the old output. Hold the first routing promise across both.
  await page.evaluate(() => {
    synthetic.route = routePlayer;
    routePlayer = async (target = player) => {
      if (synthetic.firstTarget) { synthetic.nextTarget = target; return; }
      synthetic.firstTarget = target;
      await new Promise(resolve => synthetic.outputReady = resolve);
    };
  });
  const record = async () => {
    await page.click('#stTest');
    await page.waitForFunction(() => recorder?.state === 'recording' && take.length >= 10);
    await page.click('#stTest');
  };
  await record();
  await page.waitForFunction(() => !!synthetic.outputReady);
  check(await page.evaluate(() => !stream && !meterTap && !synthetic.played),
    'Test kept the mic open while waiting for headphones');
  await hide(true); await released(); await hide(false); await idle();
  await record();
  await page.waitForFunction(() => synthetic.nextTarget && synthetic.played === 1);
  await page.evaluate(() => { synthetic.outputReady(); routePlayer = synthetic.route; });
  check(await page.evaluate(() => {
    finishPlayback();
    return synthetic.firstTarget !== synthetic.nextTarget && synthetic.played === 1 && !clipUrl;
  }), 'A delayed output change could redirect or replay a newer take');

  // Hidden tray windows should stop requesting device scans. Visibility
  // must immediately restore the foreground heartbeat.
  const requests = await page.evaluate(async () => {
    const original = api, log = [];
    api = async path => {
      log.push(path);
      return {revision:state.revision, tray:true};
    };
    try {
      synthetic.hide(true); await ping();
      synthetic.hide(false);
      await Promise.resolve();
      return log;
    } finally { api = original; }
  });
  check(requests.join() === '/api/ping?client=studio,/api/ping?window=1&client=studio',
    'Unexpected heartbeat while hidden or visible '+requests);
}
