// Disposable fixture only. These entry points must never start capture on their own.
async page => {
  if(new URL(page.url()).port!=='47827')throw Error('Use the isolated server.');
  const check=(ok,msg)=>{if(!ok)throw Error(msg);};
  const idle=()=>page.waitForFunction(()=>!actionBusy&&!previewTimer&&!previewPending&&!pingPending&&!$('.app').inert);
  const enter=async (target,value)=>{
    await page.click(target);
    await page.fill('#exactInput',value);
    await page.press('#exactInput','Enter');
    await page.waitForSelector('.numberSheet',{state:'detached'});
  };
  await idle();
  const saved=await page.evaluate(async()=>{
    takeState(await api('/api/revert',{}));
    go('home');
    return clone(state.applied);
  });
  const gain=saved.gain===6.25?5.25:6.25;
  const threshold=saved.gate.thresh===-43?-42:-43;
  const hz=saved.presence.freq===4175?4225:4175;
  await page.evaluate(()=>toast('Old confirmation'));
  await page.click('#deskGain');
  check(!await page.locator('#toast.show').count(),'An old notification covered the editor');
  for(const invalid of ['25','2.345','6.5 Hz','--2']){
    await page.fill('#exactInput',invalid);await page.press('#exactInput','Enter');
    check(await page.isVisible('#valueError') && await page.evaluate(()=>!state.dirty),'Invalid input changed the mix');
  }
  await page.keyboard.press('Escape');
  check(await page.evaluate(()=>document.activeElement===$('#deskGain')),'Escape did not restore focus');
  await enter('#deskGain',String(gain).replace('.',',')+' dB');
  check((await page.textContent('#deskGain')).includes(String(gain)),'Exact input rounded in Home');
  await page.press('#deskGain','Control+ArrowUp');
  check(await page.evaluate(()=>cur.gain)===gain+.5,'Keyboard gain step failed');
  await page.press('#deskGain','Control+ArrowDown');
  await page.press('#deskGain','Control+p');
  check((await page.textContent('#cmd0 small')).endsWith(' preset'),'Presets were not prioritized');
  await page.keyboard.press('Escape');
  const name=await page.locator('.deskPreview b').first().textContent();
  await page.fill('#presetSearch',name);
  await page.press('#presetSearch','Control+ArrowUp');
  check(await page.evaluate(()=>cur.gain)===gain,'Search input changed gain');
  await page.press('#presetSearch','ArrowDown');
  check(await page.evaluate(()=>document.activeElement.matches('.deskPreview') && !!$('.toneShape path')),'Search did not focus a preset with its EQ curve');
  await page.keyboard.press('Escape');await page.keyboard.press('Escape');
  check(!await page.inputValue('#presetSearch'),'Escape did not clear the search');

  await page.click('[data-go=mic]');
  await enter('.band-cell[data-key=presence] span',(hz/1000)+' kHz');
  await page.locator('#gateCtl input').first().press('Enter');
  await page.fill('#exactInput','−'+Math.abs(threshold)+' dB');
  await page.press('#exactInput','Enter');
  // Exercise both model labels even when the fixture starts with suppression off.
  await page.evaluate(()=>{
    cur.denoise.model=state.applied.denoise.model==='df3'?'rnnoise':'df3';
    cur.denoise.strength=state.applied.denoise.strength==='medium'?'light':'medium';
    changed();
  });
  await idle();
  await page.click('#reviewChanges');
  const review=await page.innerText('.reviewList');
  check(['DeepFilterNet3','RNNoise','Medium'].every(label=>review.includes(label)),'Raw engine values in Review');
  await page.getByRole('button',{name:'Restore Input gain',exact:true}).click();
  const intact=()=>page.evaluate(({threshold,hz})=>cur.gate.thresh===threshold&&cur.presence.freq===hz,{threshold,hz});
  check(await page.evaluate(()=>cur.gain)===saved.gain && await intact(),'Restoring gain changed the gate or frequency');
  await page.click('#undoBtn');
  check(await page.evaluate(()=>cur.gain)===gain && await intact(),'Undo did not bring back just the restored gain');
  await idle();
  await page.click('#reviewChanges');
  // Another window changes only the gate while Review is open.
  await page.evaluate(async()=>{
    const settings=clone(cur);
    settings.gate.thresh=-36;
    await api('/api/preview',{settings});
  });
  await page.click('#reviewApply');
  await idle();
  const other=await page.evaluate(async()=>{
    const result=await api('/api/state');
    return {applied:result.applied,gate:result.current.gate.thresh,conflict:!!previewFailure&&!!$('[data-act=retry-preview]')};
  });
  check(other.conflict && other.gate===-36 && JSON.stringify(other.applied)===JSON.stringify(saved) && await intact(),
    'A competing threshold was saved, replaced, or silently accepted');
  await page.click('#revertBtn');await idle();
  check(await page.evaluate(()=>cur.gate.thresh===-36),'Use latest discarded the competing preview');
  await page.evaluate(async()=>takeState(await api('/api/revert',{})));

  // A tray registration takes precedence, except when registration failed.
  const clicks=await page.evaluate(()=>{
    const original=state.hotkeys, button=$('#stMute');
    let count=0; button.click=()=>count++;
    const press=opts=>button.dispatchEvent(new KeyboardEvent('keydown',{key:'m',bubbles:true,ctrlKey:true,...opts}));
    try {
      state.hotkeys={tray:true,ok:true,mute:'ctrl+m'};
      press(); state.hotkeys.ok=null; press();
      const global=count;
      state.hotkeys.ok=false;
      press({shiftKey:true});press({repeat:true});press({isComposing:true});
      const ignored=count;
      press();return [global,ignored,count];
    } finally {delete button.click;state.hotkeys=original;}
  });
  check(clicks.join()==='0,0,1','Shortcut was doubled, stolen or suppressed');
  await page.addInitScript(()=>{
    window.captureRequests=0;
    navigator.mediaDevices.getUserMedia=async()=>{window.captureRequests++;throw Error('Unexpected capture');};
  });
  const url=new URL(page.url());url.searchParams.set('shortcut','1');url.hash='voice-check';
  await page.goto(url.href);
  for(let i=0;i<2;i++) {
    if(i)await page.evaluate(()=>location.hash='voice-check');
    await page.waitForSelector('.voice-check [data-vc=record]');
    check(await page.evaluate(()=>!location.hash && !window.captureRequests),'Voice check auto-recorded or left a stale shortcut');
    await page.click('[data-vc=close]');
  }
  await page.addInitScript(()=>{
    window.chrome ??= {};
    window.chrome.webview={
      postMessage(data){
        if(data==='ready')window.hostReady=true;
        if(data==='mini'||data==='mini-blocked')window.miniResponse=data;
      },
      addEventListener(name,handler){if(name==='message')window.navigateStudio=data=>handler({data});}
    };
  });
  await page.reload();await page.waitForFunction(()=>window.hostReady);
  const host=data=>page.evaluate(data=>window.navigateStudio(data),data);
  const mini=async allowed=>{
    const reply=await page.evaluate(()=>{
      window.miniResponse=null;
      window.navigateStudio('mini');
      return window.miniResponse;
    });
    check(reply===(allowed?'mini':'mini-blocked'),'Unexpected Mini response '+reply);
  };
  await mini(true);
  for(const key of ['bass','mud','presence','sibilance','air','lowcut']){
    await host('eq-'+key);
    check(await page.evaluate(key=>key==='lowcut'?!!document.activeElement.closest('#lowcutCtl'):
      Studio.selected===key && document.activeElement.closest('.band-cell')?.dataset.key===key,key),'Wrong Studio destination for '+key);
  }
  await host('auto-level');await page.waitForSelector('.wiz [data-w=start]');await page.click('[data-w=cancel]');
  await host('check');await page.waitForSelector('.voice-check [data-vc=record]');
  await mini(false);
  check(await page.isVisible('.voice-check [data-vc=record]'),'Mini dismissed Voice check');
  await host('overview');
  check(await page.isVisible('.voice-check [data-vc=record]'),'Overview dismissed Voice check');
  await page.click('[data-vc=close]');
  check(await page.evaluate(()=>!window.captureRequests&&!state.dirty),'Native navigation changed settings or started capture');
  await page.click('#boostDial .val');
  await mini(false);
  check(await page.isVisible('.numberSheet .miniNote'),'Mini hid the value editor or obscured its warning');
  await page.fill('#exactInput',String(gain));
  await page.press('#exactInput','Enter');
  await idle();await mini(false);
  check(await page.evaluate(()=>cur.gain)===gain,'Mini discarded a pending preview');
  await page.click('#revertBtn');await idle();
  const busy=await page.evaluate(()=>{
    const cases=[];
    const reject=()=>{window.navigateStudio('mini');cases.push(window.miniResponse);};
    const set=(field,test)=>{const value=field.hidden;field.hidden=false;try{test();}finally{field.hidden=value;}};
    try{
      micOpening=Promise.resolve();reject();micOpening=null;
      cancelTest=()=>{throw Error('Mini cancelled an active take');};reject();cancelTest=null;
      set($('#cpStop'),reject);set($('#ccClear'),reject);
      const pending=api('/api/revert',{});
      reject();
      return pending.then(()=>cases);
    }finally{micOpening=null;cancelTest=null;}
  });
  check(busy.length===5&&busy.every(value=>value==='mini-blocked'),'Mini interrupted active audio or a pending write');
  await mini(true);
  await page.evaluate(()=>go('mic'));
  for(const [width,height] of [[1178,750],[923,592],[390,720],[320,640]]){
    await page.setViewportSize({width,height});
    const fits=await page.evaluate(async()=>{
      await new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve)));
      return document.documentElement.scrollWidth<=innerWidth+1 && $('#scroll').scrollWidth<=$('#scroll').clientWidth+1 &&
        (innerWidth<880 || $('#eqFaders').getBoundingClientRect().bottom<=$('.status').getBoundingClientRect().top);
    });
    check(fits,'Studio controls overflow at '+width+'×'+height);
  }
}
