async page => {
  if(new URL(page.url()).port!=='47827')throw Error('Use the isolated test server.');
  const errors=[];page.on('pageerror',e=>errors.push(e.message));
  const base=new URL(page.url()).origin;
  const read=async()=> (await page.request.get(base+'/api/soundboard/state')).json();
  for(const c of (await read()).clips)await page.request.post(base+'/api/soundboard/remove',{data:{id:c.id},headers:{'X-Mic-Control':'1'}});
  await page.reload();
  const check=(ok,msg)=>{if(!ok)throw Error(msg);};
  await page.getByRole('button',{name:'Soundboard',exact:true}).click();
  await page.locator('#sbFile').setInputFiles('output/soundboard-tone.wav');
  await page.locator('#sbName').waitFor();
  await page.locator('#sbName').fill('Loop test');await page.locator('#sbName').press('Tab');
  await page.waitForFunction(()=>document.querySelector('#sbPads').textContent.includes('Loop test'));
  await page.locator('#sbLoop').check();
  await page.locator('#sbStart').fill('0.1');await page.locator('#sbStart').press('Tab');
  await page.locator('#sbEnd').fill('0.7');await page.locator('#sbEnd').press('Tab');
  await page.getByRole('button',{name:'Deep',exact:true}).click();
  await page.waitForFunction(async()=>{const b=await (await fetch('/api/soundboard/state')).json();return b.clips.some(c=>c.name==='Loop test'&&c.loop&&c.fx.pitch===-5&&c.start===.1&&c.end===.7);});
  let b=await read();const clip=b.clips.find(c=>c.name==='Loop test');check(clip,'Imported clip missing');
  await page.locator('#sbSend').click();
  await page.locator('#sbError').filter({hasText:'voice-chat output'}).waitFor();
  await page.reload();await page.getByRole('button',{name:'Soundboard',exact:true}).click();
  await page.locator('#sbName').waitFor();
  check(await page.locator('#sbLoop').isChecked(),'Loop setting not restored');
  check(await page.locator('#sbFx-pitch').inputValue()==='-5','Pitch not restored');
  for(const width of [390,760,1320]){
    await page.setViewportSize({width,height:1000});
    const fits=await page.locator('#scroll').evaluate(el=>el.scrollWidth<=el.clientWidth+1);
    check(fits,'Overflow at '+width);
    await page.screenshot({path:'output/playwright/soundboard-'+width+'.png'});
  }
  check(errors.length===0,'Browser errors: '+errors.join(';'));
  return {passed:true,checks:['upload','rename','loop','trim','live preset persistence','missing-route feedback','reload','390/760/1320 layouts'],clip:clip.id};
}
