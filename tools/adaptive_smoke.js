// Exercise real profile persistence on a disposable server. No capture, routing or playback.
async page => {
  if (new URL(page.url()).port !== '47827') throw Error('Use the isolated server.');
  const check = (ok, msg) => { if (!ok) throw Error(msg); };
  const idle = () => page.waitForFunction(() => state && !actionBusy && !document.querySelector('.app').inert);
  const mix = () => page.evaluate(() => JSON.stringify([cur, state.applied, state.live.smartGate, state.live.active, state.apo.detached]));
  const original = await mix();
  await page.click('[data-go=settings]');
  await page.click('#cableOptions > summary');
  if (!(await page.evaluate(() => state.live.available))) {
    check(await page.isDisabled('#profileAdaptive'), 'Unavailable profile offered');
    return;
  }
  await page.click('#profileAdaptive');
  await idle();
  await page.waitForSelector('#profileAdaptive[aria-pressed=true]');
  check(await page.isDisabled('#liveSmartGate') && await page.getAttribute('#liveSmartGate','aria-checked')==='true',
    'Adaptive gate controls disagree');
  check(await mix()===original, 'Profile switch changed the preset, route or gate preference');
  await page.reload();
  await idle();
  await page.click('[data-go=settings]');
  await page.click('#cableOptions > summary');
  await page.waitForSelector('#profileAdaptive[aria-pressed=true]');
  await page.locator('#liveEngine').scrollIntoViewIfNeeded();
  await page.screenshot({path:'output/profile.png'});
  await page.click('#compareProfiles');
  check(await page.isChecked('#vlNative'), 'Comparison opened with Rust turned off');
  await page.keyboard.press('Escape');
  await idle();
  for (const width of [760, 375, 320]) {
    await page.setViewportSize({width, height:820});
    await page.locator('#voiceProfiles').scrollIntoViewIfNeeded();
    check(await page.locator('#voiceProfiles').evaluate(el => el.scrollWidth<=el.clientWidth+1), 'Profile overflow at '+width);
    if (width===375) await page.screenshot({path:'output/profile-small.png'});
  }
  await page.click('#profileStandard');
  await idle();
  await page.waitForSelector('#profileStandard[aria-pressed=true]');
  check(await page.isEnabled('#liveSmartGate'), 'Gate option did not return');
  check(await mix()===original, 'Comparison did not leave the mix intact');
}
