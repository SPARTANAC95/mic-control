// Disposable local server. Only import synthetic audio and exercise the Rust preview.
async page=>{
  if(new URL(page.url()).port!=='47827')throw Error('Use the isolated server.');
  const check=(ok,why)=>{if(!ok)throw Error(why);};
  const idle=()=>page.waitForFunction(()=>!actionBusy && !document.querySelector('.app').inert);
  const before=await page.evaluate(()=>clone(state.applied));
  if(!(await page.evaluate(()=>state.live.available)))return;
  const apply=async voice=>page.evaluate(async settings=>{
    await api('/api/preview',{settings});
    takeState(await api('/api/apply',{}));
  },voice);
  await page.click('[data-go=settings]');
  await page.click('#cableOptions > summary');
  await page.click('#profileAdaptive');await idle();
  if(!before.denoise.on)check(await page.isDisabled('#liveFocus'),'Enabled without noise suppression');
  await apply({...before,enabled:true,denoise:{on:true,model:'rnnoise',strength:'light'}});
  await page.click('#liveFocus');await idle();
  await page.waitForSelector('#liveFocus[aria-checked=true]');
  await page.reload();await idle();
  await page.click('[data-go=settings]');
  await page.click('#cableOptions > summary');
  await page.waitForSelector('#liveFocus[aria-checked=true]');
  await page.locator('#voiceProfiles').screenshot({path:'output/focus-switch.png'});
  const seen=[];
  page.on('request',r=>{if(r.url().endsWith('/api/voice/render'))seen.push(r.headers()['x-mic-profile']);});
  await page.click('#focusCompare');
  check(await page.isChecked('#vlNative'),'Comparison opened without Rust');
  const n=48000*4;
  const b=Buffer.alloc(44+2*n);
  b.write('RIFF');b.writeUInt32LE(b.length-8,4);b.write('WAVEfmt ',8);b.writeUInt32LE(16,16);
  b.writeUInt16LE(1,20);b.writeUInt16LE(1,22);b.writeUInt32LE(48000,24);b.writeUInt32LE(96000,28);
  b.writeUInt16LE(2,32);b.writeUInt16LE(16,34);b.write('data',36);b.writeUInt32LE(2*n,40);
  for(let i=0;i<n;i++)b.writeInt16LE(Math.round(1000*Math.sin(i*.033)),44+i*2);
  await page.uncheck('#vlRoom');
  await page.setInputFiles('#vlFile',{name:'Test.wav',mimeType:'audio/wav',buffer:b});
  for(const [id,name] of [['current','Neural Focus'],['variant','Standard'],['focus','Adaptive']]){
    await page.waitForSelector('[data-track='+id+']:enabled',{timeout:25000});
    check(await page.textContent('[data-track='+id+'] b')===name,'Wrong profile '+name);
  }
  check(['focus','adaptive','standard'].every(v=>seen.includes(v)),'Incomplete profile requests');
  await page.waitForSelector('#vlBlind:enabled',{timeout:24000});
  await page.click('#vlBlind');
  check(await page.inputValue('#vlA')==='focus' && await page.inputValue('#vlB')==='current','Wrong blind comparison');
  await page.screenshot({path:'output/focus-pair.png'});
  await page.keyboard.press('Escape');await idle();
  check(await page.evaluate(()=>state.live.focus && !state.live.active && !state.dirty),'Audition changed live route');
  // Compare while Focus is off, including at a narrow window width.
  await page.click('#liveFocus');await idle();
  await page.setViewportSize({width:320,height:800});
  check(await page.locator('#focusRow').evaluate(e=>e.scrollWidth<=e.clientWidth+1),'Focus controls overflow');
  await page.click('#focusCompare');
  await page.uncheck('#vlRoom');
  await page.setInputFiles('#vlFile',{name:'Test.wav',mimeType:'audio/wav',buffer:b});
  await page.waitForSelector('[data-track=focus]:enabled',{timeout:25000});
  await page.waitForSelector('#vlBlind:enabled',{timeout:24000});
  await page.click('#vlBlind');
  check(await page.inputValue('#vlA')==='current' && await page.inputValue('#vlB')==='focus','Wrong pair with Focus off');
  check(await page.locator('#vlTracks').evaluate(e=>e.scrollWidth<=e.clientWidth+1),'Focus tracks overflow');
  await page.click('#vlShuffle');
  await page.click('#vlReveal');
  const revealed=await page.textContent('#vlRevealText');
  check(revealed.includes('Adaptive') && revealed.includes('Neural Focus'),'Wrong blind reveal');
  await page.keyboard.press('Escape');await idle();
  check(await page.evaluate(()=>!state.live.focus && !state.live.active),'Audition enabled Focus');
  await page.click('#profileStandard');await idle();
  await apply(before);
}
