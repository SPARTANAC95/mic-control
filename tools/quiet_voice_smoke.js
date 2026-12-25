// Warnings about the mic's level and format. Run through tools/run_ui_checks.js.
async page => {
  const result = await page.evaluate(async () => {
    const out = [], check = (ok, message) => { if (!ok) out.push(message); };
    const saved = {state: clone(state), cur: clone(cur), ping: pingPending};
    pingPending = true;  // no poll may replace the simulated readings
    const has = key => !!document.querySelector(`#banners [data-${key}]`);
    const show = (voice, level, gain, change = null) => { state.voice = voice; state.level = level; state.inputChange = change; cur.gain = gain; renderStatus(); };
    const old = {speech: -46.5, noise: -75.9, peak: -30.2, gain: 24, when: '2026-12-15 01:36'};
    show(null, old, 5); check(has('quiet'), 'Old measurement: no warning at +5');
    show(null, old, 15); check(!has('quiet'), 'Nags about a boost the user chose');
    show({status: 'ok', boost: 10, short: 5, speech: -32, peak: -18}, old, 5); check(!has('quiet'), 'Old measurement beat the live one');
    state.applied.gain = 5;
    show({status: 'quiet', boost: 21, short: 16, knob: true, speech: -43, peak: -28}, null, 5); check(has('quiet'), 'Live reading: no warning');
    check(document.querySelector('#voiceNow').textContent.includes('16 dB too quiet'), 'Reading under the dial');
    show({status: 'quiet', boost: 21, short: 16, knob: true, dismissed: true, speech: -43, peak: -28}, null, 5); check(!has('quiet'), 'Dismissed warning came back');
    show({status: 'quiet', boost: 24, short: 12, knob: true, speech: -62, peak: -45}, null, 24); state.applied.gain = 24; renderStatus(); check(has('quiet') && !document.querySelector('#banners [data-act=boost]'), 'Offered a boost beyond the maximum');
    state.applied.gain = 5; show({status: 'quiet', boost: 21, short: 16, knob: true, speech: -43, peak: -28}, null, 5);
    document.querySelector('#banners [data-act=boost]').click();
    check(cur.gain === 21 && state.dirty && !has('quiet'), 'Boost button');
    show({status: 'clipping', boost: null, short: 0, speech: -12, peak: 0}, old, 5); check(has('clipping') && !has('quiet'), 'Clipping');
    show(null, null, 5, {from: '2 channels, 48 kHz', to: '1 channel, 48 kHz'}); check(has('format'), 'Format change');
    cur.mute = true; show(null, old, 5); check(!has('quiet'), 'Warned while muted'); cur.mute = false;
    cancelPreview();
    state = saved.state; cur = saved.cur; pingPending = saved.ping; syncAll();
    return out;
  });
  if (result.length) throw Error(result.join('; '));
  // A saved preset with a much lower boost asks before it can cut off the voice.
  const post = (path, data) => page.evaluate(([p, d]) => api(p, d), [path, data]);
  const base = await page.evaluate(() => clone(state.applied));
  await post('/api/presets/save', {name: 'Low boost', kind: 'mic', settings: {...base, gain: 2, bass: {...base.bass, gain: 6}}});
  await post('/api/preview', {settings: {...base, gain: 15}}); await post('/api/apply', {});
  await page.reload(); await page.waitForFunction(() => !document.querySelector('.app').inert);
  await page.evaluate(() => go('mic'));
  await page.evaluate(() => [...document.querySelectorAll('#micCustom .pitem')].find(b => b.textContent.includes('Low boost')).click());
  await page.locator('[data-preset-boost] [data-act=keepboost]').click();
  if (!await page.evaluate(() => cur.gain === 15 && cur.bass.gain === 6)) throw Error('Keep boost lost the preset or the boost');
  if (await page.locator('[data-preset-boost]').count()) throw Error('Question stayed after the answer');
  await page.waitForFunction(() => !previewTimer && !previewPending);
  await post('/api/presets/delete', {name: 'Low boost', kind: 'mic'});
  await post('/api/preview', {settings: base}); await post('/api/apply', {});
  await page.reload(); await page.waitForFunction(() => !document.querySelector('.app').inert);
}
