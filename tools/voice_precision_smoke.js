// Synthetic input only. Exercise both calibration flows against the disposable
// fixture. No real output, microphone, approved reference or account is used.
async page => {
  if (new URL(page.url()).port !== '47827') throw Error('Use the isolated server.');
  const check = (ok, reason) => { if (!ok) throw Error(reason); };
  const idle = () => page.waitForFunction(() => state && !document.querySelector('.modal') &&
    !document.querySelector('.app').inert && !previewTimer && !previewPending && !actionBusy);
  await page.addInitScript(() => {
    const t = window.calibrationProbe = {tracks: [], requests: [], workers: [], opens: 0};
    const media = new EventTarget();
    media.enumerateDevices = async () => [{kind:'audioinput', deviceId:'mock', label:'Analogue 1 + 2 (Focusrite USB Audio)'}];
    media.getUserMedia = async () => {
      ++t.opens;
      const context = t.context ||= new AudioContext({sampleRate:48000});
      const source = context.createOscillator(), level = context.createGain(), dest = context.createMediaStreamDestination();
      level.gain.value = .0003;
      source.frequency.value = 200;
      source.connect(level).connect(dest); source.start(); await context.resume();
      const track = dest.stream.getAudioTracks()[0], fmt = track.getSettings();
      track.getSettings = () => ({...fmt, deviceId:'mock'});
      t.tracks.push(track);
      return dest.stream;
    };
    Object.defineProperty(navigator, 'mediaDevices', {value:media});
    addEventListener('pagehide', () => t.context?.close());
    const normal = window.fetch;
    window.fetch = async (url, opts) => {
      if (url !== '/api/bypass' && url !== '/api/level') return normal(url, opts);
      const body = JSON.parse(opts.body);
      t.requests.push({url, ...body});
      const r = await normal(url, opts);
      if (!body.autoLevelEnd || !r.ok) return r;
      const data = await r.json();
      if (t.smart) data.apo.smartActive = true;
      if (t.stale) data.levelRestored = false;
      return new Response(JSON.stringify(data), {headers:{'Content-Type':'application/json'}});
    };
    const NativeWorker = window.Worker;
    window.Worker = class extends NativeWorker {
      postMessage(data, ...args) {
        if (data?.action) t.workers.push(data.action);
        super.postMessage(data, ...args);
      }
    };
  });
  await page.reload(); await idle();
  await page.evaluate(() => go('mic'));
  if (await page.isEnabled('#revertBtn')) { await page.click('#revertBtn'); await idle(); }
  const begin = async () => {
    const opens = await page.evaluate(() => calibrationProbe.opens);
    await page.click('#autoLevelBtn');
    await page.locator('[data-w=start]').waitFor();
    check(await page.evaluate(n => calibrationProbe.opens === n, opens), 'Opening setup started a recording');
    await page.click('[data-w=start]');
    await page.waitForFunction(() => bypass && reportLevel && document.querySelector('.wiz-meter'));
  };
  // Supply deterministic 20 ms windows through the real meter callback. The
  // longer Studio scenario separately exercises the actual 9-second clock.
  const feed = async (clipped = false) => {
    await page.evaluate(async clipped => {
      for (let stage = 0; stage < 2; stage++) {
        const feed = reportLevel, clock = ctx.currentTime, level = stage ? .035 : .00025;
        if (!feed) throw Error('Missing stage ' + stage);
        for (let i = 0; i < 340 && reportLevel === feed; i++) {
          const clip = stage && clipped && i === 1;
          feed({time:clock + (i+1)*.02, p:level*level/2, peak:clip?1:level, rms:20*Math.log10(level/Math.SQRT2)});
        }
        await Promise.resolve();
      }
    }, clipped);
  };
  await begin(); await feed(true);
  await page.locator('.wiz-result').waitFor();
  check(!await page.isVisible('[data-w=use]') && (await page.textContent('.wiz-body')).includes('full scale'),
    'Clipping during the first word allowed a one-click boost');
  await page.keyboard.press('Escape'); await idle();
  await page.evaluate(() => calibrationProbe.stale = true);
  await begin(); await feed(); await idle();
  check(await page.evaluate(() => !bypass && !stream && !calibrationProbe.requests.some(r => r.url==='/api/level')),
    'Interrupted measurement saved a result or kept the input open');
  await page.evaluate(async () => {
    calibrationProbe.stale = false; calibrationProbe.smart = true;
    cur.gate.on = true; cur.gate.thresh = -41;
    changed(); await flushPreview();
  });
  await begin(); await feed(); await page.locator('[data-w=use]').waitFor();
  check((await page.textContent('.wiz-body')).includes('Smart Gate'), 'Adaptive threshold not explained');
  await page.setViewportSize({width:320,height:560});
  check(await page.evaluate(() => {
    const box = document.querySelector('.wiz'); return box.scrollWidth <= box.clientWidth+1;
  }), 'Review exceeds phone width');
  await page.click('[data-w=use]'); await idle();
  check(await page.evaluate(() => {
    const req = calibrationProbe.requests.slice(-3);
    return req[0].autoLevel && req[1].autoLevelEnd && req[2].url==='/api/level' &&
      req[0].levelToken?.length >= 24 && req.every(r => r.levelToken===req[0].levelToken) &&
      req[2].deviceId===state.deviceId && cur.gate.thresh===-41 && cur.gate.on && state.level?.gain===cur.gain &&
      cur.gain===10 && state.dirty && !bypass && calibrationProbe.tracks.every(track=>track.readyState==='ended');
  }), 'Auto level lost ownership, left capture active, moved the adaptive gate or saved the wrong gain');
  await page.setViewportSize({width:1320,height:900});
  await page.click('#revertBtn'); await idle();
  const inputs = await page.evaluate(() => calibrationProbe.opens);
  const initial = await page.evaluate(() => soundKey(cur));
  const wave = async clipped => page.evaluate(clipped => {
    const samples = new Float32Array(9*48000);
    for (let i=0;i<samples.length;i++) {
      const t=i/48000, magnitude=t<3?.0003:t>=4.8 && t<6.2?.01:t>=7.4 && t<7.58?.13:.06;
      samples[i]=magnitude*Math.sin(2*Math.PI*200*t);
    }
    if(clipped)samples[4*48000]=1;
    const worker=new Worker('/voice-worker.js');
    return new Promise((resolve,reject)=>{
      worker.onmessage=({data})=>{
        worker.terminate();
        if(data.error)return reject(Error(data.error));
        const reader=new FileReader();reader.onload=()=>resolve(reader.result.split(',')[1]);
        reader.readAsDataURL(new Blob([data.result]));
      };
      worker.onerror=e=>reject(Error(e.message));
      worker.postMessage({id:1,action:'wav',samples});
    });
  }, clipped);
  const load=async clipped=>page.setInputFiles('#vlFile',{name:'Voice test.wav',mimeType:'audio/wav',buffer:Buffer.from(await wave(clipped),'base64')});
  await page.click('#voiceLabBtn');
  if(await page.isVisible('#vlNative'))await page.uncheck('#vlNative');
  let allow;
  const held=new Promise(resolve=>allow=resolve);
  let renders=0;
  await page.route('**/api/voice/render', async route=>{
    ++renders; await held;
    await route.fulfill({status:200,contentType:'application/octet-stream',body:route.request().postDataBuffer()});
  });
  try {
    await load(false);
    await page.locator('#vlQuietSpot:visible').waitFor();
    await page.evaluate(()=>{
      const select=document.querySelector('#vlPreset');
      for(let i=0;i<12;i++){
        select.selectedIndex=i%select.options.length;
        select.dispatchEvent(new Event('change'));
      }
    });
    allow();
    await page.locator('#vlBlind:enabled').waitFor();
    check(renders===3,'Obsolete presets rendered, actual render count '+renders);
    check(await page.isVisible('#vlPeaks') && (await page.textContent('#vlDryPeak')).includes('dBFS'),
      'Missing full-take peak readings');
    check(await page.evaluate(()=>calibrationProbe.workers.filter(w=>w==='track').length===5 &&
      !calibrationProbe.workers.includes('match')), 'Each new render reprocessed the entire set');
    await page.click('#vlQuietSpot');
    check(Math.abs(+await page.inputValue('#vlSeek')-4.35)<.2,'Quiet cue missed the soft phrase');
    await page.click('#vlPeakSpot');
    check(Math.abs(+await page.inputValue('#vlSeek')-6.95)<.2 && await page.textContent('#vlPlay')==='Play',
      'Peak cue missed the peak or started playback');
    await page.click('#vlReset'); await load(true);
    await page.waitForFunction(()=>document.querySelector('#vlAdvice').textContent.includes('full scale'));
    check(!await page.isVisible('#vlPreview') && !await page.isVisible('#vlAudition'), 'Clipped input offered calibration');
    await page.locator('#vlBlind:enabled').waitFor();
    await page.keyboard.press('Escape'); await idle();
    check(await page.evaluate(([n,k])=>calibrationProbe.opens===n && soundKey(cur)===k,[inputs,initial]),
      'Checking a file opened the microphone or changed the mix');
  } finally { allow(); await page.unroute('**/api/voice/render'); }
  // A half-loaded worklet used to hold the entire editor open on Escape.
  await page.evaluate(()=>{
    const proto=Object.getPrototypeOf(calibrationProbe.context.audioWorklet);
    calibrationProbe.originalModule=proto.addModule;
    proto.addModule=function(url,...rest){
      if(String(url).endsWith('/voice-capture.js')){
        calibrationProbe.waiting=true;
        return new Promise(resolve=>calibrationProbe.finishModule=resolve);
      }
      return calibrationProbe.originalModule.call(this,url,...rest);
    };
  });
  await page.click('#voiceLabBtn');await page.click('#vlRecord');
  await page.waitForFunction(()=>calibrationProbe.waiting);
  await page.keyboard.press('Escape');
  await page.waitForFunction(()=>!document.querySelector('.voice-lab') && !stream,null,{timeout:3000});
  check(await page.evaluate(()=>{
    const proto=Object.getPrototypeOf(calibrationProbe.context.audioWorklet);
    proto.addModule=calibrationProbe.originalModule;
    calibrationProbe.finishModule();
    return !bypass && calibrationProbe.tracks.every(t=>t.readyState==='ended');
  }),'Cancelling setup left the mic or effects bypass active');
}
