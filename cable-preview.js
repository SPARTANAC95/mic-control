'use strict';

// A private, one-shot check of the receiving end of VB-CABLE. Never open
// the default microphone for permission or send audio to the web server.
const CablePreview = (() => {
  const RATE = 48000, SECONDS = 8;
  const cable = /^CABLE Output \((?:\d+-\s*)?VB-Audio Virtual Cable\)(?: \([\da-f]{4}:[\da-f]{4}\))?$/i;
  const headphones = /\b(?:headphones?|headsets?|earphones?|earbuds?|airpods|audeze maxwell)\b/i;
  const virtual = /cable|virtual|voicemeeter|vb-audio|loopback|sonar|stereo mix|soundboard|audio relay|speakers?/i;
  const named = d => d.label && d.deviceId && !['default','communications'].includes(d.deviceId);
  // Windows exposes both USB dongle endpoints of the Maxwell as Speakers.
  const maxwell = /^Speakers \((?:\d+-\s*)?USB-Audeze Maxwell (?:Game|Chat)\)(?: \([\da-f]{4}:[\da-f]{4}\))?$/i;
  const allowed = d => d.kind === 'audiooutput' && named(d) &&
    (maxwell.test(d.label) || (headphones.test(d.label) && !virtual.test(d.label)));
  const db = value => value > 0 ? (20 * Math.log10(value)).toFixed(1) + ' dBFS' : 'Silent';
  const el = id => document.getElementById('cp' + id);
  let root, job, take, current, comparison;

  function init() {
    root = document.getElementById('cablePreview');
    root.innerHTML = `
      <div class="cp-head">
        <div><b>Discord input preview</b>
          <p class="desc" id="cpGuide">Hear CABLE Output before Discord filters and compression. Mute your call first. This includes any clips sent to the cable.</p>
        </div>
        <button class="btn" id="cpRecord" aria-describedby="cpGuide cpHint" disabled>Record 8 s</button>
        <button class="btn" id="cpStop" hidden>Cancel</button>
      </div>
      <p class="desc" id="cpHint"></p>
      <div id="cpProgress" hidden>
        <progress id="cpTime" aria-label="Time recorded" max="8" value="0"></progress>
        <small id="cpLevel"></small>
      </div>
      <div id="cpResult" hidden>
        <span id="cpStats"></span>
        <div class="cp-row">
          <select class="sel" id="cpOutput" aria-label="Preview headphones"></select>
          <button class="btn white" id="cpPlay" disabled>Play</button>
          <button class="btn" id="cpUse">Use for comparison</button>
          <button class="btn" id="cpClear">Discard</button>
        </div>
      </div>
      <p id="cpMessage" role="status" hidden></p>`;
    comparison = CallCheck.create(root, {allowed, canPlay:() => !job && !current?.monitor?.on &&
      page==='settings' && !document.hidden, clearCable:discard});
    el('Use').onclick = () => { if(take && !job) comparison.attach(take); };
    el('Record').onclick = record;
    el('Stop').onclick = () => stop();
    el('Output').onchange = draw;
    el('Play').onclick = play;
    el('Clear').onclick = discard;
    navigator.mediaDevices?.addEventListener?.('devicechange', () => {
      comparison.stop();
      if (!job && !take) return;
      discard();
      message('Audio devices changed. Check your connections and record again.', true);
    });
    document.addEventListener('visibilitychange', () => { if (document.hidden) { discard(); comparison.leave(); } });
    window.addEventListener('pagehide', () => { discard(); comparison.leave(); });
  }

  function message(text = '', warn = false) {
    el('Message').textContent = text;
    el('Message').hidden = !text;
    el('Message').classList.toggle('cp-warn', warn);
  }

  function blocked() {
    if (!current?.live?.active || !current.live.running) return 'Start Rust Live to check the cable.';
    if (current.live.pending) return 'Wait for the engine to finish switching.';
    if (current.monitor?.on) return 'Turn off Monitor before recording.';
    if (!navigator.mediaDevices?.getUserMedia || !window.AudioWorkletNode || !AudioContext.prototype.setSinkId)
      return 'Use an up-to-date version of Chrome or Edge for headphone playback.';
    return '';
  }

  function sync(next) {
    current = next;
    if (!root) return;
    if (page !== 'settings' || document.hidden) comparison.leave();
    else if (current?.monitor?.on) comparison.stop();
    if (page !== 'settings' || document.hidden || !next?.live?.running || !next.live.active) {
      if (job || take) discard();
    } else if (job && (blocked() || current.live.recoveries !== job.recoveries ||
               current.live.status?.muted !== job.muted || current.live.status?.serial !== job.serial)) {
      stop('The live signal changed. Try again with a steady connection.');
    }
    draw();
  }

  function draw() {
    const why = blocked();
    const hint = why || 'Requires browser mic permission. The take stays in memory until you leave Settings.';
    if (el('Hint').textContent !== hint) el('Hint').textContent = hint;
    for (const name of ['Record','Use','Clear','Play']) syncProp(el(name), 'hidden', !!job);
    syncProp(el('Record'), 'disabled', !!why);
    syncProp(el('Stop'), 'hidden', !job);
    syncProp(el('Stop'), 'textContent', job?.playing ? 'Stop' : 'Cancel');
    syncProp(el('Progress'), 'hidden', !job?.recording);
    syncProp(el('Result'), 'hidden', !take);
    syncProp(el('Output'), 'disabled', !!job || el('Output').options.length < 2);
    syncProp(el('Play'), 'disabled', !!job || !take || !el('Output').value || !!why);
  }

  function stop(reason = '') {
    const j = job;
    job = null;
    if (j) {
      clearTimeout(j.timer);
      if (j.node) {
        j.node.port.onmessage = null;
        j.node.port.postMessage('cancel');
        j.node.disconnect();
      }
      j.stream?.getTracks().forEach(track => track.stop());
      j.source?.disconnect();
      if (j.playing && j.source) {
        j.source.onended = null;
        try { j.source.stop(); } catch {}
      }
      j.context?.close().catch(() => {});
    }
    message(reason, !!reason);
    draw();
  }

  function discard() {
    take = null;
    el('Stats').textContent = '';
    el('Output').replaceChildren();
    stop();
  }

  function start(playing) {
    const l = current.live;
    const j = job = {playing, recoveries:l.recoveries, muted:l.status?.muted, serial:l.status?.serial};
    j.timer = setTimeout(() => { if (job === j) stop('Audio timed out. Check your devices and try again.'); }, 15000);
    draw();
    return j;
  }

  function showTake(samples, outputs) {
    let peak = 0, energy = 0, clips = 0;
    for (const v of samples) {
      peak = Math.max(peak, Math.abs(v));
      energy += v*v;
      if (Math.abs(v) >= 1) clips++;
    }
    take = samples;
    el('Stats').textContent = `8 s · 48 kHz mono · Peak ${db(peak)} · RMS ${db(Math.sqrt(energy / samples.length))} · ${clips} full-scale samples`;
    const select = el('Output');
    select.replaceChildren(new Option(outputs.length ? 'Choose headphones' : 'No headphones detected', ''));
    for (const out of outputs) select.add(new Option(out.label, out.deviceId));
    if (!outputs.length) message('Connect physical headphones before recording. Default and virtual outputs are excluded.', true);
    else if (peak < .0001) message('The cable was nearly silent. Check mute and the Rust Live signal.', true);
    else if (clips) message('Possible clipping. Lower the voice output level and repeat the test.', true);
    else message('Ready. Start with low headphone volume.');
    draw();
  }

  async function record() {
    if (job || blocked() || page !== 'settings') return;
    comparison.stop();
    discard();
    const j = start(false);
    const media = navigator.mediaDevices;
    message('Checking CABLE Output…');
    try {
      const list = await media.enumerateDevices();
      if (j !== job) return;
      if (!list.some(d => d.kind === 'audioinput' && d.label))
        throw Error('Allow microphone access in the browser’s site settings first. No device was opened.');
      const inputs = list.filter(d => d.kind === 'audioinput' && named(d) && cable.test(d.label));
      if (inputs.length !== 1) throw Error('Choose a single standard VB-Audio CABLE Output in Windows. No input was opened.');
      const id = inputs[0].deviceId;
      const opened = await media.getUserMedia({audio:{
        deviceId:{exact:id}, echoCancellation:{exact:false}, noiseSuppression:{exact:false},
        autoGainControl:{exact:false}, channelCount:{ideal:2}, sampleRate:{ideal:RATE}
      }, video:false});
      // getUserMedia can resolve long after a cancellation or a timeout.
      if (j !== job) { opened.getTracks().forEach(track => track.stop()); return; }
      j.stream = opened;
      const [track] = opened.getAudioTracks(), cfg = track?.getSettings();
      if (opened.getTracks().length !== 1 || track?.readyState !== 'live' ||
          !cable.test(track.label) || cfg.deviceId !== id || cfg.echoCancellation || cfg.noiseSuppression || cfg.autoGainControl)
        throw Error('Could not confirm an unprocessed VB-CABLE input. Capture stopped.');
      const lost = () => { if (j === job) stop('CABLE Output disconnected. Record again after reconnecting.'); };
      track.addEventListener('ended', lost);
      track.addEventListener('mute', lost);
      // No output node or audible sink exists during recording.
      const ctx = j.context = new AudioContext({sampleRate:RATE, sinkId:{type:'none'}});
      await ctx.resume();
      if (j !== job) return;
      await ctx.audioWorklet.addModule('/voice-capture.js');
      if (j !== job) return;
      if (ctx.sampleRate !== RATE || !opened.active || track.muted) throw Error('CABLE Output is unavailable at 48 kHz.');
      const node = j.node = new AudioWorkletNode(ctx,'voice-capture',{numberOfInputs:1,numberOfOutputs:0,processorOptions:{seconds:SECONDS}});
      j.source = ctx.createMediaStreamSource(opened);
      j.source.connect(node);
      node.onprocessorerror = () => { if (j === job) stop('Capture was interrupted. Please try again.'); };
      node.port.onmessage = ({data}) => {
        if (j !== job) return;
        if (data.samples) {
          stop();
          showTake(data.samples.slice(0, SECONDS * RATE), list.filter(allowed));
          return;
        }
        if (!j.recording) {
          j.recording = true;
          message('Recording CABLE Output. Speak as you would in a call.');
          draw();
        }
        el('Time').value = data.time;
        el('Level').textContent = `${Math.min(SECONDS, data.time).toFixed(1)} s · ${db(data.peak)}`;
      };
      node.port.postMessage({arm:true,input:0});
    } catch (err) {
      if (j === job) stop(err.name === 'NotAllowedError' ? 'Microphone permission was denied. Check site permissions.' : err.message);
    }
  }

  async function play() {
    const id = el('Output').value;
    if (job || !take || !id || blocked() || page !== 'settings') return;
    comparison.stop();
    const j = start(true);
    message('Checking headphones…');
    try {
      const devices = await navigator.mediaDevices.enumerateDevices();
      if (j !== job) return;
      const selected = devices.find(d => allowed(d) && d.deviceId === id);
      if (!selected || selected.label !== el('Output').selectedOptions[0]?.text)
        throw Error('Headphones changed. Check your connection before recording again.');
      const ctx = j.context = new AudioContext({sampleRate:RATE, sinkId:{type:'none'}});
      await ctx.setSinkId(id);
      if (j !== job) return;
      await ctx.resume();
      if (j !== job) return;
      if (ctx.sinkId !== id) throw Error('Headphone selection was not confirmed. Playback stopped.');
      ctx.addEventListener('sinkchange', () => {
        if (j === job && ctx.sinkId !== id) stop('Headphone output changed. Playback stopped.');
      });
      const buffer = ctx.createBuffer(1,take.length,RATE);
      buffer.copyToChannel(take,0);
      const source = j.source = ctx.createBufferSource();
      source.buffer = buffer;
      source.onended = () => { if (j === job) stop(); };
      source.connect(ctx.destination);
      source.start();
      message('Playing through ' + selected.label + '.');
    } catch (err) {
      if (j === job) stop('Playback stopped. Check headphone permissions and the selected output.');
    }
  }

  return Object.freeze({init,sync});
})();
