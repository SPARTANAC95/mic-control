// Playwright CLI run-code input; synthetic audio only, never opens a physical mic or speaker.
async page => {
  if (new URL(page.url()).port !== '47827') throw new Error('Use the isolated server.');
  await page.addInitScript(() => {
    const contexts = [];
    window.testAudioMode = 'working';
    window.testAudioRequests = [];
    Object.defineProperty(navigator, 'mediaDevices', { value: {
      async enumerateDevices() {
        if (window.testAudioMode === 'enumeration-error') throw new Error('Device enumeration failed');
        if (window.testAudioMode === 'missing') return [];
        return [{ kind: 'audioinput', deviceId: 'synthetic-mic', label: 'Analogue 1 + 2 (Focusrite USB Audio)' },
                { kind: 'audiooutput', deviceId: 'default', label: 'Default - Headphones (Mock)' }];
      },
      async getUserMedia(constraints) {
        window.testAudioRequests.push(constraints);
        const ctx = new AudioContext(); contexts.push(ctx);
        const fake = ctx.createMediaStreamDestination().stream;
        const track=fake.getAudioTracks()[0], format=track.getSettings();
        track.getSettings=()=>({...format,deviceId:"synthetic-mic"});
        return fake;
      }
    } });
    HTMLMediaElement.prototype.play = function () { return Promise.reject(new Error('Synthetic playback failure')); };
    window.addEventListener('pagehide', () => contexts.forEach(ctx => ctx.close()));
  });
  const errors = [];
  page.on('pageerror', error => errors.push(error.message));
  await page.reload();
  await page.waitForFunction(() => !document.querySelector('.app').inert);
  const meter = page.getByRole('button', { name: 'Meter', exact: true });
  await meter.click();
  await page.waitForFunction(() => document.querySelector('#meterBtn').getAttribute('aria-pressed') === 'true');
  if (!await page.evaluate(() => window.testAudioRequests.some(r => r.audio?.deviceId?.exact === 'synthetic-mic'))) throw new Error('Meter used the wrong input');
  await meter.click();
  await page.waitForFunction(() => document.querySelector('#meterBtn').getAttribute('aria-pressed') === 'false');

  await page.evaluate(() => { window.testAudioMode = 'missing'; window.testAudioRequests = []; });
  await meter.click();
  await page.getByRole('status').filter({ hasText: 'selected microphone is unavailable' }).waitFor();
  if (await page.evaluate(() => window.testAudioRequests.some(r => typeof r.audio === 'object'))) throw new Error('Missing mic silently fell back to another input');

  await page.evaluate(() => { window.testAudioMode = 'enumeration-error'; });
  await meter.click();
  await page.getByRole('status').filter({ hasText: 'Device enumeration failed' }).waitFor();
  await page.evaluate(() => { window.testAudioMode = 'working'; });
  await page.getByRole('button', { name: 'Test', exact: true }).click();
  await page.getByRole('button', { name: 'Recording 5', exact: true }).waitFor();
  await page.getByRole('button', { name: 'Test', exact: true }).waitFor({ timeout: 10000 });
  await page.getByRole('status').filter({ hasText: 'Playback could not start' }).waitFor();
  if (errors.length) throw new Error(errors.join('\n'));
  await meter.click();
}
