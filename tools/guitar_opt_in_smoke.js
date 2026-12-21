async page => {
  if (new URL(page.url()).port !== '47827') throw Error('Use the isolated server.');
  const check = (ok, message) => { if (!ok) throw Error(message); };
  const idle = () => page.waitForFunction(() => !document.querySelector('.app').inert);
  const settings = () => page.click('[data-go=settings]');
  const toggle = async () => { await page.click('#gOnTg'); await idle(); };
  const hidden = async () => {
    check(await page.evaluate(() => cur.route === 'in1' && !cur.guitar.on && page !== 'guitar' &&
      !document.querySelector('[data-tab=guitar], [data-open=guitar]:not([hidden]), [data-go=guitar]:not([hidden]), #stGuitar:not([hidden])')),
      'Disabled input leaked into the workspace');
    await page.keyboard.press('Control+k');
    await page.fill('.search-row input','guitar');
    check(!await page.locator('.command').count(), 'Disabled guitar commands still available');
    await page.keyboard.press('Escape');
  };
  await hidden();
  await settings();
  await page.screenshot({path:'output/guitar-settings.png'});
  await page.evaluate(() => {currentDevice().channels=1; syncAll();});
  check(await page.isDisabled('#gOnTg'), 'Mono input allowed a second channel');
  await page.evaluate(() => {currentDevice().channels=2; syncAll();});
  await toggle();
  await page.click('[data-go=guitar]');
  await page.reload(); await idle();
  check(await page.isVisible('.gt-start') && await page.isVisible('#stGuitar'), 'Opt-in lost after reload');
  await page.click('#stGuitar'); await idle();
  const saved = await page.evaluate(() => JSON.stringify({...cur.guitar,on:false}));
  await settings(); await toggle(); await hidden();
  await page.keyboard.press('Alt+ArrowLeft'); await hidden();
  await page.evaluate(() => {store.set('page','guitar'); store.set('deskTabs',['guitar']);});
  await page.reload(); await idle(); await hidden();
  check(await page.evaluate(() => JSON.stringify(cur.guitar)) === saved, 'Mute or tone lost on disable');
  await page.evaluate(() => mixer({guitarMute:false}));
}
