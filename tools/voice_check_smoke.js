// Only for ui_fixture.py with muted Chromium and a generated tone.
async page => {
  if (new URL(page.url()).port !== '47827') throw Error('Use the isolated server.');
  const check=(ok,msg)=>{if(!ok) throw Error(msg);};
  await page.addInitScript(()=>{
    const test=window.testVoice={streams:[],urls:new Map(),plays:0,contexts:[],requests:0};
    window.chrome??={};
    window.chrome.webview={
      postMessage(data){ test.reply=data; },
      addEventListener(name,handler){if(name==='message')test.navigate=data=>handler({data});}
    };
    const original=URL.createObjectURL.bind(URL), revoke=URL.revokeObjectURL.bind(URL);
    URL.createObjectURL=blob=>{const url=original(blob);test.urls.set(url,blob);return url;};
    URL.revokeObjectURL=url=>{test.urls.delete(url);revoke(url);};
    const play=HTMLMediaElement.prototype.play;
    HTMLMediaElement.prototype.play=function(){test.plays++;return play.call(this);};
    Object.defineProperty(navigator,'mediaDevices',{value:{
      async enumerateDevices(){return [{kind:'audioinput',deviceId:'mock',label:'Analogue 1 + 2 (Focusrite USB Audio)'},
        {kind:'audiooutput',deviceId:'default',label:'Default - Headphones (Mock)'}];},
      async getUserMedia(){
        ++test.requests;
        if(test.delay)await new Promise(resolve=>test.pending=resolve);
        const ctx=new AudioContext({sampleRate:48000}), dest=ctx.createMediaStreamDestination();
        const tone=ctx.createOscillator(), amp=ctx.createGain();
        amp.gain.value=.1;tone.frequency.value=220;tone.connect(amp);amp.connect(dest);tone.start();await ctx.resume();
        const track=dest.stream.getAudioTracks()[0], format=track.getSettings();
        track.getSettings=()=>({...format,deviceId:test.wrong ? "other" : "mock"});
        test.contexts.push(ctx);test.streams.push(dest.stream);return dest.stream;
      }
    }});
    window.addEventListener('pagehide',()=>test.contexts.forEach(c=>c.close()));
  });
  await page.reload();await page.waitForFunction(()=>!document.querySelector('.app').inert);
  await page.click('[data-go=mic]');
  const classic=page.locator('#micBuiltins .pitem').filter({hasText:'Studio Classic'});
  const hardware=()=>page.evaluate(()=>JSON.stringify([cur.guitar,cur.route,cur.mute]));
  const kept=await hardware();
  await classic.click();
  check(kept===await hardware(),'Classic changed hardware');
  const baseline=await page.evaluate(()=>structuredClone(cur));
  check(baseline.gain===4&&baseline.gate.thresh===-39&&baseline.bass.gain===7&&baseline.comp.thresh===-26&&baseline.comp.makeup===7&&baseline.deesser.thresh===-32&&baseline.denoise.on,'Classic values lost');
  await page.locator('#micBuiltins .pitem').filter({hasText:'No AI'}).click();
  baseline.denoise.on=false;
  check(await page.evaluate(()=>JSON.stringify(cur))===JSON.stringify(baseline),'No AI changed other controls');
  await classic.click();
  await page.evaluate(()=>{state.level={when:'2026-12-15',speech:-46.5,noise:-75.9,gain:24};state.monitor.output='default';});
  const open=()=>page.click('#voiceCheckBtn'), record=()=>page.click('[data-vc=record]');
  const close=()=>page.keyboard.press('Escape');
  const clean=()=>page.evaluate(()=>testVoice.streams.every(s=>!s.active)&&!stream&&!testVoice.urls.size);
  await open();
  check(await page.evaluate(()=>!testVoice.streams.length),'Opened input before recording');
  check(await page.locator('.check-level.caution').isVisible(),'Quiet gate warning missing');
  await page.screenshot({path:'output/voice-check.png'});
  await page.setViewportSize({width:320,height:660});
  check(await page.evaluate(()=>{const m=document.querySelector('.voice-check .modal-panel');return m.scrollWidth<=m.clientWidth+1;}),'Narrow voice check overflow');
  await page.setViewportSize({width:1320,height:900});
  await record();await page.waitForSelector('[data-vc=pcm]:enabled',{timeout:10000});
  await page.waitForSelector('.check-results:visible',{timeout:2500});
  check(await page.textContent('[data-vc=peak]')==='-20.0 dBFS','Measured PCM peak differs from the generated tone');
  check(await page.textContent('[data-vc=clipped]')==='0','False clipping detected');
  check(parseFloat(await page.textContent('[data-vc=duration]'))>5.5,'Truncated waveform');
  await page.locator('.voice-check .modal-panel').screenshot({path:'output/voice-report.png'});
  const formats=await page.evaluate(async()=> {
    const c=testVoice.contexts[0];const result=[];
    for(const file of testVoice.urls.values()){
      const buf=await c.decodeAudioData(await file.arrayBuffer());
      result.push([file.type,buf.numberOfChannels,buf.duration,Math.max(...buf.getChannelData(0).subarray(24000,48000))]);
    }
    return result;
  });
  console.log('Local check',formats);
  check(formats.length===2&&formats.every(f=>f[1]===1&&f[2]>5.5&&f[2]<6.7&&f[3]>.05),'Invalid mono comparison');
  check(formats.some(f=>f[0].includes('opus'))&&formats.some(f=>f[0].includes('pcm')),'Wrong formats');
  check(await page.evaluate(()=>!stream&&testVoice.plays===0),'Mic or playback active after capture');
  // A different window changed the gain after this panel opened. Catch the
  // stale settings before requesting a new stream, keeping the existing take.
  const changedInput=()=>page.waitForFunction(()=>$('.check-capture [role=status]')?.textContent.includes('Mic settings changed'));
  await page.evaluate(()=>api('/api/preview',{settings:{...cur,gain:cur.gain+1}}));
  await record();await changedInput();
  check(await page.evaluate(()=>testVoice.requests===1 && testVoice.urls.size===2 &&
    !$('.check-results').hidden && !$('[data-vc=pcm]').disabled && temporaryAudio.has('check')),
    'Changed gain reopened the input or discarded the existing comparison');
  await page.evaluate(()=>api('/api/preview',{settings:cur}));
  check(await page.evaluate(()=>{
    if(!temporaryAudio.has('check'))return false;
    testVoice.navigate('overview');
    return testVoice.reply==='overview-blocked' && testVoice.urls.size===2;
  }),'Overview discarded a temporary take or it was unprotected on close');
  // The modal deliberately defers the normal Studio refresh. A different
  // window can still change the output or start monitoring during that time.
  for (const change of [{output:'replacement'},{on:true}]) {
    const changed=async route=>{
      const response=await route.fetch(), json=await response.json();
      Object.assign(json.monitor,change);
      await route.fulfill({response,json});
    };
    await page.route('**/api/state',changed);
    try {
      await page.click('[data-vc=pcm]');
      await page.waitForFunction(()=>testVoice.plays || $('[data-vc=pcm]').getAttribute('aria-pressed')==='false');
      check(await page.evaluate(()=>!testVoice.plays && testVoice.urls.size===2),'Stale output or monitor reached playback');
    } finally {await page.unroute('**/api/state',changed);}
  }
  await page.click('[data-vc=pcm]');await page.waitForFunction(()=>testVoice.plays===1);
  await page.click('[data-vc=opus]');await page.waitForFunction(()=>testVoice.plays===2);
  await page.waitForTimeout(200);
  check(await page.getAttribute('[data-vc=opus]','aria-pressed')==='true','Opus playback failed');
  check(await page.evaluate(()=>{
    Object.defineProperty(document,'hidden',{configurable:true,get:()=>true});
    document.dispatchEvent(new Event('visibilitychange'));
    delete document.hidden; document.dispatchEvent(new Event('visibilitychange'));
    return testVoice.urls.size===2 && !document.querySelector('[data-vc=opus][aria-pressed=true]');
  }),'Hiding the window lost a take or kept playing audio');
  await page.evaluate(()=>state.monitor.output='stale');
  await page.click('[data-vc=pcm]');await page.waitForTimeout(100);
  check(await page.evaluate(()=>testVoice.plays===2),'Fell back to speakers');
  await close();check(await clean(),'Leaked URLs or stream after close');
  check(await page.evaluate(()=>!temporaryAudio.size),'Closing Voice check left the take guard on');
  await open();await record();await page.waitForSelector('[data-vc=record].red');await close();
  check(await clean(),'Capture stayed active on Escape');
  await page.evaluate(()=>testVoice.delay=true);
  await open();await record();await page.waitForFunction(()=>!!testVoice.pending);await close();
  await page.evaluate(()=>{testVoice.delay=false;testVoice.pending();});
  await page.waitForFunction(()=>testVoice.streams.length===3&&!testVoice.streams[2].active);
  check(await clean(),'Late mic request leaked');
  await page.click('#meterBtn');await page.waitForFunction(()=>meterTap?.latest);
  await open();await record();await page.waitForSelector('[data-vc=record].red');await close();
  check(await page.evaluate(()=>stream?.active),'Closed unrelated meter');
  await page.click('#meterBtn');
  await page.evaluate(()=>testVoice.wrong=true);
  await open();await record();
  await page.waitForFunction(()=>document.querySelector('.check-capture [role=status]')?.textContent.includes('Check microphone access'));
  check(await clean(),'Alternate input remained open');
  check(!await page.locator('.check-results').isVisible(),'Stale recording report');
  await close();
  if (await page.isEnabled('#revertBtn')) await page.click('#revertBtn');
  await page.waitForFunction(()=>!actionBusy && !state.dirty);

  // The mic receives the applied preset during protected edits, even when
  // the draft switches off all processing or suggests a different gate.
  await page.evaluate(async()=>{
    testVoice.wrong=false;
    await api('/api/live',{protected:true});
    takeState(await api('/api/state'));
    state.level={when:'2026-12-15',speech:-46.5,noise:-75.9,gain:24};
    cur.gain=state.applied.gain===19.75?3.25:19.75;
    cur.enabled=!state.applied.enabled;
    changed();await flushPreview();
  });
  await open();
  check(await page.evaluate(()=>{
    const d=$('.check-device').textContent, level=$('.check-level');
    return d.includes('Draft not applied') && (state.applied.enabled ?
      d.includes('Saved sound') && !level.hidden && level.textContent.includes('Current gain '+fmtDb(state.applied.gain)) :
      d.includes('Processing off') && level.hidden);
  }),'Protected draft appeared to change the active input');
  await record();await page.waitForSelector('[data-vc=record].red');await close();
  check(await clean(),'Protected comparison leaked a stream');
  await page.evaluate(async()=>{
    await api('/api/revert',{});await api('/api/live',{protected:false});takeState(await api('/api/state'));
    testVoice.pending=null;testVoice.delay=true;
  });
  await open();await record();await page.waitForFunction(()=>!!testVoice.pending);
  await page.evaluate(async()=>{
    await api('/api/preview',{settings:{...cur,gain:cur.gain===14?15:14}});
    testVoice.delay=false;testVoice.pending();
  });
  await changedInput();
  check(await clean() && await page.evaluate(()=>!temporaryAudio.size),'Stale permission result leaked audio');
  await close();
  // Opening immediately after a dial edit must flush that edit. Changing a
  // different EQ setting during the take must invalidate both encoders.
  await page.evaluate(async()=>{
    takeState(await api('/api/revert',{}));
    cur.gain=cur.gain===7.25?8.25:7.25;changed();
    $('#voiceCheckBtn').click();$('[data-vc=record]').click();
  });
  await page.waitForSelector('[data-vc=record].red');
  await page.evaluate(()=>api('/api/preview',{settings:{...cur,bass:{...cur.bass,gain:cur.bass.gain===2?3:2}}}));
  await page.waitForFunction(()=>parseFloat($('.check-progress i').style.width)>=10);
  await record();await changedInput();
  check(await clean() && await page.evaluate(()=>!temporaryAudio.size && $('[data-vc=opus]').disabled &&
    $('[data-vc=pcm]').disabled && $('.check-results').hidden),'Mixed settings leaked an invalid comparison');
  await close();
  await page.evaluate(async()=>takeState(await api('/api/revert',{})));
}
