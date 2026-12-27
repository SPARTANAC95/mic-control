// Full delay inspection uses the isolated mix and never opens a stream or changes a setting.
async page => {
  if (new URL(page.url()).origin !== 'http://127.0.0.1:47827') throw Error('Use the isolated fixture.');
  const check=(ok,message)=>{if(!ok)throw Error(message);};
  const ready=()=>page.waitForFunction(()=>!actionBusy&&!previewTimer&&!previewPending&&!$('.app').inert);
  await ready();
  await page.evaluate(async()=>{
    takeState(await api('/api/revert',{})); go('mic');
    cur.enabled=cur.comp.on=cur.limiter.on=cur.deesser.on=true;
    cur.denoise.on=true;cur.denoise.model='df3'; changed();
  });
  await ready();
  const before=await page.evaluate(()=>JSON.stringify(cur));
  const report=await page.evaluate(()=>api('/api/processing-delay'));
  check(report.mode==='direct' && report.rate===48000,'No delay report for the fake interface');
  await page.click('#latChip');
  await page.waitForSelector('#delayRows h3');
  const rows=page.locator('.delayRow');
  check(await rows.count()===report.voice.stages.length,'Missing stage in delay breakdown');
  check((await page.innerText('#delayRows')).includes('48 kHz'),'Missing sample rate');
  if (report.voice.stages.some(stage=>stage.control==='deesser')) {
    await page.click('[data-effect=deesser]');
    check(await page.evaluate(()=>document.activeElement.dataset.switch==='deesser.on'),'Wrong section for de-esser');
  } else await page.keyboard.press('Escape');
  check(await page.evaluate(()=>JSON.stringify(cur))===before,'Inspection made a change');
  await page.setViewportSize({width:390,height:640});
  await page.evaluate(()=>document.activeElement.blur());
  await page.keyboard.press('Control+k');
  await page.fill('.search-row input','latency');
  await page.keyboard.press('Enter');
  await page.waitForSelector('#delayRows h3');
  check(await page.evaluate(()=>$('#delayRows').scrollWidth<=$('#delayRows').clientWidth+1 && $('.delaySheet').scrollHeight<=$('.delaySheet').clientHeight+1),'Narrow delay sheet overflow');
  await page.keyboard.press('Escape');
  await page.setViewportSize({width:1320,height:900});
  await ready();
  await page.evaluate(async()=>{takeState(await api('/api/revert',{}));});
  const bypass=await page.evaluate(async()=>{
    takeState(await api('/api/bypass',{on:true}));
    return await api('/api/processing-delay');
  });
  check(bypass.mode==='bypass'&&!bypass.voice,'Bypass showed active plugins');
  await page.click('#latChip');
  await page.waitForFunction(()=>$('#delayRows')?.textContent.includes('bypassed'));
  await page.keyboard.press('Escape');
  await page.evaluate(async()=>{takeState(await api('/api/bypass',{on:false}));});
}
