// Integrated Studio controls using a synthetic oscillator only. No sound is played.
async page => {
  if (new URL(page.url()).port !== '47827') throw Error('Use the isolated server.');
  const check = (ok, msg) => { if (!ok) throw Error(msg); };
  await page.addInitScript(() => {
    window.synth = { tracks: [], requests: 0, contexts: [] };
    Object.defineProperty(navigator, 'mediaDevices', {value: {
      async enumerateDevices() { return [{kind:'audioinput',deviceId:'tone',label:'Analogue 1 + 2 (Focusrite USB Audio)'}]; },
      async getUserMedia() {
        ++synth.requests;
        const c = new AudioContext(), osc=c.createOscillator(), mix=c.createGain(), dest=c.createMediaStreamDestination();
        const track=dest.stream.getAudioTracks()[0], format=track.getSettings();
        track.getSettings=()=>({...format,deviceId:"tone"});
        synth.contexts.push(c); synth.tracks.push(...dest.stream.getTracks());
        osc.frequency.value=110; mix.gain.value=.21; synth.gain=mix.gain;
        osc.connect(mix); mix.connect(dest); osc.start(); await c.resume();
        return dest.stream;
      }
    }});
    addEventListener('pagehide',()=>synth.contexts.forEach(c=>c.close()));
  });
  await page.reload();
  const idle = () => page.waitForFunction(() => !document.querySelector('.app').inert && !actionBusy);
  const mic = () => page.click('[data-go=mic]');
  const guitar = () => page.click('[data-go=guitar]');
  await idle(); await mic();
  if (await page.isEnabled('#revertBtn')) { await page.click('#revertBtn'); await idle(); }
  await page.waitForFunction(()=>!state.dirty && state.revision && !previewTimer);
  let snapshots = 0;
  page.on('request', r => { if (new URL(r.url()).pathname==='/api/state') snapshots++; });
  await page.evaluate(async () => { await ping(); await ping(); await ping(); });
  check(!snapshots, 'Unchanged state polled the complete settings');
  await page.keyboard.press('Control+k');
  await page.fill('.search-row input','broadcast clear');
  await page.keyboard.press('Enter');
  check(await page.getAttribute('#micBuiltins button:nth-child(2)','aria-pressed')==='true','Preset search selected the wrong sound');
  await page.click('#snapA .recall');
  const a = await page.evaluate(()=>cur.bass.gain);
  await page.click('#resetEq');
  await page.click('#snapB .recall');
  check(a!==0 && await page.evaluate(()=>cur.bass.gain===0), 'EQ reset failed');
  await page.keyboard.press('Alt+a');
  check(await page.evaluate(()=>cur.bass.gain)===a, 'Snapshot shortcut did not recall A');
  await page.click('#snapB .recall');
  check(await page.evaluate(()=>cur.bass.gain===0), 'Cannot recall B');
  await page.click('#undoBtn');
  check(await page.evaluate(()=>cur.bass.gain)===a, 'Recall could not be undone');
  await page.click('#fineTg');
  await page.click('[data-key=presence] button');
  check(await page.locator('#eqFine input:visible').count()===2 && await page.evaluate(()=>document.activeElement.closest('[data-band]')?.dataset.band==='presence'),'Fine controls did not follow band selection');
  await page.click('#fineTg');
  await page.click('#expandEq');
  await page.waitForFunction(()=>document.querySelector('#curve').clientHeight>400);
  await page.keyboard.press('Escape');
  check(await page.getAttribute('#expandEq','aria-pressed')==='false','Expanded EQ did not close');
  const point = await page.evaluate(() => {
    const box=canvas.getBoundingClientRect(), p=handles(box.width,box.height)[0];
    return {x:p.x+box.x,y:p.y+box.y};
  });
  await page.mouse.move(point.x,point.y); await page.mouse.down();
  await page.mouse.move(point.x+40,point.y-28,{steps:9}); await page.mouse.up();
  await page.waitForFunction(()=>Number(document.querySelector('.band-cell input').value)===cur.bass.gain);
  check(await page.evaluate(()=>cur.bass.gain)>a,'Graph and band slider disagree after drag');
  await page.click('#undoBtn');
  check(await page.evaluate(()=>cur.bass.gain)===a, 'Undo did not restore the full drag');
  await page.click('#revertBtn'); await idle();
  // An interrupted reset must reach the engine even if Undo made the UI clean.
  const aligned=await page.evaluate(async () => {
    const before=cur.gain;
    cur.gain=before===3 ? 4 : 3; changed(); cancelPreview(); await sendPreview();
    undo(); await mixer({micMute:true});
    const live=await api('/api/state');
    await mixer({micMute:false});
    return !state.dirty && live.current.gain===before && live.current.mute;
  });
  check(aligned, 'Mute swallowed an undo during preview debounce');
  await page.click('#micBuiltins button:nth-child(2)');
  await page.click('#abBtn'); await idle();
  await page.click('#stMute'); await idle();
  check(await page.evaluate(async()=>bypass && (await api('/api/state')).bypass),'Mute cancelled A/B');
  await page.click('#stMute'); await idle();
  await page.click('#abBtn'); await idle();
  // Make a real change from outside the window while its preview is unsaved.
  const refreshed=await page.evaluate(async()=>{
    const saved=JSON.stringify(cur), depth=undoStack.length;
    const alternate=state.sound.modes.find(m=>m.id!==state.sound.mode);
    const original=state.sound.mode;
    await api('/api/sound',{mode:alternate.id});
    lastEdit=0; await ping();
    const live=state.sound.mode===alternate.id && state.revision===(await api('/api/state')).revision;
    await api('/api/sound',{mode:original}); await ping();
    return live && state.dirty && saved===JSON.stringify(cur) && undoStack.length===depth;
  });
  check(refreshed,'A device refresh lost the preview or failed to pick up the new status');
  await page.click('#revertBtn'); await idle();
  await page.waitForFunction(()=>!pingPending);
  check(await page.evaluate(async()=>{
    const realFetch=window.fetch; let release, calls=0;
    const held=new Promise(resolve=>release=resolve);
    try {
      window.fetch=async (url,opts)=>{
        if (url.startsWith('/api/ping')) { ++calls; await held; throw Error('Simulated timeout'); }
        return realFetch(url,opts);
      };
      const first=ping(); const ignored=ping(); release();
      await Promise.all([first,ignored]); await ping();
      return calls===2 && !document.querySelector('#offline').hidden;
    } finally { window.fetch=realFetch; await ping(); }
  }), 'Slow or failed engine went unnoticed');
  await page.click('#spectrumBtn');
  await page.waitForFunction(()=>meterTap?.latest?.pk > -17 && document.querySelector('#mL').getBoundingClientRect().width>0);
  await page.click('#freezeGraph');
  const sample = await page.evaluate(()=>({image:canvas.toDataURL(), time:meterTap.latest.time}));
  await page.waitForFunction(t=>meterTap.latest.time>t+.15,sample.time);
  check(await page.evaluate(()=>canvas.toDataURL())===sample.image,'Freeze altered the graph');
  await page.click('#freezeGraph');
  await page.click('#clearPeak');
  await page.waitForFunction(()=>document.querySelector('#peakDb').textContent.includes('dBFS'));
  await guitar();
  await page.click('.gt-start');
  await page.waitForFunction(()=>document.querySelector('.gt-note').textContent.includes('A'));
  check(await page.evaluate(()=>synth.requests===1),'Tuner opened a second capture stream');
  await mic();
  check(await page.evaluate(()=>stream?.active),'Tuner stopped a pre-existing meter');
  await page.click('#meterBtn');
  await guitar(); await page.click('.gt-start');
  await page.waitForFunction(()=>document.querySelector('.gt-start').textContent==='Stop tuner');
  await mic();
  check(await page.evaluate(()=>!stream && synth.tracks.every(t=>t.readyState==='ended')),'Tuner left its own stream open');
  // An unrelated dialog must not keep a tuner-owned capture alive in the background.
  await guitar(); await page.click('.gt-start');
  await page.waitForFunction(()=>document.querySelector('.gt-start').textContent==='Stop tuner');
  await page.click('#stTest');
  await page.locator('#stTest.red').waitFor();
  await mic(); await page.waitForTimeout(250);
  await page.click('#stTest');
  await page.waitForFunction(()=>!recorder && !stream && synth.tracks.every(t=>t.readyState==='ended'));
  await page.waitForFunction(()=>player.paused);
  // Complete the whole measurement wizard with quiet room and speech at distinct levels.
  const guitarMuted = await page.evaluate(()=>cur.guitar.mute);
  if (!guitarMuted) {
    const requests = await page.evaluate(()=>synth.requests);
    await page.click('#autoLevelBtn');
    check(await page.evaluate(n=>synth.requests===n && !document.querySelector('.wiz'),requests),'Mixed guitar entered voice calibration');
    await page.evaluate(()=>mixer({guitarMute:true}));
  }
  await page.click('#autoLevelBtn'); await page.click('[data-w=start]');
  await page.locator('.wiz-meter').waitFor();
  await page.evaluate(()=>{synth.gain.value=.0004;});
  await page.locator('.wiz-step').filter({hasText:'Now talk'}).waitFor();
  await page.evaluate(()=>{synth.gain.value=.10;});
  await page.locator('.wiz-result').waitFor();
  await page.keyboard.press('Escape'); await idle();
  check(await page.evaluate(()=>!bypass && !stream && synth.tracks.every(t=>t.readyState==='ended')),'Auto level failed to restore the audio state');
  if (!guitarMuted) await page.evaluate(()=>mixer({guitarMute:false}));
}
