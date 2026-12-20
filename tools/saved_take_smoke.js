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
    state.apo.detached=true;
    state.live={...state.live,smartGate:true,adaptive:false,active:false,error:null};
    renderStatus();
    return JSON.stringify([cur,state.applied,bypass]);
  });
  check((await page.innerText('#banners')).includes('Rust Live settings'),'Disconnected route hint');
  await page.click('#voiceLabBtn');
  check(await page.isChecked('#vlNative'),'Smart gate preview did not use Rust Live');
  check(!reads && await page.isVisible('#vlReference'),'Unexpected auto load or missing control');
  await page.click('#vlReference');
  await page.waitForSelector('[data-track=reference][aria-pressed=true]');
  check(reads===1 && !leases,'Saved take started a measurement');
  await page.waitForSelector('[data-track=current]:enabled',{timeout:25000});
  check(await page.isChecked('#vlMatch'),'Expected level matching');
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
  await page.uncheck('#vlMatch');await page.click('[data-track=current]');
  check(!a.equals(await download()),'Exported saved instead of current');
  await page.click('[data-track=reference]');
  check(a.equals(await download()),'Listening gain changed export');
  await page.click('[data-track=original]');
  check(!await page.isVisible('#vlMixExport'),'Processed export on raw take');
  await page.click('#vlBlind',{timeout:25000});
  check(await page.inputValue('#vlA')==='reference' && await page.inputValue('#vlB')==='current','Incorrect reference pair');
  await page.click('#vlShuffle');
  check(!await page.isVisible('#vlMixExport'),'Export revealed blind names');
  await page.click('#vlReveal');
  for(const width of [320,390,780,980,1320]){
    await page.setViewportSize({width,height:840});
    check(await page.locator('.vl').evaluate(el=>el.scrollWidth<=el.clientWidth+1),'Overflow '+width);
  }
  await page.click('#vlReset');
  check(!await page.isVisible('#vlMixExport'),'Stale selected export');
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
