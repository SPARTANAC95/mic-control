// Isolated Studio fixture only. No audio input, output or real settings.
async page => {
  if (new URL(page.url()).port !== '47827') throw Error('Use the isolated server.');
  let starts = 0;
  await page.route('**/api/catalog', route => ++starts === 1
    ? route.fulfill({status:503, json:{error:'Engine restarting'}}) : route.continue());
  await page.reload();
  await page.waitForFunction(() => !document.querySelector('.app').inert);
  await page.unroute('**/api/catalog');
  if (starts !== 2) throw Error('Studio did not recover from an engine restart');
  await page.waitForFunction(() => !pingPending && !previewPending && !previewTimer);
  await page.evaluate(() => go('mic'));
  await page.waitForFunction(() => canvas.width && !pingPending);
  const stats = await page.evaluate(async () => {
    const check = (ok, message) => { if (!ok) throw Error(message); };
    const real = window.fetch;
    const saved = clone(state.applied);
    const reset = async () => {
      cancelPreview();
      takeState(await api('/api/revert', {}));
    };
    const edit = gain => { cur.gain = gain; changed(); };
    const post = (path, data) => real(path, {method:'POST', headers:{
      'Content-Type':'application/json', 'X-Mic-Control':'1'
    }, body:JSON.stringify(data)});
    try {
      await reset();
      const prior = state;
      window.fetch = async path => new Response('{}', {status:200});
      const invalid = await api('/api/state').then(() => false, () => true);
      try { mergeWhileEditing({}); } catch {}
      check(invalid && prior === state, 'A partial snapshot replaced working controls');
      window.fetch = real;
      // An incomplete success response cannot be treated as permission to save.
      for (const body of ['{', '{}']) {
        let saves = 0;
        window.fetch = async (path, opts) => {
          if (path === '/api/preview') return new Response(body, {status:200});
          if (path === '/api/apply') saves++;
          return real(path, opts);
        };
        edit(saved.gain === 6 ? 5 : 6);
        await apply();
        check(!saves && state.dirty && previewFailure && $('[data-act=retry-preview]'),
          'Saved after a broken preview response or lost the edit');
        await reset();
      }

      // Hold the first request. Only the final queued slider value should
      // reach the engine, without allowing a stale failure to raise a warning.
      const sent = [];
      let unblock, started;
      const held = new Promise(resolve => unblock = resolve);
      const first = new Promise(resolve => started = resolve);
      window.fetch = async (path, opts) => {
        if (path === '/api/preview') {
          sent.push(JSON.parse(opts.body).settings.gain);
          if (sent.length === 1) {
            started();
            await held;
            throw Error('Superseded request timed out');
          }
        }
        return real(path, opts);
      };
      edit(1); cancelPreview();
      const previews = [sendPreview()];
      await first;
      for (let i = 2; i <= 12; i++) {
        edit(i); cancelPreview(); previews.push(sendPreview());
      }
      unblock();
      await Promise.all(previews);
      check(sent.join() === '1,12' && (await api('/api/state')).current.gain === 12 && !previewFailure,
        'Queued obsolete edits reached the engine or left an error');
      await reset();

      // A second window changes the shared preview after our request but
      // before Apply. Never save a different mix from the one shown.
      window.fetch = async (path, opts) => {
        if (path === '/api/apply') {
          const settings = {...cur, gain:9};
          const response = await post('/api/preview', {settings});
          check(response.ok, 'Could not simulate a competing window');
        }
        return real(path, opts);
      };
      edit(saved.gain === 4 ? 3 : 4);
      const local = cur.gain;
      await apply();
      const conflict = await api('/api/state');
      check(conflict.applied.gain === saved.gain && conflict.current.gain === 9 && state.dirty &&
        cur.gain === local && $('#toast').textContent.includes('another window') && $('[data-act=retry-preview]'),
        'Saved a different window’s mix or left no way to recover');

      // Hardware switches must work without overwriting a competing preview
      // or silently resending a draft that deliberately awaits review.
      window.fetch = real;
      await mixer({micMute:!saved.mute});
      const muted = await api('/api/state');
      check(muted.current.gain === 9 && muted.current.mute === !saved.mute &&
        cur.gain === local && previewFailure && state.dirty, 'Mute overrode a competing preview');
      await mixer({micMute:saved.mute});

      // Retry the local preview. Apply can skip an identical POST only when
      // the server checks the settings under its own save lock.
      let previewsSent = 0;
      window.fetch = async (path, opts) => {
        if (path === '/api/preview') previewsSent++;
        return real(path, opts);
      };
      check(state.checkedApply, 'Missing checked Apply capability');
      await apply();
      check(!previewsSent && previewFailure, 'A second Apply overwrote the other window’s preview');
      $('[data-act=retry-preview]').click();
      for (let i=0; i<500 && actionBusy; i++) await new Promise(resolve => setTimeout(resolve, 10));
      check(!actionBusy, 'Explicit retry took too long');
      await apply();
      check(previewsSent === 1 && !state.dirty && !previewFailure && state.applied.gain === local,
        'Retry did not save the local mix using the acknowledged preview');
      edit(saved.gain);
      await flushPreview();
      delete state.checkedApply;
      await apply();
      check(previewsSent === 3 && !state.dirty && state.applied.gain === saved.gain,
        'Legacy engine did not receive the last preview');

      // Mute in a clean but stale window must not overwrite a preset selected
      // elsewhere since the last heartbeat.
      window.fetch = real;
      await reset();
      const other = {...saved, gain:saved.gain === 8 ? 7 : 8};
      await api('/api/preview', {settings:other});
      await api('/api/apply', {expectedSettings:other});
      await mixer({micMute:!saved.mute});
      const switched = await api('/api/state');
      check(switched.current.gain === other.gain && switched.current.mute === !saved.mute &&
        !switched.dirty && cur.gain === other.gain, 'Mute undid another window’s preset');
      await mixer({micMute:saved.mute});

      // Compare the optimized chart against the complex transfer function.
      let maxError = 0, samples = 0;
      const rate = currentDevice().rate;
      const response = f => {
        const w = 2*Math.PI*f/FS;
        const power = (a,b,c) => (a+b*Math.cos(w)+c*Math.cos(2*w))**2 + (b*Math.sin(w)+c*Math.sin(2*w))**2;
        return coefs.reduce((sum,c) => sum+10*Math.log10(power(c[0],c[1],c[2])/power(1,c[3],c[4])), 0);
      };
      for (const hz of [32000,44100,48000,88200,96000,192000]) {
        currentDevice().rate = hz;
        cur.enabled = cur.lowcut.on = cur.hicut.on = true;
        cur.hicut.freq = Math.min(14000, hz*.4);
        for (const gain of [-3,5]) {
          for (const key of Object.keys(BANDS)) cur[key].gain = gain;
          rebuildFilters();
          for (let i=0;i<300;i++) {
            const f = 20*(Math.min(20000,hz*.49)/20)**(i/299);
            maxError = Math.max(maxError, Math.abs(response(f)-responseAt(f)));
            samples++;
          }
        }
      }
      currentDevice().rate = rate;
      check(maxError < 1e-6, 'EQ response changed by '+maxError+' dB');

      // Keep this deterministic on busy PCs. Count writes, not wall time.
      syncAll();
      const observer = new MutationObserver(() => {});
      observer.observe(document.body, {attributes:true, childList:true, subtree:true});
      for (let i=0;i<10;i++) syncAll();
      const idleWrites = observer.takeRecords().length;
      for (let i=0;i<100;i++) { cur.gain = (i%30)*.5; syncAll(); }
      const gainWrites = observer.takeRecords().length;
      observer.disconnect();
      check(idleWrites < 50 && gainWrites < 2000, 'Unchanged controls were repeatedly rewritten');
      return {samples, maxError, idleWrites, gainWrites};
    } finally {
      window.fetch = real;
      cancelPreview();
      await api('/api/mixer', {micMute:saved.mute});
      await api('/api/preview', {settings:saved});
      takeState(await api('/api/apply', {expectedSettings:saved}));
    }
  });
  console.log('Studio EQ and control refresh', stats);
}
