// Disposable Studio fixture only. Browsing a preset must never start a preview.
async page => {
  if (new URL(page.url()).origin!=='http://127.0.0.1:47827') throw Error('Use the isolated fixture.');
  const check=(ok,message)=>{if(!ok)throw Error(message);};
  const idle=()=>page.waitForFunction(()=>!actionBusy&&!previewTimer&&!previewPending&&!pingPending&&!$('.app').inert);
  const compare=async name=>{
    await page.fill('#presetSearch',name);
    await page.press('#presetSearch','ArrowDown');
    await page.keyboard.press('ArrowRight');
    await page.waitForSelector('.homeCompare');
  };
  const levels=()=>page.evaluate(()=>$$('.homeCompare tbody td:last-child').slice(0,2).map(c=>c.textContent).join(' / '));
  const saved='Écho & soft';
  await idle();
  await page.evaluate(async()=>{
    takeState(await api('/api/revert',{}));
    go('home');
  });
  if(await page.isVisible('#deskDelay')) {
    await page.click('#deskDelay');
    await page.waitForSelector('#delayRows h3');
    await page.keyboard.press('Escape');
    check(await page.evaluate(()=>document.activeElement===$('#deskDelay')&&!state.dirty),'Delay details changed the mix or lost focus');
  }
  await page.evaluate(async name=>{
    const settings=clone(state.presets.find(p=>p.name==='Podcast Deep').settings);
    settings.gain=5.25;
    settings.gate.on=true;
    settings.gate.thresh=-63;
    takeState(await api('/api/presets/save',{name,kind:'mic',settings}));
    cur.gain=19.25;
    cur.bass.gain=-6;
    cur.gate.thresh=-42;
    cur.enabled=true;
    changed();
  },saved);
  await idle();
  const before=await page.evaluate(()=>JSON.stringify(cur)), writes=[];
  page.on('request',req=>{
    if(req.method()==='POST'&&/\/api\/(preview|apply|revert|mixer|bypass)$/.test(req.url()))writes.push(req.url());
  });
  await page.focus('#deskGain');
  await page.keyboard.press('/');
  check(await page.evaluate(()=>document.activeElement===$('#presetSearch')),'Home search shortcut missed');
  await page.fill('#presetSearch','nothing here');
  await page.click('[data-reset-list]');
  check(await page.evaluate(()=>!$('#presetSearch').value&&document.activeElement===$('#presetSearch')),'Empty search did not reset');
  await page.click('[data-filter=custom]');
  await compare('echo soft');
  check(await page.textContent('#compareName')===saved && await levels()==='+5.25 dB / −63.0 dB','Saved preset did not restore its gain and gate');
  check(!await page.isVisible('.comparePicker button'),'Can navigate outside filtered results');
  for(const [width,height] of [[320,640],[390,574],[720,430],[1320,900]]){
    await page.setViewportSize({width,height});
    check(await page.evaluate(()=>$$('.homeCompare,.compareBody,.comparePicker,.homeCompare table,.sheetActions')
      .every(el=>el.scrollWidth<=el.clientWidth+1)&&$('[data-preview]').getBoundingClientRect().bottom<=innerHeight),'Clipped comparison at '+width);
  }
  await page.keyboard.press('Escape');
  check(await page.evaluate(()=>document.activeElement.matches('.deskPreview')),'Escape lost the original preset');
  await page.press('.deskStar','Enter');
  await page.click('[data-filter=star]');
  await page.press('.deskStar','Enter');
  check(await page.evaluate(()=>document.activeElement===$('[data-reset-list]')),'Last favorite left the keyboard stranded');
  await page.keyboard.press('Enter');
  await page.click('[data-filter=all]');
  await compare('Classic');
  check(await levels()==='+4.0 dB / −39.0 dB','Fixed-level recipe failed to restore its level');
  await page.keyboard.press('ArrowRight');
  check(await page.textContent('#compareName')==='Classic · No AI','Keyboard did not browse search results');
  await page.click('[data-step="1"]');
  check(await page.textContent('#compareName')==='Studio Classic','Next did not wrap inside search results');
  await page.keyboard.press('Escape');
  await compare('Broadcast Clear');
  check(await levels()==='+19.25 dB / −42.0 dB','Factory preset changed the mic or room calibration');
  check(await page.evaluate(()=>{
    const from=$('.comparePlot .existing'),to=$('.comparePlot .proposed');
    return from.getAttribute('d')===$('#deskLine').getAttribute('d') && from.getAttribute('d')!==to.getAttribute('d') &&
      from.hasAttribute('stroke-dasharray') && !to.hasAttribute('stroke-dasharray');
  }),'Curves are indistinguishable');
  check(!writes.length && await page.evaluate(()=>JSON.stringify(cur))===before,'Browsing presets changed audio');
  const expected=await page.getAttribute('.comparePlot .proposed','d');
  await page.click('[data-preview]');
  await idle();
  check(await page.evaluate(()=>page==='mic'&&cur.gain===19.25&&cur.gate.thresh===-42),'Preview applied different factory settings');
  await page.evaluate(()=>go('home'));
  check(await page.getAttribute('#deskLine','d')===expected,'Preview curve differed from comparison');
  await compare('echo soft');
  await page.click('[data-preview]');
  await idle();
  check(await page.evaluate(()=>cur.gain===5.25&&cur.gate.thresh===-63),'Preview applied different saved settings');
  await page.evaluate(async name=>{
    takeState(await api('/api/revert',{}));
    takeState(await api('/api/presets/delete',{name,kind:'mic'}));
    takeState(await api('/api/bypass',{on:true}));
    go('home');
  },saved);
  await compare('Podcast Deep');
  check(await page.evaluate(()=>$$('.homeCompare tbody td:first-of-type').every(c=>c.textContent==='Off')&&
    !/,(?!35\.0)/.test($('.comparePlot .existing').getAttribute('d'))),'Bypassed EQ or effects presented as active');
  await page.keyboard.press('Escape');
  await page.evaluate(async()=>takeState(await api('/api/bypass',{on:false})));
  // Only simulate these states in the page. Do not start any live engine.
  check(await page.evaluate(()=>{
    const previous=clone(state);
    const row=$('.deskRow');
    state.presets=clone(state.presets);
    cur.mute=true;
    state.directHealth={status:'recovering'};
    state.live.protected=true;
    state.dirty=true;
    cur.enabled=false;
    syncAll();
    $('.deskCompare').click();
    const ok=row===$('.deskRow')&&$('#deskEngine').textContent==='Mute unconfirmed'&&$('#deskDelay').hidden&&
      $('#deskState').textContent.includes('Draft')&&$('[data-preview]').textContent==='Use in draft'&&
      $$('.homeCompare tbody td:first-of-type').every(c=>c.textContent==='Off');
    $('.homeCompare [data-cancel]').click();
    takeState(previous);
    return ok;
  }),'A draft, disabled processing or unconfirmed mute appeared active');
}
