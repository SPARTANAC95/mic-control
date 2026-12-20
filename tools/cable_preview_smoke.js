// Isolated test server and synthetic streams only. No real endpoint may be opened.
async page => {
  if (new URL(page.url()).port !== '47827') throw Error('Use the isolated test server.');
  const check = (ok, reason) => { if (!ok) throw Error(reason); };
  await page.waitForFunction(() => !pingPending && !previewPending && !previewTimer);
  await page.evaluate(() => {
    const fake = window.cpTest = {calls:[], streams:[], sinks:[], media:navigator.mediaDevices, mode:'ok'};
    const mic = {kind:'audioinput', deviceId:'cable', label:'CABLE Output (VB-Audio Virtual Cable)'};
    fake.media.enumerateDevices = async () => [
      {kind:'audioinput', deviceId:'default', label:mic.label},
      {kind:'audioinput', deviceId:'physical', label:'Analogue 1 + 2 (Focusrite USB Audio)'},
      {kind:'audiooutput', deviceId:'hp', label:'Speakers (USB-Audeze Maxwell Game)'},
      {kind:'audiooutput', deviceId:'chat', label:'Speakers (USB-Audeze Maxwell Chat)'},
      {kind:'audiooutput', deviceId:'default', label:'Headphones (Game-Audeze Maxwell)'},
      {kind:'audiooutput', deviceId:'unsafe', label:'Headphones (VB-Audio Virtual Cable)'},
      {kind:'audiooutput', deviceId:'speaker', label:'Speakers (Realtek HD Audio)'},
      ...(fake.mode === 'missing' ? [] : [mic]),
      ...(fake.mode === 'multiple' ? [{...mic, deviceId:'other'}] : [])
    ];
    fake.media.getUserMedia = async request => {
      fake.calls.push(request);
      if (fake.mode === 'denied') throw new DOMException('Denied', 'NotAllowedError');
      if (fake.mode === 'late') await new Promise(resolve => fake.finish = resolve);
      const ctx = new AudioContext({sampleRate:48000, sinkId:{type:'none'}});
      const dest = ctx.createMediaStreamDestination();
      const osc = ctx.createOscillator(), gain = ctx.createGain();
      gain.gain.value = .125;
      osc.frequency.value = 200;
      osc.connect(gain).connect(dest);
      osc.start();
      await ctx.resume();
      const stream = dest.stream;
      fake.streams.push(stream);
      const track = stream.getAudioTracks()[0];
      Object.defineProperty(track, 'label', {value:mic.label});
      Object.defineProperty(track, 'getSettings', {value:() => ({
        deviceId:fake.mode === 'wrong' ? 'physical' : 'cable', echoCancellation:false,
        noiseSuppression:fake.mode === 'processed', autoGainControl:false
      })});
      const stop = track.stop.bind(track);
      Object.defineProperty(track, 'stop', {value:() => { stop(); ctx.close(); }});
      return stream;
    };
    // Preserve the devicechange listener installed at initialization.
    Object.defineProperty(AudioContext.prototype, 'setSinkId', {value:async function(id) {
      if (fake.streams.some(s => s.active)) throw Error('Capture leaked into playback');
      fake.sinks.push(id);
      Object.defineProperty(this, 'sinkId', {value:fake.mode === 'fallback' ? 'default' : id});
    }});
    const initial = clone(state);
    initial.monitor.on = false;
    initial.live = {active:true,running:true,available:true,status:{serial:1,muted:false},pending:false,recoveries:0};
    api = async path => {
      if (path.startsWith('/api/ping')) return {revision:initial.revision,live:clone(initial.live)};
      if (path === '/api/state') return clone(initial);
      throw Error('Unexpected server call during cable preview');
    };
    takeState(initial);
    go('settings');
  });
  await page.waitForSelector('#cpRecord:enabled');
  check(await page.evaluate(() => !cpTest.calls.length), 'Opened an input automatically');
  const mode = m => page.evaluate(m => cpTest.mode = m,m);
  const record = () => page.click('#cpRecord');
  const inactive = () => page.waitForFunction(() => cpTest.streams.every(s => !s.active) && document.getElementById('cpStop').hidden);
  for (const reason of ['missing','multiple','wrong','denied','processed']) {
    await mode(reason);
    await record();
    await page.waitForSelector('#cpMessage.cp-warn');
    await inactive();
    check(!await page.isVisible('#cpResult'), 'Accepted a bad stream ' + reason);
  }
  check(await page.evaluate(() => cpTest.calls.length === 3), 'Opened ambiguous device');
  await mode('late');
  await record();
  await page.waitForFunction(() => !!cpTest.finish);
  await page.click('#cpStop');
  await page.evaluate(() => cpTest.finish());
  await page.waitForFunction(() => cpTest.streams.length === 3);
  await inactive();
  await mode('ok');
  await record();
  await page.waitForSelector('#cpProgress');
  await page.click('[data-go=mic]');
  await inactive();
  await page.click('[data-go=settings]');
  await record();
  await page.waitForSelector('#cpProgress');
  await page.evaluate(() => cpTest.media.dispatchEvent(new Event('devicechange')));
  await inactive();
  check((await page.innerText('#cpMessage')).includes('devices changed'),'Device change did not cancel capture');
  await record();
  await page.waitForSelector('#cpStats', {timeout:15000});
  await inactive();
  check((await page.textContent('#cpStats')).includes('-18.1 dBFS'), 'Expected 0.125 peak on cable');
  check(await page.isDisabled('#cpPlay') && await page.locator('#cpOutput option').count() === 3,
    'Unselected, default or virtual output permitted');
  await page.selectOption('#cpOutput','hp');
  await mode('fallback');
  await page.click('#cpPlay');
  await page.waitForSelector('#cpMessage.cp-warn');
  await inactive();
  await mode('ok');
  await page.click('#cpPlay');
  await page.waitForFunction(() => document.getElementById('cpMessage').textContent.includes('Playing through'));
  await page.click('#cpStop');
  check(await page.evaluate(() => cpTest.sinks.join() === 'hp,hp' &&
    cpTest.calls.every(({audio:a}) => a.deviceId.exact === 'cable' && a.echoCancellation.exact === false &&
      a.noiseSuppression.exact === false && a.autoGainControl.exact === false)), 'Wrong input, processing or output');
  for (const width of [320,390,760,1320]) {
    await page.setViewportSize({width, height:800});
    check(await page.evaluate(() => {
      const e = document.getElementById('cablePreview');
      return e.scrollWidth <= e.clientWidth + 1;
    }), 'Preview overflow at ' + width);
  }
  await page.click('#cpUse');
  check(!await page.isVisible('#cpResult') && (await page.innerText('#ccLocalName')).includes('CABLE Output'),
    'Did not move the cable preview into the local comparison slot');
  await page.click('#callCheck summary');
  await page.waitForFunction(()=>!document.querySelector('#ccLocalName').textContent.includes('CABLE Output'));
  await page.click('[data-go=mic]');
  await page.click('[data-go=settings]');
  check(!await page.isVisible('#cpResult'), 'Private preview survived navigation');
}
