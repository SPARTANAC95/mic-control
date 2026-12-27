// In-progress presses must never perform the opposite action following a refresh.
async page=>{
  if(new URL(page.url()).origin!=='http://127.0.0.1:47827')throw Error('Isolated server required.');
  const test=(ok,label)=>{if(!ok)throw Error(label);};
  const idle=()=>page.waitForFunction(()=>!!state && !actionBusy && !previewTimer && !previewPending &&
     !pendingWrites && !pingPending && !$('.app').inert);
  const pressed=async id=>{
    const button=page.locator(id);
    await button.scrollIntoViewIfNeeded();
    const box=await button.boundingBox();
    await page.mouse.move(box.x+box.width/2,box.y+box.height/2);await page.mouse.down();
  };
  const muted=()=>page.evaluate(()=>cur.mute);
  await idle();
  const saved=await page.evaluate(async()=>{
    const s=await api('/api/state');
    takeState(await api('/api/revert',{}));
    if(cur.mute)await mixer({micMute:false});
    go('mic');
    return s;
  });
  const posts=[];
  page.on('request',r=>{
    if(r.method()==='POST')posts.push({path:new URL(r.url()).pathname,body:r.postDataJSON()});
  });
  const remote=on=>page.evaluate(async on=>takeState(await api('/api/mixer',{micMute:on})),on);
  try {
    test(await page.evaluate(()=>{
      const snapshot=clone(state);
      try {
        state.live.protected=true;
        state.dirty=true;
        go('home');
        for(const enabled of [true,false]){
          state.applied.enabled=enabled;
          cur.enabled=!enabled;
          renderStatus();
          if(($('#stLive span').textContent==='Effects off')===enabled ||
             ($('#deskCount').textContent==='Effects off')===enabled ||
             !$('#deskGain').getAttribute('aria-label').includes('Saved gain'))return false;
        }
        return true;
      }finally{takeState(snapshot);go('mic');}
    }),'Protected controls described the draft as the active effects');
    await pressed('#stMute');await remote(true);await page.mouse.up();await idle();
    test(await muted() && posts.length===1,'Releasing Mute turned another window’s mute off');
    await pressed('#stMute');await remote(false);await remote(true);await page.mouse.up();await idle();
    test(await muted() && posts.length===3,'An old unmute survived another mute cycle');
    await page.focus('#stMute');await page.keyboard.down('Space');
    await remote(false);await remote(true);await page.keyboard.up('Space');await idle();
    test(await muted() && posts.length===5,'Stale Space release unmuted a new session');
    await page.evaluate(()=>{state.directHealth.status='recovering';renderStatus();});
    await page.keyboard.press('Control+m');await idle();
    test(await muted() && await page.isDisabled('#stMute') && posts.length===5,'Offline input could be unmuted');
    await page.evaluate(async()=>takeState(await api('/api/state')));
    // Delay only the fixture response. Show progress without optimistic confirmation.
    let resume;
    const held=new Promise(resolve=>{resume=resolve;});
    await page.route('**/api/mixer',async route=>{await held;await route.continue();},{times:1});
    try {
      await page.click('#stMute');
      await page.waitForSelector('#stMute[aria-busy=true]');
      test(await muted() && await page.isDisabled('#stMute') &&
        (await page.innerText('#stMute')).includes('Unmuting'),'Delayed switch announced success');
    } finally {resume();}
    await idle();
    const last=posts.at(-1).body;
    test(!(await muted()) && last.expectedSwitchId && last.deviceId && last.expectedCable===false,'Unmute had no input guard');
    await page.focus('#stMute');await page.keyboard.down('Enter');await idle();
    await page.keyboard.down('Enter');await page.keyboard.up('Enter');await idle();
    test(await muted(),'Holding Enter toggled mute twice');

    // Someone can stop a monitor while the original Stop button is held.
    await page.evaluate(()=>{state.monitor.on=true;renderMonitor();});
    await pressed('#stMonitor');
    await page.evaluate(()=>{state.monitor.on=false;renderMonitor();});
    await page.mouse.up();await idle();
    test(!posts.some(p=>p.path==='/api/monitor'),'Releasing Stop restarted the monitor');

    // A second Studio can switch inputs without changing a single effect.
    await page.evaluate(async()=>{
      cur.gain=cur.gain===8?9:8;changed();await flushPreview();
      const incoming=clone(state);
      const twin={...currentDevice(),id:'test-only-other-device',name:'Second input'};
      incoming.deviceId=twin.id;incoming.devices.push(twin);
      mergeWhileEditing(incoming);mergeWhileEditing(clone(incoming));
    });
    const before=posts.length;
    await page.keyboard.press('Control+s');await idle();
    test(await page.evaluate(()=>previewConflict && deviceConflict && $('#applyBtn').disabled) && posts.length===before,
      'Same settings on a changed input allowed a stale save');
    await page.click('#revertBtn');await idle();
    test(!await page.evaluate(()=>previewConflict) && posts.length===before,'Resolving a device conflict sent a write');
    await page.click('#revertBtn');await idle();
    test(posts.at(-1).path==='/api/revert' && posts.at(-1).body.expectedDeviceId,'Revert had no input guard');
    await page.evaluate(async()=>{cur.gain=cur.gain===9?8:9;changed();await apply();});
    test(posts.slice(-2).every(p=>p.body.expectedDeviceId) && posts.at(-1).path==='/api/apply','Apply or preview had no device guard');

    // The old device would lose its Windows mute. Cancel is the safe default,
    // and an intervening mute cycle must invalidate even an accepted warning.
    await page.evaluate(async()=>{
      takeState(await api('/api/mixer',{micMute:true}));
      go('settings');
    });
    const selectSecond=async()=>{
      await page.evaluate(()=>{
        state.devices=state.devices.filter(d=>d.id!=='second');
        state.devices.push({...currentDevice(),id:'second',name:'Headset'});
        renderDevices();
      });
      await page.selectOption('#deviceSel','second');
      await page.waitForSelector('.inputSheet');
    };
    const original=await page.inputValue('#deviceSel');
    const guards=posts.length;
    await selectSecond();
    test(await page.evaluate(()=>document.activeElement.matches('.inputSheet [data-cancel]')),
      'Cancel was not focused for a muted device switch');
    test(await page.inputValue('#deviceSel')===original,'Unconfirmed device appeared selected');
    await page.keyboard.press('Enter');await idle();
    test(posts.length===guards && await muted(),'Cancelled device switch sent an edit');
    await selectSecond();
    const stamp=await page.evaluate(()=>state.switchId);
    await page.evaluate(async()=>{
      await api('/api/mixer',{micMute:false});
      await api('/api/mixer',{micMute:true});
    });
    await page.click('#switchInput');
    await idle();
    const switching=posts.at(-1);
    test(switching.path==='/api/device' && switching.body.releaseMute===true && switching.body.expectedSwitchId===stamp &&
      switching.body.expectedDeviceId===original && switching.body.id==='second' && posts.length===guards+3,
      'Device confirmation followed live changes or sent an unnecessary preview');
    test((await page.innerText('#toast')).includes('switches changed') && await muted() &&
      await page.inputValue('#deviceSel')===original,'A stale switch was not safely refused');
    // Recovery can preserve a mute by label without guessing between two
    // physically present microphones with the same name.
    await page.evaluate(()=>{
      state.deviceId=null;state.inputNeedsSelection=true;renderDevices();
    });
    test(await page.locator('#deviceSel option:checked').innerText()==='Choose a microphone',
      'Ambiguous input was described as missing');
    await page.selectOption('#deviceSel',original);
    await page.waitForSelector('.inputSheet');
    await page.keyboard.press('Escape');await idle();
    test(posts.length===guards+3,'Cancelling recovery input selection moved its mute');
  }finally{
    await page.evaluate(async s=>{
      takeState(await api('/api/revert',{}));
      if(cur.mute!==s.applied.mute)await mixer({micMute:s.applied.mute});
      await api('/api/preview',{settings:s.applied});
      takeState(await api('/api/apply',{expectedSettings:s.applied}));
      if(s.dirty)await api('/api/preview',{settings:s.current});
    },saved);
  }
}
