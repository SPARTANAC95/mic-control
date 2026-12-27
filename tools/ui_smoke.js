// Playwright CLI run-code input. Only run against the isolated test server on 47827.
async page => {
  if (new URL(page.url()).port !== '47827') throw new Error('Use the isolated test server on port 47827.');
  const base = new URL(page.url()).origin;
  const read = async () => (await page.request.get(base + '/api/state')).json();
  const post = async (path, data) => {
    const response = await page.request.post(base + path, { data, headers: { 'X-Mic-Control': '1' } });
    if (!response.ok()) throw new Error(await response.text());
    return response.json();
  };
  const idle = () => page.waitForFunction(() => !document.querySelector('.app').inert);
  const saved = async () => {
    await idle();
    await page.waitForFunction(() => document.querySelector('#saveState').textContent === 'Changes saved');
  };
  const button = name => page.getByRole('button', { name, exact: true });
  const check = (ok, message) => { if (!ok) throw new Error(message); };
  const errors = [];
  page.on('pageerror', error => errors.push(error.message));
  await post('/api/revert', {});
  const initial = await read();
  await post('/api/preview', { settings: initial.presets.find(p => p.name === 'Flat').settings });
  await post('/api/apply', {});
  await page.reload(); await idle();

  // Every page must fit narrow, medium, and desktop windows.
  for (const width of [360, 390, 760, 1024, 1320]) {
    await page.setViewportSize({ width, height: 900 });
    for (const name of ['Mic', 'Guitar', 'Settings', 'Help']) {
      await button(name).click();
      await page.waitForFunction(() => {
        const el = document.querySelector('#scroll');
        return el.scrollWidth <= el.clientWidth + 1;
      }, null, { timeout: 2000 });
    }
  }
  await button('Mic').click();
  await button('Broadcast Clear').click();
  await button('Apply').click(); await saved();
  const applied = (await read()).applied;
  await button('Gaming Chat').click();
  await button('Revert').click(); await saved();
  check(JSON.stringify((await read()).current) === JSON.stringify(applied), 'Revert lost applied sound');
  await button('A/B original').click(); await idle();
  check((await read()).bypass, 'A/B did not bypass');
  await button('Back to processed').click(); await idle();
  check(!(await read()).bypass, 'A/B did not restore processing');

  // Failed preview must never save the previous engine state or discard local edits.
  let applyCount = 0;
  const onRequest = request => { if (request.url().endsWith('/api/apply')) applyCount++; };
  page.on('request', onRequest);
  await page.route('**/api/preview', route => route.fulfill({ status: 503, contentType: 'application/json', body: JSON.stringify({ error: 'Simulated preview failure' }) }));
  await button('Natural').click();
  await button('Apply').click(); await idle();
  check(applyCount === 0, 'Apply ran after failed preview');
  check(await page.locator('#saveState').textContent() === 'Preview · not saved', 'Failed preview lost unsaved status');
  await page.evaluate(() => window.dispatchEvent(new Event('focus')));
  check(await button('Apply').isEnabled(), 'Focus lost local edits');
  check(await page.isVisible('[data-act=retry-preview]'), 'No persistent recovery after failed preview');
  await page.unroute('**/api/preview');
  await page.click('[data-act=retry-preview]'); await idle();
  check(!await page.isVisible('[data-act=retry-preview]'), 'Successful retry left a stale warning');
  page.off('request', onRequest);
  await button('Apply').click(); await saved();

  // Hold a preview response while Revert is clicked: the queue must leave Revert last.
  let releasePreview;
  let announcePreview;
  const started = new Promise(resolve => { announcePreview = resolve; });
  const held = new Promise(resolve => { releasePreview = resolve; });
  await page.route('**/api/preview', async route => { announcePreview(); await held; await route.continue(); });
  await button('Gaming Chat').click();
  await started;
  await button('Revert').click();
  releasePreview();
  await saved(); await page.unroute('**/api/preview');
  check(!(await read()).dirty, 'Late preview undid Revert');

  // Simulate tray mute without touching the real audio endpoint/config.
  await post('/api/mixer', { micMute: true });
  await button('Unmute mic').waitFor({ timeout: 10000 });
  check(await button('Unmute mic').getAttribute('aria-pressed') === 'true', 'Tray mute not reflected');
  await button('Unmute mic').click(); await idle();
  await button('Mute mic').waitFor();
  check(!(await read()).current.mute, 'Mute button failed');

  await button('Add effect').click();
  const dialog = page.getByRole('dialog', { name: 'Add effect' });
  await dialog.waitFor();
  check(await dialog.getAttribute('aria-modal') === 'true', 'Effect picker is not modal');
  await page.keyboard.press('Escape');
  check(await button('Add effect').evaluate(el => el === document.activeElement), 'Modal did not restore focus');

  await page.locator('#micPresetName').fill('UI regression preset');
  await page.locator('#micSave').click();
  await button('Delete preset UI regression preset').waitFor();
  await button('Delete preset UI regression preset').focus();
  await page.keyboard.press('Enter');
  await button('Delete preset UI regression preset').waitFor({ state: 'detached' });
  check(errors.length === 0, errors.join('\n'));
  await button('Mic').click();
  await page.mouse.move(700, 40);
  await page.locator('#toast.show').waitFor({ state: 'hidden', timeout: 6000 });
  await page.screenshot({ path: 'output/playwright/mic-desktop.png', fullPage: true });
  await page.setViewportSize({ width: 390, height: 844 });
  await page.screenshot({ path: 'output/playwright/mic-mobile.png', fullPage: true });
}
