// Disposable test server, headless Chromium muted, fully synthetic microphone and local takes.
async page=>{
  if(new URL(page.url()).port!=='47827')throw Error('Use the isolated server.');
  const check=(ok,reason)=>{if(!ok)throw Error(reason);};
  const idle=()=>page.waitForFunction(()=>state && !actionBusy && !document.querySelector('.app').inert);
  const open=()=>page.click('#voiceLabBtn');
  const exit=async()=>{await page.keyboard.press('Escape');await idle();};
  const main=()=>page.evaluate(()=>JSON.stringify([cur,state.applied,bypass]));
  const status=()=>page.evaluate(()=>api('/api/state'));
  const screenshot=name=>page.screenshot({path:'output/lab-'+name+'.png'});
  await page.addInitScript(()=>{
    const test=window.labTest={streams:[],contexts:[],requests:0};
    const media=new EventTarget();
    media.enumerateDevices=async()=>[{kind:'audioinput',deviceId:'mock',label:'Analogue 1 + 2 (Focusrite USB Audio)'},
      {kind:'audiooutput',deviceId:'default',label:'Default - Headphones (Mock)'}];
    media.getUserMedia=async()=>{
      ++test.requests;
      if(test.delay)await new Promise(res=>test.resolve=res);
      const ctx=new AudioContext({sampleRate:48000}), dest=ctx.createMediaStreamDestination(), osc=ctx.createOscillator(),gain=ctx.createGain();
      gain.gain.value=.0008;osc.frequency.value=220;osc.connect(gain).connect(dest);osc.start();await ctx.resume();
      const track=dest.stream.getAudioTracks()[0], format=track.getSettings();
      track.getSettings=()=>({...format,deviceId:"mock"});
      test.gain=gain;test.streams.push(dest.stream);test.contexts.push(ctx);return dest.stream;
    };
    Object.defineProperty(navigator,'mediaDevices',{value:media});
    window.addEventListener('pagehide',()=>test.contexts.forEach(c=>c.close()));
  });
  await page.reload();await idle();await page.click('[data-go=mic]');
  if(await page.isEnabled('#revertBtn')){await page.click('#revertBtn');await idle();}
  await page.evaluate(async()=>{
    if(cur.mute)await mixer({micMute:false});
    if(cur.route==='guitar')await mixer({guitarOn:false});
    state.monitor.output='default';
  });
  const initial=await main();
  await open();
  await page.evaluate(()=>labTest.delay=true);
  await page.click('#vlRecord');
  await page.waitForFunction(()=>!!labTest.resolve);
  await exit();
  await page.evaluate(()=>{labTest.delay=false;labTest.resolve();});
  await page.waitForFunction(()=>labTest.streams.length===1 && !labTest.streams[0].active);
  await page.evaluate(()=>labTest.requests=0);
  check(!(await status()).bypass,'Delayed permission changed A/B');
  const leaseRequests=[];
  page.on('request',r=>{if(r.url().endsWith('/api/voice/begin'))leaseRequests.push(r.url());});
  await open();await screenshot('start');
  check(await page.evaluate(()=>labTest.requests===0),'Lab opened a mic on entry');
  for(const width of [320,390,720,795,1024,1320]){
    await page.setViewportSize({width,height:width<400?660:900});
    check(await page.evaluate(()=>{const p=document.querySelector('.vl');return p.scrollWidth<=p.clientWidth+1;}),'Lab overflow at '+width);
  }
  const wave=await page.evaluate(()=>{
    const w=new Worker('/voice-worker.js');
    const samples=new Float32Array(48000*9);
    for(let i=0;i<samples.length;i++)samples[i]=Math.sin(Math.PI*2*200*i/48000)*(i<144000?.0004:.03);
    return new Promise((resolve,reject)=>{
      w.onmessage=({data})=>{
        w.terminate();if(data.error)return reject(Error(data.error));
        const reader=new FileReader();reader.onload=()=>resolve(reader.result.split(',')[1]);reader.readAsDataURL(new Blob([data.result]));
      };
      w.onerror=e=>reject(Error(e.message));w.postMessage({id:1,action:'wav',samples});
    });
  });
  await page.setInputFiles('#vlFile',{name:'Practice.wav',mimeType:'audio/wav',buffer:Buffer.from(wave,'base64')});
  await page.waitForFunction(()=>document.querySelector('#vlStats b')||!document.querySelector('#vlAlert').hidden);
  await page.waitForFunction(()=> !document.querySelector('#vlRetry').hidden || ['original','current','classic','custom','opus'].every(id=>!document.querySelector('[data-track="'+id+'"]').disabled),null,{timeout:30000});
  check(!await page.isVisible('#vlRetry'),await page.textContent('#vlStatus'));
  check((await main())===initial,'Import changed live settings');
  check(await page.evaluate(()=>labTest.requests===0),'Import opened the microphone');
  await screenshot('comparison');
  await page.click('#vlPlay');await page.waitForFunction(()=>+document.querySelector('#vlSeek').value>3.15);
  const pos=await page.inputValue('#vlSeek');
  await page.click('[data-track=opus]');
  check(+(await page.inputValue('#vlSeek'))>=+pos,'Switch restarted take');
  await page.click('#vlBlind');await page.click('#vlShuffle');
  check(!await page.isVisible('#vlTracks') && !await page.isVisible('#vlResults'),'Blind labels visible');
  await page.keyboard.press('b');
  check(await page.getAttribute('[data-blind="1"]','aria-pressed')==='true','Blind B did not select');
  await page.click('#vlReveal');check((await page.textContent('#vlRevealText')).includes('B —'),'Missing reveal');
  await page.click('#vlPlay');
  await page.click('#vlAudition');
  await page.waitForSelector('[data-track=tuned][aria-pressed=true]',{timeout:25000});
  check(await main()===initial,'Listening sent an edit to the live mic');
  await page.fill('#vlName','Lab reference test');await page.click('#vlSave');
  await page.waitForFunction(()=>state.presets.some(p=>p.name==='Lab reference test'));
  check(await main()===initial,'Preset save changed the mix');
  await page.setViewportSize({width:320,height:680});
  check(await page.evaluate(()=>{const p=document.querySelector('.vl');return p.scrollWidth<=p.clientWidth+1;}),'Mobile calibration overflow');
  await screenshot('mobile');
  await page.setViewportSize({width:1320,height:900});
  const exported=page.waitForEvent('download');await page.click('#vlExport');const file=await exported;
  check(file.suggestedFilename()==='Voice-reference.wav','Incorrect reference download');
  await page.click('#vlPreview');await idle();
  check(await page.evaluate(()=>state.dirty && cur.gain!==state.applied.gain),'Preview failed');
  await page.click('#revertBtn');await idle();check(await main()===initial,'Revert failed');
  await page.evaluate(async()=>takeState(await api('/api/presets/delete',{name:'Lab reference test',kind:'mic'})));
  await open();await page.click('#vlRecord');
  await page.waitForFunction(()=>VoiceLab.measuring);
  await exit();
  check(!(await status()).bypass && await page.evaluate(()=>labTest.streams.every(s=>!s.active)),'Closing lab left mic or bypass active');
  await page.click('#abBtn');await idle();await open();await page.click('#vlRecord');
  await page.waitForFunction(()=>VoiceLab.measuring);await page.click('#vlCancel');
  await page.waitForFunction(()=>!VoiceLab.measuring);
  check((await status()).bypass,'Cancel lost previous A/B');
  await exit();await page.click('#abBtn');await idle();
  await open();await page.click('#vlRecord');await page.waitForFunction(()=>VoiceLab.measuring);
  await page.waitForFunction(()=>document.querySelector('#vlPrompt').textContent==='Speak normally');
  await page.evaluate(()=>labTest.gain.gain.value=.06);
  await page.waitForSelector('#vlFinish:enabled');
  check((await page.textContent('#vlInputPeak')).includes('dBFS'),'Missing live peak feedback');
  await page.click('#vlFinish');
  await page.waitForSelector('#vlStats b');
  check(!(await status()).bypass && await page.evaluate(()=>labTest.streams.every(s=>!s.active)),'Take did not restore mic');
  await exit();
  check(await main()===initial,'Measurements left a changed mix');
  const previous=leaseRequests.length;
  await page.evaluate(async()=>takeState(await api('/api/detach',{})));
  await open();
  check((await page.textContent('#vlNotice')).includes('disconnected'), 'Detached help is incorrect');
  await page.click('#vlRecord');
  await page.waitForFunction(()=>document.querySelector('#vlPrompt').textContent==='Speak normally');
  await page.evaluate(()=>labTest.gain.gain.value=.052);
  await page.waitForSelector('#vlStats b',{timeout:23000});
  check((await status()).apo.detached && previous===leaseRequests.length,'Detached measurement reconnected the user');
  check(!await page.isVisible('#vlPreview') && await page.evaluate(()=>labTest.streams.every(s=>!s.active)),'Detached take leaked capture');
  await page.waitForSelector('[data-track=opus]:enabled',{timeout:24000});
  check((await page.textContent('#vlClock')).endsWith('0:20'), 'Full-length capture was truncated');
  await exit();
  await page.evaluate(async()=>takeState(await api('/api/hook',{})));
  await open();await page.uncheck('#vlRoom');
  const rust = await page.isVisible('#vlNative');
  let attempts=0;
  if (rust) {
    await page.check('#vlNative');
    // Simulate a previous take still occupying a render slot when the lab reopens.
    await page.route('**/api/voice/render', route=>{
      if(route.request().headers()['x-mic-profile']==='adaptive'){
        attempts++;
        if(attempts===1)return route.fulfill({status:429,body:'{}'});
        if(attempts===2)return route.abort('connectionreset');
      }
      return route.continue();
    });
  }
  await page.setInputFiles('#vlFile',{name:'Practice.wav',mimeType:'audio/wav',buffer:Buffer.from(wave,'base64')});
  await page.waitForSelector('[data-track=original]:enabled');
  if (rust) {
    await page.waitForSelector('[data-track=current]:enabled',{timeout:24000});
    check((await page.textContent('#vlDevice')).includes('Rust Live'),'Missing Rust renderer indicator');
    await page.waitForSelector('[data-track=variant]:enabled',{timeout:24000});
    check(attempts>=3 && attempts<=6,'Render retry count out of bounds');
    check(await page.textContent('[data-track=current] b')==='Standard' &&
      await page.textContent('[data-track=variant] b')==='Adaptive','Profile labels are incorrect');
    check(await page.isChecked('#vlMatch'),'Level matching was not enabled');
    await page.click('[data-track=variant]');
    check((await page.textContent('#vlCaption')).includes('Adaptive'),'Cannot tell the two sounds apart');
    await page.waitForSelector('#vlBlind:enabled',{timeout:24000});
    await page.click('#vlBlind');
    check(await page.inputValue('#vlA')==='current' && await page.inputValue('#vlB')==='variant','Wrong blind comparison');
    await page.screenshot({path:'output/profile-compare.png'});
    await page.click('#vlBlind');
  }
  check((await page.textContent('#vlAdvice')).includes('Comparison only'),'Room-free comparison offered live calibration');
  await exit();
}
