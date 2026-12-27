// Finder navigation never starts a capture or commits a setting.
async page=>{
  if(new URL(page.url()).origin!=='http://127.0.0.1:47827')throw Error('Use the isolated fixture.');
  const check=(ok,message)=>{if(!ok)throw Error(message);};
  const press=key=>page.keyboard.press(key);
  const input=page.locator('.action-finder [role=combobox]');
  const results=page.locator('#results [role=option]');
  const search=async(text,title)=>{
    await input.fill(text);
    const first=await page.locator('#cmd0>span').textContent();
    check(first===title,'Expected '+title+' for "'+text+'", got '+first);
  };
  const selected=async i=>{
    const active=await input.getAttribute('aria-activedescendant');
    check(active==='cmd'+i,'Expected cmd'+i+', got '+active);
    const marked=page.locator('#results [aria-selected=true]');
    check(await marked.count()===1 && await marked.getAttribute('id')===active,'Visual and spoken selections differ');
    check(await input.evaluate(el=>el===document.activeElement),'Finder lost input focus');
  };
  const snapshot=()=>page.evaluate(()=>JSON.stringify(cur));
  await page.waitForFunction(()=>!actionBusy && !previewPending && !previewTimer && !$('.app').inert);
  await page.evaluate(()=>go('mic'));
  const before=await snapshot();
  await page.click('#findAction');
  await selected(0);
  const changes=await input.evaluate(el=>{
    const observer=new MutationObserver(()=>{});
    observer.observe($('#results'),{subtree:true,childList:true,attributeFilter:['aria-selected']});
    el.dispatchEvent(new KeyboardEvent('keydown',{key:'ArrowDown',bubbles:true,cancelable:true}));
    const records=observer.takeRecords();observer.disconnect();
    return records.length;
  });
  check(changes===2,'Arrow navigation should only update the previous and next option');
  await selected(1);
  await search('boost','Input gain');
  await search('too quiet','Auto level');
  await search('mic cuts out','Noise gate');
  await search('hear myself','Headphones');
  await search('mic not working','Repair and diagnostics');
  await search('too loud','Limiter');
  await search('noice','Noise suppression');
  await search('copressor','Compressor');
  await search('deesser','De-esser');
  await search('pdcst','Podcast Deep');
  await search('dèep podcast','Podcast Deep');
  await search('mic presets','Podcast Deep');
  await press('Control+p');
  check(await page.locator('#cmd0 small').textContent()==='Mic preset','Ctrl+P lost preset priority');
  await press('Tab');await selected(1);
  await press('Shift+Tab');await selected(0);
  await press('ArrowUp');await selected(await results.count()-1);
  await press('ArrowDown');await selected(0);
  await press('PageDown');
  check((await input.getAttribute('aria-activedescendant'))!=='cmd0','Page Down did not move');
  await press('Control+Home');await selected(0);
  await press('Control+End');await selected(await results.count()-1);
  await input.fill('zzzzqqqq');
  check(!await results.count() && !await input.getAttribute('aria-activedescendant'),'Stale active result');
  await press('Enter');
  check(await input.isVisible(),'Empty search dismissed the finder');
  await press('Control+k');
  await search('gain','Input gain');
  await input.dispatchEvent('keydown',{key:'Enter',isComposing:true,bubbles:true});
  await selected(0);
  await press('Escape');
  check(await page.evaluate(()=>document.activeElement===$('#findAction') && !$('.app').inert),'Focus was not restored');

  await press('Control+k');
  await search('ctrl g','Input gain');
  await press('Enter');
  await page.waitForSelector('#exactInput:focus');
  await press('Escape');
  await page.setViewportSize({width:360,height:550});
  for(const [text,target] of [
    ['input device','#deviceSel'],['headphones','#outSel'],['mute','#hkBtn'],['startup','#autoTg'],
    ['backup','#backupBtn'],['diagnostics','#diagBtn'],['optional tools','#gOnTg'],
    ['rust live','#cableOptions summary'],['plugins','#techOptions summary'],['keyboard','#keyMap summary'],
    ['protected mode','#liveProtect'],['input routing','#routeSeg [aria-pressed=true]'],
    ['denoise','#noiseModel button'],['noise gate','[data-switch="gate.on"]'],
    ['low cut','[data-switch="lowcut.on"]'],['hiss cut','[data-switch="hicut.on"]'],
    ['de-esser','[data-switch="deesser.on"]'],['warmth','[data-switch="warmth.on"]'],
    ['compressor','[data-switch="comp.on"]'],['limiter','[data-switch="limiter.on"]'],
    ['air','.band-cell[data-key="air"] input']
  ]){
    await page.evaluate(()=>document.activeElement.blur());
    await press('Control+k');await input.fill(text);await press('Enter');
    await page.waitForSelector(target+':focus');
    check(await page.locator(target+':focus').evaluate(el=>{
      const rect=el.getBoundingClientRect();
      return el.contains(document.elementFromPoint(rect.x+rect.width/2,rect.y+rect.height/2));
    }),text+' landed behind a header or outside the screen');
  }
  await page.setViewportSize({width:320,height:480});
  await page.emulateMedia({forcedColors:'active'});
  await page.evaluate(()=>document.activeElement.blur());
  await press('Control+p');
  await selected(0);
  check(await page.locator('.action-finder .modal-panel').evaluate(el=>
    el.scrollWidth<=el.clientWidth+1 && el.scrollHeight<=el.clientHeight+1 &&
    el.getBoundingClientRect().bottom<=innerHeight && getComputedStyle(el.querySelector('#cmd0')).outlineStyle!=='none'
  ),'Compact or high contrast layout lost the selection or footer');
  await page.click('.action-finder [aria-label="Close finder"]');
  check(await snapshot()===before,'Searching or navigating changed the draft');
}
