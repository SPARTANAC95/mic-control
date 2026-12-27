// Saved pair and output devices are synthetic. Never request mic access.
async page=>{
  if(new URL(page.url()).port!=='47827')throw Error('Use the isolated server.');
  const check=(ok,why)=>{if(!ok)throw Error(why);};
  const close=async()=>{
    await page.click('#vlClose');
    await page.waitForFunction(()=>!document.querySelector('.voice-lab') && !document.querySelector('.app').inert);
  };
  const post=[];
  page.on('request',r=>{if(r.method()==='POST')post.push(new URL(r.url()).pathname);});
  await page.click('[data-go=home]');
  const before=await page.evaluate(()=>{
    const mock=window.pairTest={media:new EventTarget(),nodes:[],sinks:[],opened:0};
    const media=mock.media;
    mock.outputs=[
      {kind:'audiooutput',deviceId:'default',label:'Default'},
      {kind:'audiooutput',deviceId:'vb',label:'CABLE Input (VB-Audio Virtual Cable)'},
      {kind:'audiooutput',deviceId:'desk',label:'Speakers (Realtek)'},
      {kind:'audiooutput',deviceId:'hp',label:'Headphones (Game-Audeze Maxwell)'}
    ];
    media.getUserMedia=()=>{mock.opened++;throw Error('No capture allowed');};
    media.enumerateDevices=async()=>mock.outputs;
    Object.defineProperty(navigator,'mediaDevices',{value:media});
    Object.defineProperty(AudioContext.prototype,'setSinkId',{value:async function(id){
      mock.sinks.push(id);Object.defineProperty(this,'sinkId',{value:mock.rejectSink?'':id,configurable:true});
    }});
    const start=AudioBufferSourceNode.prototype.start;
    const connect=AudioBufferSourceNode.prototype.connect;
    AudioBufferSourceNode.prototype.connect=function(dest){this.dest=dest;return connect.call(this,dest);};
    AudioBufferSourceNode.prototype.start=function(when,offset,...args){
      mock.nodes.push({node:this,when,offset});return start.call(this,when,offset,...args);
    };
    state.monitor.output='test-output';
    state.monitor.outputs=[{id:'test-output',name:'Headphones (Game-Audeze Maxwell)'}];
    Object.assign(state.live,{active:false,available:true,adaptive:true,smartGate:true});
    Object.assign(state.apo,{smartAvailable:true,smartGate:true,smartActive:true});
    cur.denoise={on:true,model:'df3',strength:'light'};cur.gate.on=true;
    return JSON.stringify([cur,state.applied,state.monitor.output,bypass]);
  });
  const rendered=[];
  await page.route('**/api/voice/render',async route=>{
    const req=route.request();
    rendered.push(req.headers());
    // The approved fixture is twice as loud as the dry take. Echo the dry
    // samples to check that the playback trims remove this exact difference.
    await route.fulfill({status:200,body:req.postDataBuffer()});
  });
  const open=async()=>page.evaluate(()=>VoiceLab.openSavedAB());
  await page.evaluate(()=>{cur.mute=true;VoiceLab.openSavedAB();cur.mute=false;});
  check(await page.locator('.vl-quick').count()===0 && !post.length,'Muted mix started a comparison');
  await page.click('#directCompare');
  await page.waitForSelector('.vl-quick #vlSection:enabled');
  check(await page.isChecked('#vlMatch') && !await page.isChecked('#vlNative'),'Wrong comparison renderer');
  check(await page.inputValue('#vlOutput')==='hp' && await page.locator('#vlOutput option').count()===2,'Invalid output list');
  check(await page.evaluate(()=>pairTest.nodes.length===0 && !pairTest.opened),'Playback or capture started automatically');
  check(rendered.length===1 && rendered[0]['x-mic-engine']==='standard' && rendered[0]['x-mic-profile']==='current','Extra renderer or cable profile');
  const settings=JSON.parse(Buffer.from(rendered[0]['x-voice-settings'],'base64').toString());
  check(settings.denoise.model==='df3' && settings.gate.on && (await page.innerText('#vlDevice')).includes('Smart Gate'),'Missing direct effects');
  check(!await page.isVisible('#vlRecord') && !await page.isVisible('#vlPreview'),'Live controls offered in quick mode');
  await page.locator('.vl').screenshot({path:'output/direct-compare.png'});
  await page.selectOption('#vlSection','quiet');
  await page.check('#vlLoop');
  await page.click('#vlPlay');
  await page.waitForFunction(()=>document.querySelector('#vlPlay').textContent==='Pause');
  await page.waitForFunction(()=>pairTest.nodes[0].node.context.currentTime > pairTest.nodes[0].when+.05 && pairTest.nodes[0].node.dest.gain.value>0.1);
  const gain=async()=>page.evaluate(()=>pairTest.nodes.map(i=>i.node.dest.gain.value));
  const first=await gain();
  const cue=Number(await page.inputValue('#vlSeek'));
  await page.keyboard.press('b');
  await page.waitForFunction(()=>pairTest.nodes[0].node.dest.gain.value<.000001 && pairTest.nodes[1].node.dest.gain.value>.1);
  const second=await gain();
  check(Math.abs(first[0]*2-second[1])<.001,'The same speech was not level matched '+JSON.stringify([first,second]));
  check(await page.getAttribute('#vlOther','aria-pressed')==='true' && Number(await page.inputValue('#vlSeek'))>=cue,'Switch lost position');
  await page.keyboard.press('a');
  await page.click('#vlOther');
  await page.click('#vlSaved');
  check(await page.evaluate(()=>pairTest.nodes.length===2 &&
        pairTest.nodes[0].when===pairTest.nodes[1].when && pairTest.sinks.join()==='hp' &&
        pairTest.nodes.every(i=>i.node.loop && i.node.buffer.length<3*48000)),'A/B reopened or restarted a track');
  await page.click('#vlPlay');
  await page.evaluate(()=>{pairTest.rejectSink=true;});
  await page.click('#vlPlay');
  await page.waitForSelector('#vlAlert');
  check(await page.evaluate(()=>pairTest.nodes.length===2 && pairTest.sinks.length===2),'Playback started on the wrong output');
  await page.evaluate(()=>{pairTest.rejectSink=false;});
  await page.click('#vlPlay');
  await page.waitForFunction(()=>pairTest.nodes.length===4);
  await page.evaluate(()=>{pairTest.outputs=[];pairTest.media.dispatchEvent(new Event('devicechange'));});
  await page.waitForFunction(()=>document.querySelector('#vlPlay').textContent==='Play' && !document.querySelector('#vlOutput').value);
  await page.click('#vlPlay');
  await page.waitForSelector('#vlAlert');
  check(await page.evaluate(()=>pairTest.nodes.length===4),'Playback fell back to an unselected output');
  for(const width of [320,375,760,1320]){
    await page.setViewportSize({width,height:710});
    check(await page.locator('.vl').evaluate(e=>e.scrollWidth<=e.clientWidth+1),'Overflow at '+width);
  }
  await close();
  check(before===await page.evaluate(()=>JSON.stringify([cur,state.applied,state.monitor.output,bypass])),'Changed direct settings');
  check(post.every(p=>['/api/voice/reference','/api/voice/render'].includes(p)) && post.filter(p=>p==='/api/voice/reference').length===1,'Unexpected write or recording');
  await page.click('#voiceLabBtn');
  check(!await page.isChecked('#vlNative'),'Stale Adaptive preference affected direct mode');
  await close();
  await page.evaluate(()=>{
    // Install the synthetic protected state and open in one event turn.
    // A real heartbeat between two evaluate calls can clear this mock.
    state.live.protected=true;state.dirty=true;
    state.applied={...cur,gain:-3.5};cur.gain=3.5;
    VoiceLab.openSavedAB();
  });
  await page.waitForSelector('.vl-quick #vlSection:enabled');
  check(rendered.length===2 && JSON.parse(Buffer.from(rendered[1]['x-voice-settings'],'base64').toString()).gain===-3.5,
    'Protected mix compared an unapplied edit');
  await close();
  await page.evaluate(()=>{state.live.protected=false;state.dirty=false;});
  await page.unroute('**/api/voice/render');
  await page.route('**/api/voice/reference',r=>r.fulfill({status:200,body:Buffer.alloc(5)}));
  await open();await page.waitForSelector('#vlQuickRetry');
  check(!await page.isVisible('#vlTransport'),'Incomplete reference could play');
  await page.unroute('**/api/voice/reference');
  await page.click('#vlQuickRetry');
  await page.waitForSelector('#vlReview',{timeout:30000});
  await close();
  check(await page.evaluate(()=>!pairTest.opened),'Retry opened a microphone');
  await page.evaluate(()=>{
    const m=pairTest;
    m.outputs=[{kind:'audiooutput',deviceId:'',label:''}];
    m.media.selectAudioOutput=async()=>{
      const hp={kind:'audiooutput',deviceId:'max',label:'Speakers (USB-Audeze Maxwell Game)'};
      m.outputs=[hp];return hp;
    };
    m.media.getUserMedia=async()=>{
      m.opened++;
      m.outputs=[{kind:'audiooutput',deviceId:'hp',label:'Headphones (Game-Audeze Maxwell)'}];
      return {getTracks:()=>[{stop(){m.stopped=true;}}]};
    };
  });
  await open();await page.waitForSelector('#vlRevealOutputs:visible');
  await page.click('#vlRevealOutputs');
  await page.waitForFunction(()=>document.querySelector('#vlOutput').value==='max');
  check(await page.evaluate(()=>!pairTest.opened),'Output picker requested mic access');
  await page.evaluate(()=>{pairTest.outputs=[];delete pairTest.media.selectAudioOutput;});
  await page.click('#vlRefresh');await page.waitForSelector('#vlRevealOutputs:visible');
  check(await page.evaluate(()=>!pairTest.opened),'Refresh opened a microphone');
  const count=await page.evaluate(()=>pairTest.nodes.length);
  await page.click('#vlRevealOutputs');
  await page.waitForFunction(()=>pairTest.stopped && document.querySelector('#vlOutput').value==='hp');
  check(await page.evaluate(()=>pairTest.opened===1 && pairTest.nodes.length)===count,'Unexpected playback or input request');
  await close();
}
