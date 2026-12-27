async page => {
  if (new URL(page.url()).port !== '47827') throw Error('Use the isolated server.');
  const check = (condition, message) => { if (!condition) throw Error(message); };
  const click = async selector => {
    await page.click(selector);
    await page.waitForFunction(() => !document.querySelector('.app').inert);
  };
  // This scenario is UI-only. No request should reach an audio engine.
  await page.route('**/api/live', route => route.abort());
  await page.waitForFunction(() => !pingPending && !previewPending && !previewTimer);
  await page.evaluate(() => {
    const saved = clone(state);
    saved.current = clone(saved.applied);
    saved.dirty = saved.bypass = saved.current.mute = saved.applied.mute = false;
    Object.assign(saved.apo, {installed:true, onDevice:true, hooked:true, detached:false, micConnected:true});
    saved.monitor.on = false;
    saved.live = {active:false, running:false, available:true, protected:false, smartGate:false,
      status:null, error:null, blocked:'Disconnect from Equalizer APO first.', pending:false, recoveries:0};
    window.liveCalls = [];
    window.liveSim = saved;
    // Exercise the same full-state and ping merge code as the normal bridge.
    api = async (path, body) => {
      if (path.startsWith('/api/ping')) return {revision:saved.revision, live:clone(saved.live)};
      if (path === '/api/live/status') return clone(saved.live);  // polled every second while running
      if (path === '/api/live') {
        window.liveCalls.push(clone(body));
        if ('start' in body) {
          Object.assign(saved.live, {active:body.start, running:false, pending:body.start});
        } else Object.assign(saved.live, body);
      } else if (path === '/api/monitor') {
        if (body.on && body.source !== (saved.live.active ? 'cable' : 'preview')) throw Error('Wrong monitor source');
        Object.assign(saved.monitor, {on:body.on, source:body.source || 'mic', running:body.on, status:body.on?{latencyMs:12,mode:'shared'}:{}});
      } else if (path === '/api/mixer') {
        saved.current.mute = saved.applied.mute = body.micMute;
      } else if (path !== '/api/state') throw Error('Unexpected test call ' + path);
      return clone(saved);
    };
    takeState(clone(saved));
    go('mic');
  });
  await click('#stLive');
  check(await page.isVisible('#deviceSel') && !await page.isVisible('#liveEngine') &&
    await page.isVisible('#cableOptions > summary'), 'Mic status should open direct settings with the cable collapsed');
  await click('[data-go=mic]');
  await click('#liveBtn');
  check(await page.isVisible('#liveEngine'), 'No engine settings');
  check((await page.innerText('#liveOutput')).includes('Equalizer APO') &&
    !(await page.innerText('#liveDestination')).includes('CABLE'), 'Inactive Rust route shown as live');
  check(await page.isDisabled('#liveStart'), 'Start offered with APO connected');
  await click('#liveSetup');
  check(await page.evaluate(() => document.activeElement.id === 'detachBtn' && !state.apo.detached && !liveCalls.length),
    'Setup must only focus Disconnect');
  await click('#liveSmartGate');
  await click('#liveProtect');
  check(await page.isDisabled('#abBtn') && await page.isDisabled('#autoLevelBtn') && await page.isDisabled('#restoreBtn'),
    'Protected controls still enabled');
  await page.evaluate(() => {
    Object.assign(liveSim.apo, {detached:true, hooked:false, micConnected:false});
    liveSim.live.blocked = null;
    takeState(clone(liveSim));
  });
  check(await page.isDisabled('#stMute'), 'Physical mute enabled while detached');
  check(await page.isVisible('#banners [data-act=hook]') && !await page.isVisible('#banners [data-act=live]'),
    'Detached input should offer to restore the Windows mic');
  check((await page.innerText('#stMonitor')).includes('Preview mix'), 'Detached monitoring is ambiguous');
  await click('#stMonitor');
  check(await page.evaluate(()=>state.monitor.on && state.monitor.source==='preview' && !state.live.active), 'Private preview started a live feed');
  await click('#stMonitor');
  await click('#liveStart');
  check(await page.isEnabled('#stStopLive') && await page.isVisible('#stStopLive') &&
    (await page.innerText('#stLive')).includes('Starting'), 'No stop or wrong status during startup');
  await page.evaluate(async () => {
    Object.assign(liveSim.live, {running:true, pending:false, output:'CABLE Input (VB-Audio Virtual Cable)',
      status:{micGlitches:1, queueMs:8, targetMs:12, latencyMs:7.4, clippedFrames:3, underruns:2,
        invalidFrames:0, clicks:2, rebuffering:false, proAudio:true, driftPpm:18, gateDb:-53.2}});
    await ping();
  });
  check((await page.innerText('#liveSummary')).includes('8 / 12 ms'), 'Live queue stats missing');
  check((await page.innerText('#stLive')).includes('Running') &&
    !(await page.innerText('#banners')).includes('switched off'), 'Stale APO status');
  for (const disabled of ['#stMonitor','#stGuitar','#gOnTg','#deviceSel','#liveSmartGate','[data-act=hook]'])
    check(await page.isDisabled(disabled), 'Unsafe control enabled ' + disabled);
  check((await page.innerText('#liveDestination'))==='CABLE Output', 'Cable destination missing');
  await page.evaluate(async()=>{liveSim.live.pulse={link:'signal',pathMs:64};await ping();});
  check(await page.isEnabled('#stMonitor') && (await page.innerText('#stMonitor')).includes('Monitor cable'), 'No monitor for confirmed cable');
  await click('#stMonitor');
  check(await page.evaluate(()=>state.monitor.on && state.monitor.source==='cable'), 'Monitor did not select cable return');
  await click('#stMonitor');
  await page.evaluate(()=>{
    Object.assign(liveSim.live,{pending:true,mutePending:true});
    liveSim.live.status.muted=false;
  });
  await click('#stMute');
  check((await page.innerText('#stMute')).includes('Mute requested'), 'Unconfirmed mute presented as applied');
  check(await page.isDisabled('#stMute'), 'Unconfirmed mute allowed unmute');
  await page.evaluate(()=>{
    Object.assign(liveSim.live,{pending:false,mutePending:false});
    liveSim.live.status.muted=true;
  });
  await page.waitForFunction(()=>!state.live.mutePending && state.live.status?.muted);
  check(await page.isDisabled('#stMute'), 'Conflicting cable pulse allowed unmute');
  await page.evaluate(async()=>{liveSim.live.pulse.link='muted';await ping();});
  await page.waitForFunction(()=>document.querySelector('#stMute').innerText.includes('Unmute cable'));
  check(await page.isEnabled('#stMute'), 'Confirmed cable never allowed unmute');
  await page.click('#liveTelemetry summary');
  await page.evaluate(() => {
    cur.enabled = !cur.enabled;
    state.dirty = true;
    syncAll();
  });
  check(await page.isDisabled('#liveProtect') && (await page.textContent('#saveState')).includes('Draft'),
    'Dirty protected preview presented as live');
  for (const [width,height] of [[320,640],[390,844],[760,840],[1024,768],[1320,900]]) {
    await page.setViewportSize({width,height});
    await page.evaluate(() => new Promise(requestAnimationFrame));
    const overflow = await page.evaluate(() =>
      [...document.querySelectorAll('#scroll, .head, .status, #liveEngine, #liveEngine button, .live-path, .live-measures')]
        .filter(e => e.offsetWidth && e.scrollWidth > e.clientWidth + 3).map(e => e.id || e.className));
    check(!overflow.length, 'Overflow ' + width + ' ' + JSON.stringify(overflow));
  }
  await click('[data-go=mic]');
  check(await page.isVisible('#stStopLive'), 'Stop must follow navigation');
  await click('#stStopLive');
  check(await page.evaluate(() => !state.live.active && state.dirty && cur.enabled !== state.applied.enabled &&
    liveCalls.length === 4 && liveCalls[0].smartGate && liveCalls[1].protected &&
    liveCalls[2].start === true && liveCalls[3].start === false), 'Stop lost a draft or changed routing');
  check(await page.isDisabled('#stMute') && await page.isEnabled('#stMonitor'), 'Stale post-stop locks');
  await page.evaluate(async () => {
    liveSim.live.error = 'Input <lost> & unavailable';
    await ping();
  });
  check((await page.innerText('#banners')).includes('Input <lost> & unavailable'), 'Missing or unsafe engine error');
}
