// A stalled local controller must not leave stale mute or hidden keyboard actions.
async page=>{
  if(new URL(page.url()).origin!=='http://127.0.0.1:47827')throw Error('Only use the private server.');
  const check=(ok,why)=>{if(!ok)throw Error(why);};
  await page.waitForFunction(()=>!!state && !actionBusy && !pingPending && !$('.app').inert);
  const original=await page.evaluate(async()=>{
    clearTimeout(heartbeat);
    const s=await api('/api/state');
    takeState(await api('/api/revert',{}));await mixer({micMute:true});
    go('home');$('#deskGain').focus();
    cur.gain=cur.gain===6?7:6;changed();await flushPreview();
    clearTimeout(heartbeat);
    // Simulate a network stack waiting for the caller's timeout signal.
    const normal=window.fetch.bind(window);
    window.testFault='stall';window.testPosts=[];window.testPings=0;
    window.fetch=(url,options={})=>{
      if(options.method==='POST')window.testPosts.push(url);
      if(url.startsWith('/api/ping') && window.testFault){
        window.testPings++;
        if(window.testFault==='stall')return new Promise((_,reject)=>{
          options.signal.addEventListener('abort',()=>reject(options.signal.reason),{once:true});
        });
        return Promise.reject(Error('Fixture controller disconnected'));
      }
      return normal(url,options);
    };
    window.restoreFetch=()=>{window.fetch=normal;};
    return s;
  });
  try{
    const snapshot=await page.evaluate(async()=>{
      const began=performance.now();
      await Promise.all([ping(),ping(),ping()]);
      return {time:performance.now()-began,calls:window.testPings,held:cur.gain,disabled:$('#stMute').disabled,
        text:$('#stLive').innerText,offline:offline.open,misses};
    });
    check(snapshot.time<3500 && snapshot.calls===1,'Stale heartbeat hung or stacked requests');
    check(snapshot.disabled && snapshot.text.includes('Checking') && !snapshot.offline && snapshot.misses===1,
      'First missed check presented a confirmed mute or a blocking dialog');
    await page.evaluate(async()=>{window.testFault='lost';await ping();});
    check(await page.evaluate(()=>offline.open && document.activeElement===retryButton),'Retry did not receive focus');
    for(const key of ['Control+s','Control+k','Control+p','Control+g','Control+b','Control+m','Alt+a','F1','Escape'])
      await page.keyboard.press(key);
    check(await page.evaluate(()=>offline.open && !$('.modal') && !window.testPosts.length && page==='home'),
      'A shortcut operated a hidden control during disconnection');
    await page.evaluate(()=>window.testFault=null);
    await page.keyboard.press('Enter');
    await page.waitForFunction(()=>!offline.open && !pingPending);
    check(await page.evaluate(gain=>!misses && cur.mute && !$('#stMute').disabled && cur.gain===gain &&
      document.activeElement===$('#deskGain') && !window.testPosts.length,snapshot.held),'Recovery did not restore controls, focus or draft');

    // An existing voice dialog must remain dismissible throughout an outage.
    await page.evaluate(()=>{go('mic');$('#voiceCheckBtn').click();});
    await page.waitForSelector('.voice-check [data-vc=close]');
    await page.evaluate(async()=>{window.testFault='lost';await ping();await ping();});
    check(!await page.isVisible('#offline'),'A voice dialog was covered by Retry');
    await page.click('[data-vc=close]');
    await page.waitForSelector('#offline[open]');
    await page.evaluate(()=>window.testFault=null);
    await page.click('#retryBtn');
    await page.waitForFunction(()=>!offline.open && !pingPending);
  } finally {
    await page.evaluate(async s=>{
      window.restoreFetch();engineBack();
      takeState(await api('/api/revert',{}));
      if(cur.mute!==s.current.mute)await mixer({micMute:s.current.mute});
      if(s.dirty)await api('/api/preview',{settings:s.current});
      scheduleHeartbeat();
    },original);
  }
}
