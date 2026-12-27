// Two actual Studio pages, shared disposable engine. No microphone or output device.
async page => {
  if (new URL(page.url()).origin!=='http://127.0.0.1:47827') throw Error('Use the isolated fixture.');
  const check=(ok,message)=>{ if(!ok) throw Error(message); };
  const idle=p=>p.waitForFunction(()=>!actionBusy&&!previewPending&&!previewTimer&&!pendingWrites&&!pingPending&&!$('.app').inert);
  const refresh=p=>p.evaluate(async()=>{ takeState(await api('/api/state')); go('mic'); });
  const heartbeat=async p=>{
    await idle(p);
    await p.evaluate(async()=>{ lastEdit=0; state.revision=''; await ping(); });
    await idle(p);
  };
  const edit=(p,gain)=>p.evaluate(async value=>{ cur.gain=value; changed(); await flushPreview(); },gain);
  const save=async p=>{ await p.evaluate(()=>apply()); await idle(p); };
  const read=()=>page.evaluate(async()=>{
    const s=await api('/api/state');
    return {live:s.current.gain,saved:s.applied.gain,local:cur.gain,baseline:state.applied.gain,
      held:previewConflict,failed:!!previewFailure,dirty:state.dirty,muted:s.current.mute};
  });
  const useLatest=async()=>{
    check((await page.textContent('#revertBtn'))==='Use latest','Missing conflict recovery');
    await page.click('#revertBtn'); await idle(page);
  };
  const previewMine=async()=>{await page.click('[data-act=retry-preview]');await idle(page);};
  const writes=[];
  page.on('request',request=>{
    const path=new URL(request.url()).pathname;
    if(['/api/apply','/api/preview','/api/revert'].includes(path))writes.push(path);
  });
  const original=await page.evaluate(async()=>{
    takeState(await api('/api/revert',{})); go('mic');
    return clone(state.applied);
  });
  const other=await page.context().browser().newPage({reducedMotion:'reduce'});
  const mine=original.gain===8?9:8;
  const errors=[];
  other.on('pageerror',e=>errors.push(e.message));
  try{
    await other.goto(page.url()); await idle(other);
    await edit(page,mine);
    await refresh(other); await edit(other,13);
    await save(page);
    let s=await read();
    check(s.held&&s.live===13&&s.local===mine&&s.saved===original.gain,'Competing preview was not held');
    const count=writes.length;
    await page.keyboard.press('Control+s'); await idle(page);
    await page.evaluate(async()=>{
      cur.gain=7; changed(); undo();
      await mixer({micMute:!cur.mute});
      await mixer({micMute:!cur.mute});
    });
    await idle(page);
    s=await read();
    check(s.held&&s.live===13&&s.local===mine&&s.muted===original.mute&&writes.length===count,
      'Save, edit, undo or mute wrote over another window');
    await useLatest();
    check((await read()).local===13&&writes.length===count,'Use latest changed the shared preview');
    await page.click('#undoBtn'); await idle(page);
    s=await read();
    check(s.local===mine&&s.live===mine&&!s.failed,'Use latest could not be undone');

    // An actual save in another page must replace the Saved column, never local controls.
    await refresh(other); await edit(other,18); await save(other);
    await heartbeat(page);
    s=await read();
    check(s.held&&s.local===mine&&s.baseline===18&&s.saved===18,'Saved column did not follow the other page');
    await page.click('#reviewChanges');
    const row=page.locator('.reviewList tr').filter({hasText:'Input gain'});
    check((await row.locator('td').first().textContent())==='+18.0 dB'&&await page.isDisabled('#reviewApply'),
      'Review showed a stale value or let the conflict through');
    await page.keyboard.press('Escape');
    check(await page.isDisabled('#boostDial .dial-saved'),'Conflicting window left dial restore enabled');
    await previewMine();
    s=await read();
    check(!s.failed&&s.live===mine&&s.saved===18&&s.dirty,'Preview mine saved a change or retained the warning');
    check(await page.isEnabled('#boostDial .dial-saved') && await page.evaluate(()=>document.activeElement===$('#reviewChanges')),
      'Preview mine left a disabled restore or lost keyboard focus');

    // Returning to the saved gain changes the audible sound. Do not announce
    // success until the engine has confirmed it, even if the UI matches disk.
    let releaseRestore;
    const waiting=new Promise(resolve=>{releaseRestore=resolve;});
    await page.route('**/api/preview',async route=>{
      await waiting;
      await route.fulfill({status:503,json:{error:'Synthetic failed restore'}});
    });
    try {
      await page.click('#boostDial .dial-saved');
      await page.waitForFunction(()=>!!previewPending);
      check(await page.textContent('#saveState')==='Restoring…','Restore announced saved before confirmation');
    } finally {releaseRestore();}
    await idle(page);
    check(await page.textContent('#saveState')==='Preview failed' &&
      await page.getAttribute('#saveState','data-short')==='Review' && (await read()).live===mine,
      'Rejected gain restore claimed success');
    await page.unroute('**/api/preview');
    await previewMine();
    check(await page.textContent('#saveState')==='Changes saved' && (await read()).live===18,
      'Restore retry did not confirm the actual sound');
    await edit(page,mine);
    await refresh(other); await save(other); await heartbeat(page);
    s=await read();
    check(!s.dirty&&!s.failed&&s.baseline===mine,'Matching remote save appeared dirty');

    // Interleave a second client's preview inside the first client's debounced write.
    await refresh(other);
    await page.route('**/api/preview',async route=>{
      await edit(other,5);
      await route.continue();
    },{times:1});
    await edit(page,16).catch(()=>{}); await idle(page);
    s=await read();
    check(s.held&&s.live===5&&s.local===16,'Late slider preview displaced a new mix');
    await useLatest();

    // Revert also needs an atomic guard when the window last saw an older preview.
    await edit(page,6); await refresh(other); await edit(other,7);
    await page.click('#revertBtn'); await idle(page);
    s=await read();
    check(s.held&&s.live===7&&s.local===6,'Revert silently reset someone else’s preview');
    await useLatest();

    // Lost before commit, then someone else edits. Retry must recheck the current mix.
    await page.route('**/api/preview',r=>r.fulfill({status:503,json:{error:'Unavailable'}}),{times:1});
    await edit(page,11).catch(()=>{}); await idle(page);
    s=await read();
    check(!s.held&&s.failed&&s.live===7&&s.local===11,'Transport failure was reported as a competing edit');
    await refresh(other); await edit(other,14);
    await previewMine();
    s=await read();
    check(s.held&&s.live===14&&s.local===11,'Offline retry wrote over a newer edit');
    await useLatest();

    // Lost after commit. Replaying the identical preview is safe.
    await page.route('**/api/preview',async route=>{await route.fetch(); await route.abort();},{times:1});
    await edit(page,17).catch(()=>{}); await idle(page);
    check((await read()).live===17,'Lost-response setup did not reach the engine');
    await previewMine();
    s=await read();
    check(!s.held&&!s.failed&&s.live===17&&s.local===17,'Identical retry raised a false conflict');

    // A missing reply followed by a different edit must not look like a
    // second window. The same check still protects a real competing edit.
    await page.route('**/api/preview',async route=>{await route.fetch(); await route.abort();},{times:1});
    await edit(page,12).catch(()=>{}); await idle(page);
    await edit(page,10);
    s=await read();
    check(!s.held&&!s.failed&&s.live===10&&s.local===10,'An earlier lost reply blocked the next gesture');

    // Only a final value should survive a burst, including when the first
    // update was acknowledged after all the later gestures were queued.
    const sent=await page.evaluate(async()=>{
      const real=window.fetch, gains=[];
      let unblock, started;
      const held=new Promise(resolve=>unblock=resolve);
      const first=new Promise(resolve=>started=resolve);
      try {
        window.fetch=async(path,opts)=>{
          if(path==='/api/preview'){
            gains.push(JSON.parse(opts.body).settings.gain);
            if(gains.length===1){started(); await held;}
          }
          return real(path,opts);
        };
        const push=value=>{cur.gain=value;changed();cancelPreview();return sendPreview();};
        const requests=[push(3)];
        await Promise.race([first,requests[0]]);
        for(let n=4;n<=15;n++)requests.push(push(n));
        unblock();
        await Promise.all(requests);
        return gains;
      } finally {window.fetch=real;}
    });
    s=await read();
    check(sent.join()==='3,15'&&!s.held&&!s.failed&&s.live===15,'Rapid own edits looked like competing windows');
    check(!errors.length,errors.join('\n'));
  }finally{
    await other.close();
    await page.unroute('**/api/preview');
    await page.evaluate(async settings=>{
      cancelPreview();
      if(cur.mute!==settings.mute)await api('/api/mixer',{micMute:settings.mute});
      await api('/api/preview',{settings});
      takeState(await api('/api/apply',{expectedSettings:settings}));
    },original);
  }
}
