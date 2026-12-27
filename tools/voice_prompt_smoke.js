// Disposable controller only. A silent media stream and injected worklet ticks
// test the screen's instructional timing independently of device timing.
async page=>{
  if(new URL(page.url()).origin!=='http://127.0.0.1:47827')throw Error('Use the isolated server.');
  const check=(ok,why)=>{if(!ok)throw Error(why);};
  const idle=()=>page.waitForFunction(()=>!!state && !actionBusy && !pingPending && !$('.app').inert);
  const frame=()=>page.evaluate(()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r))));
  const checkView=async(width,height,selector)=>{
    await page.setViewportSize({width,height});await frame();
    const visible=await page.evaluate(selector=>{
      const panel=$('.vl'),top=$('.vl header').getBoundingClientRect().bottom;
      const bottom=Math.min(panel.getBoundingClientRect().bottom,$('.vl footer').getBoundingClientRect().top);
      return panel.scrollWidth<=panel.clientWidth+1 && $$(selector).every(el=>{
        const rect=el.getBoundingClientRect();
        return rect.width>0 && rect.top>=top-1 && rect.bottom<=bottom+1;
      });
    },selector);
    check(visible,'Reading controls clipped at '+width+'×'+height);
  };
  const tick=time=>page.evaluate(t=>readProbe.tick(t),time);
  await page.addInitScript(()=>{
    const probe=window.readProbe={opened:0};
    const media=new EventTarget();
    media.enumerateDevices=async()=>[{kind:'audioinput',deviceId:'mock',label:'Analogue 1 + 2 (Focusrite USB Audio)'}];
    media.getUserMedia=async()=>{
      probe.opened++;
      const ac=probe.context=new AudioContext({sampleRate:48000});
      const stream=probe.stream=ac.createMediaStreamDestination().stream;
      const track=stream.getAudioTracks()[0], info=track.getSettings();
      track.getSettings=()=>({...info,deviceId:'mock'});
      return stream;
    };
    Object.defineProperty(navigator,'mediaDevices',{value:media});
    const Worklet=window.AudioWorkletNode;
    window.AudioWorkletNode=function(ac,name,options){
      if(name!=='voice-capture')return new Worklet(ac,name,options);
      const node=ac.createGain();
      node.port={
        postMessage(request){
          if(request.arm)probe.tick=time=>this.onmessage({data:{time,peak:.05}});
        },
        close(){probe.tick=null;}
      };
      return node;
    };
    window.addEventListener('pagehide',()=>probe.context?.close());
  });
  await page.reload();await idle();
  const initial=await page.evaluate(()=>{
    go('mic');
    return JSON.stringify([cur,state.applied,bypass]);
  });
  await page.click('#voiceLabBtn');
  check(await page.inputValue('#vlLanguage')==='original' && (await page.textContent('#vlScript')).includes('Brate'),
    'Original reading was lost');
  await page.selectOption('#vlLanguage','en');
  check(await page.evaluate(()=>!readProbe.opened && $('#vlScript span').lang==='en' &&
    $('#vlScript').textContent.includes('clearly')),'Selecting English opened the input or failed');
  await page.keyboard.press('Escape');await idle();
  await page.click('#voiceLabBtn');await frame();
  check(await page.inputValue('#vlLanguage')==='en','Reading choice was lost');
  const changes=await page.evaluate(()=>{
    const watch=new MutationObserver(()=>{});
    watch.observe($('.voice-lab'),{subtree:true,attributes:true,childList:true});
    for(let i=0;i<30;i++)VoiceLab.onPing({});
    const count=watch.takeRecords().length;watch.disconnect();return count;
  });
  check(!changes,'Idle readiness messages rewrote the dialog');
  await checkView(925,602,'#vlLanguage,#vlNotice,#vlRecord');
  await checkView(320,475,'#vlLanguage,#vlNotice,#vlRecord');
  await page.click('#vlRecord');
  await page.waitForFunction(()=>!!readProbe.tick);
  await frame();
  const events=await page.evaluate(()=>{
    const watch=new MutationObserver(()=>{});
    watch.observe($('#vlWave'),{attributes:true,attributeFilter:['width','height']});
    watch.observe($('#vlClock'),{childList:true});
    for(let i=1;i<30;i++)readProbe.tick(i/30);
    const count=watch.takeRecords().length;watch.disconnect();return count;
  });
  check(!events,'Sub-second ticks reset the canvas or rewrote the clock');
  const inspect=async(title,label,next,finish)=>{
    const now=await page.evaluate(()=>({
      prompt:$('#vlPrompt').textContent,line:$('#vlScript [aria-current] b')?.textContent||'',
      chapter:$('#vlChapters [aria-current]').textContent,next:$('#vlNext').textContent,finish:!$('#vlFinish').disabled
    }));
    check(now.prompt===title && now.chapter===label && now.line===(label==='Room'?'':label) &&
      now.next===next && now.finish===finish,'Unexpected cue '+JSON.stringify(now));
  };
  await tick(2.99);await inspect('Stay quiet','Room','Next in 1 s',false);
  await tick(3);await inspect('Speak normally','Normal','Next in 7 s',false);
  await checkView(320,375,'#vlPrompt,#vlNext,#vlScript [aria-current],#vlCancel');
  await tick(6);await inspect('Speak normally','Normal','Next in 4 s',true);
  await tick(10);await inspect('Speak softly','Soft','Next in 6 s',true);
  await checkView(390,700,'#vlPrompt,#vlNext,#vlScript [aria-current],#vlFinish,#vlCancel');
  await tick(16);await inspect('A little louder','Louder','Ends in 4 s',true);
  await checkView(1320,900,'#vlPrompt,#vlNext,#vlScript [aria-current],#vlFinish,#vlCancel');
  await page.click('#vlCancel');
  await page.waitForFunction(()=>!VoiceLab.measuring && !$('.vl-reading') && !readProbe.stream.active);
  check(await page.evaluate(()=>!$('#vlScript [aria-current]') && document.activeElement===$('#vlRecord') &&
    !$('#vlLanguage').disabled && readProbe.opened===1),'Cancel left prompts, input or keyboard focus in the wrong state');
  await page.selectOption('#vlLanguage','original');
  await page.keyboard.press('Escape');await idle();
  check(await page.evaluate(()=>JSON.stringify([cur,state.applied,bypass]))===initial,'Reading cues changed the mix');
}
