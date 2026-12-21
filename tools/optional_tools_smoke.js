async page => {
  if(new URL(page.url()).port!=='47827') throw Error('Use the isolated server.');
  const check=(ok,what)=>{if(!ok) throw Error(what);};
  const idle=()=>page.waitForFunction(()=>!document.querySelector('.app').inert);
  const feature=async id=>{
    await page.click('[data-go=settings]');
    await page.click(`[data-feature=${id}]`);
    await idle();
  };
  const clean=async()=>{
    check(await page.evaluate(()=> !document.querySelector(
      '[data-go=sound]:not([hidden]),[data-go=soundboard]:not([hidden]),[data-tab=sound],[data-tab=soundboard],#stSound:not([hidden]),[data-open=sound]:not([hidden]),[data-open=soundboard]:not([hidden])'
    ) && !state.features.sound && !state.features.soundboard && state.sound.mode==='off'),'Optional tools leaked into workspace');
    await page.keyboard.press('Control+k');
    for(const text of ['Soundboard','Sound mode']){
      await page.fill('.search-row input',text);
      check(!await page.locator('.command').count(),'Unexpected command: '+text);
    }
    await page.keyboard.press('Escape');
  };
  await clean();
  check(await page.evaluate(()=>!state.presets.some(p=>!p.builtin) && !state.guitarPresets.some(p=>!p.builtin)), 'Non-factory presets');
  await page.click('[data-go=settings]');
  await page.evaluate(()=>{
    Object.defineProperty(navigator,'clipboard',{configurable:true,value:{writeText:async v=>window.copied=v}});
    state.live.privateName='do-not-share';
    state.apo.error='do-not-share';
  });
  await page.click('#diagBtn');
  await page.waitForFunction(()=>!!window.copied);
  check(await page.evaluate(()=>!/do-not-share|Focusrite|Analogue|Users|Recent log/i.test(window.copied)), 'Private details in support summary');
  await feature('sound');
  await page.click('[data-go=sound]');
  await page.click('#modeGrid [data-mode=night]'); await idle();
  check(await page.evaluate(()=>state.sound.mode==='night'), 'Mode did not activate');
  await feature('soundboard');
  await page.click('[data-go=soundboard]');
  await page.waitForSelector('#sbImport');
  await page.reload(); await idle();
  check(await page.isVisible('#sbImport') && await page.isVisible('#stSound'), 'Opt-ins lost after restart');
  await feature('soundboard'); await feature('sound');
  await clean();
  await page.evaluate(()=>{store.set('page','soundboard');store.set('deskTabs',['soundboard','sound']);});
  await page.reload(); await idle(); await clean();
  check(await page.isVisible('#micGrid'),'Disabled saved tab failed to fall back to Microphone');
}
