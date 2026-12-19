async page => {
  if (new URL(page.url()).port !== '47827') throw Error('Use the isolated server.');
  const here = name => page.waitForSelector('.page.on[data-page='+name+']');
  const go = async name => { await page.click('[data-go='+name+']'); await here(name); };
  await go('home');
  await page.waitForSelector('.deskPreview');
  await page.evaluate(async()=>{
    await document.fonts.ready;
    if (!(await document.fonts.load('500 14px "Inter Local"','Voice čćš')).length) throw Error('Workspace font unavailable');
  });
  for (const [width,height] of [[1320,900],[1920,1080],[1120,720],[780,780],[720,450],[535,800],[390,844],[320,640]]) {
    await page.setViewportSize({width,height});
    const clipped=await page.evaluate(()=>[...document.querySelectorAll('.deskChrome, .deskBar, .deskPath, .deskTop, .homePanels, .homePanel, .deskRow, #scroll, .deskPreview, .rail, .head, .status, .shortcuts button')].filter(e=>e.clientWidth && e.scrollWidth>e.clientWidth+2).map(e=>e.id || e.className));
    if (clipped.length) throw Error('Home clipped at '+width+': '+clipped.join(', '));
    if([1320,390,320].includes(width)) await page.screenshot({path:'output/home'+width+'.png'});
  }
  await page.setViewportSize({width:1320,height:900});
  await page.click('.deskRow:first-child .deskStar');
  await page.click('[data-filter=star]');
  if(await page.locator('.deskRow').count()!==1) throw Error('Favorite not isolated');
  await page.reload();
  await here('home');
  await page.waitForSelector('#railPins [data-fav]');
  if(await page.isEnabled('#deskBack')) throw Error('Unexpected history on reload');
  await go('settings');
  await page.click('#deskBack'); await here('home');
  await page.click('#deskForward'); await here('settings');
  await page.click('[data-tab=settings] .deskClose'); await here('mic');
  await page.click('#openPage');
  await page.click('#pageList [data-open=home]'); await here('home');
  await page.keyboard.press('F9');
  if (await page.isVisible('.rail')) throw Error('Sidebar did not hide');
  await page.keyboard.press('F9');
  await page.click('#findAction');
  await page.waitForSelector('#results .command');
  await page.screenshot({path:'output/search1320.png'});
  await page.keyboard.press('Escape');
  await page.keyboard.press('Control+p');
  await page.fill('.action-finder input','Podcast Deep');
  await page.waitForSelector('#results .command');
  await page.keyboard.press('Escape');
  await page.click('.deskPreview'); await here('mic');
  await page.waitForSelector('.pitem[aria-pressed=true]');
  await page.screenshot({path:'output/editor1320.png'});
  await go('home');
  await page.waitForSelector('#applyBtn:enabled');
  await page.waitForSelector('.deskPreview[aria-pressed=true]');
  await page.screenshot({path:'output/favorites1320.png'});
  await page.keyboard.press('Alt+ArrowLeft'); await here('mic');
  await page.keyboard.press('Alt+ArrowRight'); await here('home');
  await page.click('#homeLinks [data-section=cleanupPanel]'); await here('mic');
  await page.waitForFunction(()=>document.querySelector('#cleanupPanel').getBoundingClientRect().top<innerHeight);
  await page.click('[data-tab=mic] .deskClose');
  await here('home');
  await page.waitForSelector('#applyBtn:enabled');
  await page.click('#revertBtn');
  await page.waitForSelector('#applyBtn',{state:'hidden'});
  await go('mic');
  await page.fill('#micPresetName','Test & save');
  await page.click('#micSave');
  await page.waitForSelector('#micCustom .pitem');
  await go('home');
  await page.click('[data-filter=custom]');
  await page.click('.deskRow .deskStar');
  await page.locator('#railPins button').filter({hasText:'Test & save'}).click();
  await here('mic');
  await page.click('#micCustom [aria-label="Rename preset Test & save"]');
  await page.fill('#micCustom .rename','Renamed');
  await page.press('#micCustom .rename','Enter');
  await page.waitForSelector('#micCustom [aria-label="Delete preset Renamed"]');
  await go('home');
  await page.locator('#railPins button').filter({hasText:'Renamed'}).click();
  await page.click('#micCustom .del');
  await page.waitForSelector('#micCustom .pitem',{state:'detached'});
  await go('home');
  if (await page.locator('#railPins button').count()!==1) throw Error('Stale favorite');
  for (const name of ['mic','guitar','sound','soundboard','settings','help','home']) await go(name);
  for (const width of [780,1024,1320,1920]) {
    await page.setViewportSize({width,height:800});
    if(await page.evaluate(()=>{const e=document.querySelector('#deskTabs');return e.scrollWidth>e.clientWidth+1;}))
      throw Error('Tab strip overflowed at '+width);
  }
}