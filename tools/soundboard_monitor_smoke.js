async page => {
  if(new URL(page.url()).port!=='47827')throw Error('Use isolated server 47827');
  const errors=[];page.on('pageerror',e=>errors.push(e.message));
  const check=(value,message)=>{if(!value)throw Error(message);};
  const read=async()=> (await page.request.get(new URL('/api/soundboard/state',page.url()).href)).json();
  await page.getByRole('button',{name:'Soundboard',exact:true}).click();
  await page.waitForFunction(()=>document.querySelector('#sbPreview').options.length>1);
  const options=await page.locator('#sbPreview option').allTextContents();
  check(!options.some(text=>/cable|virtual|voicemeeter/i.test(text)),'Virtual cable offered for headphone monitoring');
  await page.locator('#sbPreview').selectOption({label:'HEADPHONES (Game-Audeze Maxwell)'});
  await page.waitForFunction(()=>!document.querySelector('#sbPreview').disabled);
  await page.locator('#sbHearSent').check();
  await page.waitForFunction(()=>!document.querySelector('#sbHearSent').disabled);
  check((await read()).listen,'Hear sent sounds did not save');
  await page.waitForFunction(()=>document.querySelector('[data-page="soundboard"]').getAttribute('aria-busy')==='false');
  await page.reload();await page.getByRole('button',{name:'Soundboard',exact:true}).click();
  await page.waitForFunction(()=>document.querySelector('#sbHearSent').checked);
  check((await page.locator('#sbPreview option:checked').textContent()).includes('Game-Audeze'),'Headphone choice not restored');
  await page.route('**/api/soundboard/listen',route=>route.fulfill({status:400,json:{error:'Simulated save error'}}));
  await page.locator('#sbHearSent').uncheck();
  await page.locator('#sbError').filter({hasText:'Simulated save error'}).waitFor();
  check(await page.locator('#sbHearSent').isChecked(),'Failed toggle did not restore checkbox');
  await page.unroute('**/api/soundboard/listen');
  await page.locator('#sbHearSent').uncheck();
  await page.waitForFunction(()=>!document.querySelector('#sbHearSent').disabled);
  check(!(await read()).listen,'Cannot turn listening off');
  for(const width of [390,760,1440]){
    await page.setViewportSize({width,height:1000});
    check(await page.locator('#scroll').evaluate(el=>el.scrollWidth<=el.clientWidth+1),'Overflow at '+width);
    await page.locator('#scroll').evaluate(el=>el.scrollTop=0);
    await page.screenshot({path:`output/playwright/hear-sent-${width}.png`});
  }
  check(errors.length===0,errors.join(';'));
  return {passed:true,checks:['physical headphone choices','enable','persist on reload','device restore','failed save recovery','disable','three responsive sizes']};
}
