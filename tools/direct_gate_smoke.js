// Exercise the physical input only on the disposable Focusrite fixture.
async page => {
  if (new URL(page.url()).port !== '47827') throw Error('Use the isolated server.');
  const check = (ok,msg) => { if (!ok) throw Error(msg); };
  const idle = () => page.waitForFunction(() => state && !actionBusy && !document.querySelector('.app').inert);
  const apply = async settings => page.evaluate(async settings => {
    await api('/api/preview',{settings});
    takeState(await api('/api/apply',{}));
  }, settings);
  const before = await page.evaluate(() => clone(state.applied));
  const mix = await page.evaluate(() => state.presets.find(p => p.name==='Podcast Deep').settings);
  await apply(mix);
  await page.click('[data-go=mic]');
  const gate=page.locator('#directGate');
  if (!await page.evaluate(() => state.apo.smartAvailable)) {
    check(await gate.isDisabled(), 'Smart Gate offered without the plugin');
    await apply(before);
    return;
  }
  const saved=await page.evaluate(() => JSON.stringify([state.applied,state.live.smartGate,state.live.adaptive,state.deviceId]));
  await gate.click();
  await idle();
  await page.waitForFunction(() => state.apo.smartActive && !state.live.active);
  check(await gate.isChecked() && await page.isVisible('#directGateRow'), 'Direct gate missing');
  await page.locator('#directGateRow').screenshot({path:'output/direct-gate.png'});
  await page.reload();
  await idle();
  await page.click('[data-go=mic]');
  check(await gate.isChecked() && await page.evaluate(()=>state.apo.smartActive), 'Direct preference lost');
  for (const width of [760,375,320]) {
    await page.setViewportSize({width,height:820});
    check(await page.locator('#directGateRow').evaluate(e=>e.scrollWidth<=e.clientWidth+1), 'Gate overflow');
  }
  await gate.click();
  await idle();
  check(!await gate.isChecked() && await page.evaluate(()=> !state.apo.smartActive && !state.live.active &&
    JSON.stringify([state.applied,state.live.smartGate,state.live.adaptive,state.deviceId]))===saved, 'Gate changed preset, input or cable');
  await apply({...mix,denoise:{...mix.denoise,model:'rnnoise'}});
  check(!await page.isVisible('#directGateRow'), 'Offered DF3 gate with RNNoise');
  await apply(before);
}
