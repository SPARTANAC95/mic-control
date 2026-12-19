// Exercise collisions between saved profiles, snapshots, hover and keyboard focus.
async page => {
  if (new URL(page.url()).port !== '47827') throw Error('Use the isolated server.');
  const check=(x,m)=>{if(!x) throw Error(m);};
  const idle=()=>page.waitForFunction(()=>!document.querySelector('.app').inert && !actionBusy);
  const current=async(name,kind='mic')=>{
    const names=await page.locator('#'+kind+'Builtins .pitem[aria-pressed=true], #'+kind+'Custom .pitem[aria-pressed=true]').allTextContents();
    check(JSON.stringify(names)===JSON.stringify(name?[name]:[]),'Expected '+name+' selected in '+kind+', saw '+JSON.stringify(names));
  };
  const save=async(name,kind='mic')=>{
    await page.fill('#'+kind+'PresetName',name);
    await page.click('#'+kind+'Save');
    await page.locator('#'+kind+'Custom .pitem').filter({hasText:name}).waitFor();
    await current(name,kind);
  };
  const erase=async(kind='mic')=>{
    while(await page.locator('#'+kind+'Custom .del').count()){
      const old=await page.locator('#'+kind+'Custom .del').count();
      await page.locator('#'+kind+'Custom .del').last().click();
      await page.waitForFunction(([prefix,count])=>document.querySelectorAll('#'+prefix+'Custom .del').length<count,[kind,old]);
    }
  };
  await page.click('[data-go=mic]');
  await page.click('#micBuiltins button:first-child');
  await current('Podcast Deep');
  const model=page.locator('#noiseModel [aria-pressed=true]');
  check(await model.getAttribute('data-v')==='df3','Wrong Podcast Deep suppressor');
  check(!await page.isVisible('#denoiseSeg'),'RNNoise controls shown with DeepFilterNet3');
  await page.locator('#cleanupPanel').screenshot({path:'output/df3.png'});
  for(const width of [320,720,1320]){
    await page.setViewportSize({width,height:900});
    check(await page.locator('#noiseModel button').evaluateAll(btns=>btns.every(el=>el.scrollWidth<=el.clientWidth+1)),'Noise model text clipped at '+width);
  }
  await page.click('#noiseModel [data-v=rnnoise]');
  check(await page.isVisible('#denoiseSeg'),'Missing RNNoise controls');
  await page.click('#noiseModel [data-v=off]');
  check(!await page.isVisible('#denoiseSeg'),'Options visible with suppression off');
  await page.click('#micBuiltins button:first-child');
  await current('Podcast Deep');
  check(await model.getAttribute('data-v')==='df3','Podcast Deep recall did not restore DeepFilterNet3');
  const first='Podcast & gaming (30 cm)', second='Secondary "voice"';
  await save(first); await save(second);
  const a=page.locator('#micCustom .pitem').filter({hasText:first});
  const b=page.locator('#micCustom .pitem').filter({hasText:second});
  await a.click(); await current(first);
  await b.click(); await current(second);
  await page.click('#micBuiltins button:first-child'); await current('Podcast Deep');
  await b.click(); await current(second);
  await page.waitForFunction(()=>!previewTimer && !previewPending);
  await page.screenshot({path:'output/preset-identity.png'});
  await page.reload(); await idle(); await current(second);
  check(await model.getAttribute('data-v')==='df3','Filter lost on reload');
  const rename=page.getByRole('button',{name:'Rename preset '+second,exact:true});
  await rename.click(); await page.fill('#micCustom .rename','Discard me');
  await page.keyboard.press('Escape'); await current(second);
  await rename.click(); await page.fill('#micCustom .rename','Voice 2');
  await page.keyboard.press('Enter');
  await page.locator('#micCustom .pitem').filter({hasText:'Voice 2'}).waitFor();
  await current('Voice 2');
  await page.click('#voiceCheckBtn');
  check((await page.textContent('.check-device')).includes('Voice 2'),'Voice check named a different preset');
  await page.keyboard.press('Escape'); await idle();
  await page.click('#snapA .recall'); await page.click('#snapB .recall');
  check((await page.locator('.snapshots [aria-pressed=true]').allTextContents()).join('')==='B','Two snapshots lit up at once');
  await page.click('#snapA .recall');
  check((await page.locator('.snapshots [aria-pressed=true]').allTextContents()).join('')==='A','Snapshot highlight did not move');
  await page.evaluate(()=>{cur.air.gain=cur.air.gain===1 ? 2 : 1;changed();});
  await current(null);
  check(await page.locator('.snapshots [aria-pressed=true]').count()===0,'Snapshot highlight stuck on edit');
  await page.click('#undoBtn'); await current('Voice 2');
  await page.click('#findAction');
  await page.fill('.search-row input','mic preset');
  await page.locator('.command').nth(2).hover();
  await page.keyboard.press('ArrowDown');
  check(await page.locator('.command[aria-selected=true]').count()===1,'Multiple search results active');
  check(await page.getAttribute('.search-row input','aria-activedescendant')==='cmd3','Keyboard and pointer selections disagreed');
  await page.keyboard.press('Escape');
  await page.click('#micCustom [aria-label="Delete preset Voice 2"]');
  await page.waitForFunction(()=>document.querySelectorAll('#micCustom .pitem').length===1);
  await current(first);
  await page.click('#toast button');
  await page.waitForFunction(()=>document.querySelectorAll('#micCustom .pitem').length===2);
  await current('Voice 2');
  await erase();
  await page.click('[data-go=guitar]');
  const factory=page.locator('#gBuiltins .pitem').first();
  await factory.click(); await save('Clean 1','g'); await save('Clean 2','g');
  await page.locator('#gCustom .pitem').filter({hasText:'Clean 1'}).click();
  await current('Clean 1','g'); await erase('g');
  await page.click('[data-go=mic]');
  await page.click('#noiseModel [data-v=rnnoise]');
  await page.click('#denoiseSeg [data-v=strong]');
  for(const width of [320,720,1080,1101,1320]){
    await page.setViewportSize({width,height:840});
    await page.click('[data-go=settings]'); await page.click('[data-go=mic]');
    check(await page.evaluate(()=>{
      const buttons=Array.from(document.querySelectorAll('#denoiseSeg button'));
      const active=buttons.filter(b=>b.getAttribute('aria-pressed')==='true');
      return active.length===1 && active[0].dataset.v==='strong' && getComputedStyle(active[0]).backgroundColor!=='rgba(0, 0, 0, 0)' &&
        buttons.filter(b=>getComputedStyle(b).backgroundColor===getComputedStyle(active[0]).backgroundColor).length===1;
    }),'Segment highlight missing or duplicated at '+width);
  }
  if(await page.isEnabled('#revertBtn')) {await page.click('#revertBtn');await idle();}
}
