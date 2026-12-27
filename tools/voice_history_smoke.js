// Voice level history and the simplified Settings page. Run through tools/run_ui_checks.js.
async page => {
  const check = (ok, message) => { if (!ok) throw Error(message); };
  const day = 86400, start = Date.UTC(2026, 10, 10, 13) / 1000;
  const points = [[0,-42.2,-68.9,20,'auto'],[35,-46.5,-75.9,24,'auto'],[43,-48.8,-88,15,'live'],[43.1,-49.2,-88,15,'live'],[45,-52.5,-89,15,'live']]
    .map(([d, speech, room, gain, source]) => ({t: start + d * day, speech, room, gain, source}));
  const summary = {title: 'Your voice is 10 dB quieter than at the start', why: 'Your room changed by about as much as your voice, so the mic signal itself was turned down. The usual reasons are the gain knob or a changed mic format in Windows. Turn up the gain knob on your audio interface or mic, then run Auto level.'};
  let answer = {points, events: [{t: start + 34 * day, text: '2 channels to 1 channel'}], limit: -46, summary};
  await page.route('**/api/voice-history', route => route.fulfill({contentType: 'application/json', body: JSON.stringify(answer)}));
  await page.evaluate(() => go('settings'));
  check(await page.isVisible('#deviceSel') && await page.isVisible('#outSel') && await page.isVisible('#hkBtn'), 'Everyday settings missing');
  for (const hidden of ['#apoInfo', '#plugList', '#liveEngine', '#monModeSeg', '#hookBtn'])
    check(!await page.isVisible(hidden), 'Technical item shown by default: ' + hidden);
  await page.click('#techOptions > summary');
  check(await page.isVisible('#apoInfo') && await page.isVisible('#plugList'), 'Technical details do not open');
  await page.click('#techOptions > summary');
  await page.click('[data-page=settings] [data-voice-history]');
  const box = page.locator('.voice-history');
  await box.locator('svg').waitFor();
  check(await box.locator('.vh-dot:not(.on)').count() === 5, 'Points');
  check((await box.locator('svg').textContent()).includes('Too quiet below −46 dB'), 'Limit is not named');
  const area = await box.locator('svg').boundingBox();
  await page.mouse.move(area.x + area.width - 70, area.y + 100);
  check((await box.locator('.vh-tip').innerText()).includes('−52.5 dB'), 'Tooltip');
  await page.screenshot({path: 'output/voice-history.png'});
  check(await box.locator('tbody tr').count() === 0, 'Hidden voice history table was eagerly built');
  await box.locator('svg').focus();
  await page.keyboard.press('Home');
  check((await box.locator('.vh-tip').innerText()).includes('−42.2 dB'), 'Home skips the first reading');
  await page.keyboard.press('End');
  check((await box.locator('.vh-tip').innerText()).includes('−52.5 dB'), 'End skips the latest reading');
  await box.locator('summary').click();
  check(await box.locator('tbody tr').count() === 5, 'Table');
  await box.locator('summary').click();await box.locator('summary').click();
  check(await box.locator('tbody tr').count() === 5, 'Reopening duplicated readings');
  for (const width of [320, 390, 760]) {
    await page.setViewportSize({width, height: 760});
    await page.waitForTimeout(80);
    check(await page.evaluate(() => { const p = document.querySelector('.voice-history .modal-panel'), s = p.querySelector('svg'); return p.scrollWidth <= p.clientWidth + 1 && s.getBoundingClientRect().right <= p.getBoundingClientRect().right; }), 'Overflow at ' + width);
    if (width === 390) await page.screenshot({path: 'output/voice-history-390.png'});
  }
  await page.setViewportSize({width: 1320, height: 900});
  await page.keyboard.press('Escape');
  check(!await box.count(), 'Escape');
  answer = {points: [], events: [], limit: -46, summary: {title: 'No readings yet', why: 'Talk first.'}};
  await page.evaluate(() => go('mic'));
  await page.click('.voice-line [data-voice-history]');
  await box.waitFor();
  check((await box.innerText()).includes('No readings yet') && !await box.locator('svg').count(), 'Empty state');
  await box.locator('[data-vh=close]').click();
  answer = {points:[{...points[0],speech:-1e30}],events:[],limit:-46,summary};
  await page.evaluate(() => VoiceHistory.open());
  check(!await box.count(), 'Corrupt chart data was rendered');
  await page.unroute('**/api/voice-history');
  const real = await page.evaluate(() => api('/api/voice-history'));
  check(Array.isArray(real.points) && real.summary.title, 'Real endpoint');
}
