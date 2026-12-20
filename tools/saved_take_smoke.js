// Synthetic input and saved render only. Run on the disposable UI server.
async page=>{
  if(new URL(page.url()).port!=='47827')throw Error('Use the isolated server.');
  const check=(v,msg)=>{if(!v)throw Error(msg);};
  let reads=0, leases=0;
  page.on('request',r=>{
    if(r.url().endsWith('/api/voice/reference'))reads++;
    if(r.url().endsWith('/api/voice/begin'))leases++;
  });
  await page.click('[data-go=mic]');
  const initial=await page.evaluate(()=>{
    Object.defineProperty(navigator.mediaDevices,'getUserMedia',{value:()=>{throw Error('Unexpected input');}});
    Object.assign(state.apo,{installed:true,onDevice:true,detached:true,hooked:false,micConnected:false});
    state.monitor.output='default';
    const start=AudioBufferSourceNode.prototype.start;
    window.played=[];
    AudioBufferSourceNode.prototype.start=function(...args){
      const pcm=this.buffer.getChannelData(0);
      played.push({length:pcm.length,first:pcm[0],last:pcm.at(-1),loop:this.loop,offset:args[1]});
      return start.apply(this,args);
    };
    state.live={...state.live,smartGate:true,adaptive:false,active:false,error:null};
    renderStatus();
    return JSON.stringify([cur,state.applied,bypass]);
  });
  check((await page.innerText('#banners')).includes('Connect mic'),'Disconnected route hint');
  await page.click('#voiceLabBtn');
  check(await page.isChecked('#vlNative'),'Smart gate preview did not use Rust Live');
  check(!reads && await page.isVisible('#vlReference'),'Unexpected auto load or missing control');
  await page.click('#vlReference');
  await page.waitForSelector('[data-track=reference][aria-pressed=true]');
  check(reads===1 && !leases,'Saved take started a measurement');
  await page.waitForSelector('[data-track=current]:enabled',{timeout:25000});
  check(await page.isChecked('#vlMatch'),'Expected level matching');
  await page.waitForSelector('#vlSection:enabled');
  check((await page.innerText('#vlOther'))==='Standard','Missing comparison partner');
  await page.selectOption('#vlSection','quiet');
  const cue=async()=>Number(await page.inputValue('#vlSeek'));
  const quiet=await cue();
  check(quiet>4 && quiet<6,'No quiet cue');
  await page.locator('.vl').screenshot({path:'output/saved-take.png'});
  const download=async()=>{
    const d=page.waitForEvent('download');
    await page.click('#vlMixExport');
    const file=await d;
    const data=[];
    for await(const chunk of await file.createReadStream())data.push(chunk);
    return Buffer.concat(data);
  };
  const a=await download();
  check(a.length===44+7*48000*3 && a.toString('ascii',0,4)==='RIFF','Incomplete export');
  check(a.readUInt16LE(20)===1 && a.readUInt16LE(22)===1 && a.readUInt32LE(24)===48000 &&
        a.readUInt16LE(34)===24,'Expected PCM24 48 kHz mono');
  check(a.readIntLE(44,3)===0 && a.readIntLE(44+3*48000*3,3)===1048576 &&
        a.readIntLE(47+3*48000*3,3)===-1048576,'Wrong track, gain or missing room tone');
  await page.check('#vlLoop');
  await page.click('#vlPlay');
  await page.waitForFunction(t=>Number(document.querySelector('#vlSeek').value)>t+.15,quiet);
  const pos=await cue();
  await page.click('#vlOther');
  check(await cue()>=pos && await page.inputValue('#vlSection')==='quiet','Switch restarted the section');
  check(await page.evaluate(()=>played.length===2 && played.every(p=>p.loop && p.first===0 && !p.last &&
    p.length<3*48000) && played[1].offset>0),'Playback did not use bounded, faded excerpts');
  await page.click('#vlPlay');
  await page.click('#vlHome');
  check(await cue()===quiet,'Wrong restart point');
  await page.uncheck('#vlMatch');
  check(!a.equals(await download()),'Exported saved instead of current');
  await page.click('#vlSaved');
  check(await page.getAttribute('[data-track=reference]','aria-pressed')==='true','Saved shortcut lost selection');
  check(a.equals(await download()),'Listening gain changed export');
  await page.click('[data-track=original]');
  check(!await page.isVisible('#vlMixExport'),'Processed export on raw take');
  await page.click('#vlBlind',{timeout:25000});
  check(await page.inputValue('#vlA')==='reference' && await page.inputValue('#vlB')==='current','Incorrect reference pair');
  await page.click('#vlShuffle');
  check(!await page.isVisible('#vlReview'),'Section analysis leaked blind comparison');
  check(!await page.isVisible('#vlMixExport'),'Export revealed blind names');
  await page.click('#vlReveal');
  await page.waitForSelector('#vlSection:enabled');
  check(await page.inputValue('#vlSection')==='all','Blind test left a hidden loop');
  for(const width of [320,390,780,980,1320]){
    await page.setViewportSize({width,height:840});
    check(await page.locator('.vl').evaluate(el=>el.scrollWidth<=el.clientWidth+1),'Overflow '+width);
  }
  await page.click('#vlReset');
  check(!await page.isVisible('#vlMixExport') && !await page.isVisible('#vlReview'),'Stale saved controls');
  // Simulate a gate closing for 300 ms. Adaptive is identical to the stored take.
  await page.route('**/api/voice/render',async r=>{
    const req=r.request(), data=req.postDataBuffer(), speech=new Float32Array(7*48000);
    for(let i=0;i<speech.length;i++)speech[i]=data.readFloatLE(i*4)*2;
    if(req.headers()['x-mic-profile']==='standard')speech.fill(0,5.5*48000,5.8*48000);
    await r.fulfill({status:200,body:Buffer.from(speech.buffer)});
  });
  await page.click('#vlReference');
  await page.waitForSelector('#vlSection:enabled');
  check((await page.innerText('#vlDifference')).includes('1 possible dip'),'Missing review marker');
  await page.selectOption('#vlSection','dip0');
  check(await cue()===4.7,'Dip needs lead-in');
  await page.click('#vlOther');
  check(await page.inputValue('#vlSection')==='dip0','Lost dip while comparing');
  const scrub=async t=>page.locator('#vlSeek').evaluate((s,t)=>{
    s.value=t;s.dispatchEvent(new Event('input'));
  },t);
  await scrub(6.5);await page.click('#vlPlay');
  await page.waitForFunction(()=>+document.querySelector('#vlSeek').value<5.2);
  check(await page.innerText('#vlPlay')==='Pause' && await cue()>=4.7,'Loop left the selected dip');
  await page.uncheck('#vlLoop');await scrub(6.5);
  await page.waitForFunction(()=>document.querySelector('#vlPlay').textContent==='Play');
  check(await cue()===4.7,'Playback did not stop at the section boundary');
  await page.click('[data-track=variant]');
  await page.waitForFunction(()=>document.querySelector('#vlDifference').textContent.includes('sample for sample'));
  check(await page.inputValue('#vlSection')==='all' && !await page.locator('#vlSection option[value=dip0]').count(),
    'Stale dip markers after switching versions');
  await page.selectOption('#vlSection','quiet');await scrub(1);
  check(await page.inputValue('#vlSection')==='all' && await cue()===1,'Seek did not leave excerpt');
  await page.click('#vlReset');
  await page.unroute('**/api/voice/render');
  await page.route('**/api/voice/reference',r=>r.fulfill({status:200,body:Buffer.alloc(7)}));
  await page.click('#vlReference');await page.waitForSelector('#vlAlert');
  check(await page.isEnabled('#vlImport') && !await page.isVisible('#vlTransport'),'Corrupt pair was usable');
  await page.unroute('**/api/voice/reference');
  await page.evaluate(()=>{
    const prior=window.fetch;
    window.fetch=(url,args)=>{
      if(url!=='/api/voice/reference')return prior(url,args);
      window.savedPending=true;
      return new Promise((resolve,reject)=>args.signal.addEventListener('abort',()=>{
        window.savedCancelled=true;reject(args.signal.reason);
      },{once:true}));
    };
  });
  await page.click('#vlReference');
  await page.waitForFunction(()=>window.savedPending);
  await page.click('#vlClose');
  await page.waitForFunction(()=>window.savedCancelled && !document.querySelector('.voice-lab'));
  check(!leases && await page.evaluate(()=>JSON.stringify([cur,state.applied,bypass]))===initial,'Comparison edited the active sound');
}
