// Isolated browser regression scenarios. Preview playback is mocked to keep this UI test silent.
async page => {
  if(new URL(page.url()).port!=='47827')throw Error('Use isolated server 47827.');
  const errors=[];page.on('pageerror',e=>errors.push(e.message));
  const check=(ok,msg)=>{if(!ok)throw Error(msg);};
  const read=async()=> (await page.request.get(new URL('/api/soundboard/state',page.url()).href)).json();
  await page.unroute('**/api/soundboard/play');
  await page.waitForFunction(()=>document.querySelector('[data-page="soundboard"]').getAttribute('aria-busy')!=='true');
  for(const c of (await read()).clips)await page.request.post(new URL('/api/soundboard/remove',page.url()).href,{data:{id:c.id},headers:{'X-Mic-Control':'1'}});
  await page.reload();
  await page.getByRole('button',{name:'Soundboard',exact:true}).click();
  await page.locator('#sbStarter').click();
  await page.locator('#sbNotice').filter({hasText:'Reaction pack ready'}).waitFor();
  let b=await read();const total=b.clips.length;
  check(b.clips.filter(c=>c.builtin).length===6,'Missing starter sounds');
  await page.locator('#sbStarter').click();
  await page.waitForFunction(()=>!document.querySelector('#sbStarter').disabled);
  check((await read()).clips.length===total,'Starter pack duplicated');
  await page.locator('#sbSearch').fill('air horn');
  check(await page.locator('.sb-pad').count()===1,'Search failed');
  const star=page.getByRole('button',{name:'Favorite Air horn',exact:true});
  if(await star.getAttribute('aria-pressed')==='true')await star.click();
  await page.waitForFunction(()=>document.querySelector('[data-favorite]')?.getAttribute('aria-pressed')==='false');
  await star.click();
  await page.waitForFunction(()=>document.querySelector('[data-favorite]')?.getAttribute('aria-pressed')==='true');
  await page.locator('#sbSearch').fill('');await page.locator('#sbFavorites').click();
  check(await page.locator('.sb-pad').count()===1,'Favorites filter failed');
  await page.getByRole('button',{name:'Edit Air horn',exact:true}).click();
  await page.waitForFunction(()=>document.querySelector('#sbName')?.value==='Air horn' && !document.querySelector('#sbEditor').inert);
  await page.locator('#sbName').fill('My air horn');await page.locator('#sbName').press('Tab');
  await page.waitForFunction(()=>document.querySelector('.sb-trigger strong')?.textContent==='My air horn');
  // Local keyboard must ignore typing and send the intended preview mode.
  const played=[];
  await page.route('**/api/soundboard/play',async route=>{
    const data=route.request().postDataJSON();played.push(data);
    const state=await read();state.status.playing=[{id:data.id,preview:data.preview}];
    await route.fulfill({json:state});
  });
  await page.locator('#sbSearch').fill('1');
  check(played.length===0,'Typing started audio');
  await page.locator('#sbSearch').fill('');await page.locator('#sbModePreview').click();
  await page.keyboard.press('1');
  await page.waitForFunction(()=>document.querySelector('.sb-pad.playing'));
  check(played.at(-1)?.preview===true,'Local key did not preview');
  await page.keyboard.press('Escape');
  await page.locator('#sbNotice').filter({hasText:'All sounds stopped'}).waitFor();
  check((await read()).status.playing.length===0,'Panic did not stop');
  await page.locator('#sbModeChat').click();
  check(await page.locator('#sbSetup').getAttribute('open')!==null,'Missing route did not open setup');
  check(played.length===1,'Missing-route click played sound');
  // Stop must cancel a preview queued behind an in-flight autosave.
  let releaseUpdate,updateStarted;
  const started=new Promise(resolve=>updateStarted=resolve);
  await page.route('**/api/soundboard/update',async route=>{
    updateStarted();await new Promise(resolve=>releaseUpdate=resolve);await route.continue();
  });
  await page.locator('#sbLoop').check();await started;
  await page.locator('#sbListen').click();await page.locator('#sbStop').click();
  releaseUpdate();
  await page.waitForFunction(()=>document.querySelector('[data-page="soundboard"]').getAttribute('aria-busy')==='false');
  check(played.length===1,'Panic allowed queued editor preview');
  await page.unroute('**/api/soundboard/update');
  // A failed edit must report failure and restore the saved editor value.
  await page.route('**/api/soundboard/update',route=>route.fulfill({status:400,json:{error:'Simulated disk full'}}));
  await page.locator('#sbName').fill('Unsaved name');await page.locator('#sbName').press('Tab');
  await page.locator('#sbError').filter({hasText:'Simulated disk full'}).waitFor();
  check(await page.locator('#sbName').inputValue()==='My air horn','Failed edit was not rolled back');
  check(await page.locator('#sbSaveState').textContent()==='Not saved','Save failure not visible');
  await page.unroute('**/api/soundboard/update');
  // A retry must use the failed patch, even though the controls reflect the
  // confirmed engine values. Reload saved must instead discard that patch.
  check((await read()).clips.some(c=>c.name==='My air horn'),'Failed edit changed the saved clip');
  await page.locator('#sbRetrySave').click();
  await page.waitForFunction(()=>document.querySelector('#sbSaveState').textContent==='Saved');
  check((await read()).clips.some(c=>c.name==='Unsaved name'),'Retry did not recover the failed edit');
  await page.route('**/api/soundboard/update',route=>route.fulfill({status:200,json:{}}));
  await page.locator('#sbName').fill('Discard this');await page.locator('#sbName').press('Tab');
  await page.locator('#sbError').filter({hasText:'did not confirm'}).waitFor();
  await page.unroute('**/api/soundboard/update');
  await page.locator('#sbReloadSaved').click();
  await page.waitForFunction(()=>document.querySelector('#sbSaveState').textContent==='Saved');
  check(await page.locator('#sbName').inputValue()==='Unsaved name','Reload did not restore the last saved clip');
  await page.locator('#sbName').fill('My air horn');await page.locator('#sbName').press('Tab');
  await page.waitForFunction(()=>document.querySelector('#sbSaveState').textContent==='Saved');
  // One failed file must not prevent the next valid file from importing.
  await page.locator('#sbFile').setInputFiles([
    'output/soundboard-broken.wav',
    'output/soundboard-wrong.txt',
    'output/soundboard-tone.wav'
  ]);
  await page.locator('#sbNotice').filter({hasText:'Added 1 sound.'}).waitFor();
  check((await read()).clips.length===total+1,'Valid file after bad files not imported');
  check((await page.locator('#sbError').textContent()).includes('broken.wav'),'Import failure not explained');
  await page.locator('#sbFavorites').click();
  await page.locator('#sbRemove').click();await page.locator('#sbRemoveNo').click();
  check((await read()).clips.length===total+1,'Cancel removal removed clip');
  await page.locator('#sbRemove').click();await page.locator('#sbRemoveYes').click();
  await page.waitForFunction(async n=>(await (await fetch('/api/soundboard/state')).json()).clips.length===n,total);
  await page.unroute('**/api/soundboard/play');
  await page.waitForFunction(()=>document.querySelector('[data-page="soundboard"]').getAttribute('aria-busy')!=='true');
  await page.reload();await page.getByRole('button',{name:'Soundboard',exact:true}).click();
  await page.waitForFunction(()=>document.querySelectorAll('.sb-pad').length>1);
  b=await read();check(b.clips.some(c=>c.name==='My air horn'&&c.favorite),'Favorite/rename persistence failed');
  for(const width of [390,760,1440]){
    await page.setViewportSize({width,height:1000});
    check(await page.locator('#scroll').evaluate(el=>el.scrollWidth<=el.clientWidth+1),'Horizontal overflow at '+width);
    await page.locator('#scroll').evaluate(el=>el.scrollTop=0);
    await page.screenshot({path:`output/playwright/soundboard-easy-${width}.png`});
  }
  check(errors.length===0,'Browser errors: '+errors.join(';'));
  return {passed:true,checks:['starter pack','idempotent pack','search','favorites','rename','keyboard preview','ignore typing','escape stop','cancel queued playback','failed edit recovery','route guidance','mixed import','remove confirmation','persistence','responsive layouts']};
}
