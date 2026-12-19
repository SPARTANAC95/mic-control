'use strict';

// Rust Live owns the virtual cable. Keep physical APO connectivity independent.
const LiveEngine = (() => {
  let issue = '';
  const dirty = () => !!(state.dirty || previewFailure);
  const set = (node, text) => { if (node.textContent !== text) node.textContent = text; };
  const number = (value, unit = '', precision = 0) =>
    Number.isFinite(value) ? value.toFixed(precision) + unit : '—';
  const ms = value => number(value, ' ms', 1);
  const db = value => number(value, ' dB', 1);
  const level = value => value > 0 ? number(20*Math.log10(value), ' dBFS', 1) : value === 0 ? 'Silent' : '-';
  const status = () => {
    const l = state.live;
    if (l.status?.rejected && l.error) return {label:'Previous sound',lamp:'warn'};
    if (l.error) return {label: l.active ? 'Interrupted' : 'Stopped', lamp: 'bad'};
    if (l.pending) return {label: l.running ? 'Updating' : 'Starting', lamp: 'warn'};
    if (!l.active) return {label: l.available ? 'Off' : 'Unavailable', lamp: ''};
    if (!l.running) return {label: 'Waiting', lamp: 'warn'};
    if (l.status?.rebuffering) return {label: 'Buffering', lamp: 'warn'};
    return {label: cur.mute ? 'Cable muted' : 'Running', lamp: cur.mute ? 'bad' : ''};
  };
  const delay = () => {
    const l = state.live, value = l.status?.latencyMs;
    return l.running && Number.isFinite(value) ? '≈ ' + Math.round(value) + ' ms DSP' : 'Rust Live';
  };

  function open() {
    go('settings');
    requestAnimationFrame(() => {
      if (page !== 'settings') return;
      const card = $('#liveEngine');
      card.scrollIntoView({block:'start'});
      card.focus({preventScroll:true});
    });
  }

  function init() {
    $('#perfDevices').onclick = () => test('devices');
    $('#perfLoad').onclick = () => test('load');
    $('#perfCompare').onclick = () => test('compare');
    $('#perfCancel').onclick = () => test('cancel');
    $('#liveBtn').onclick = $('#stLive').onclick = open;
    $('#liveSetup').onclick = () => {
      $('#detachBtn').scrollIntoView({block:'center'});
      $('#detachBtn').focus({preventScroll:true});
    };
    $('#liveStart').onclick = () => change({start:true});
    $('#liveStop').onclick = $('#stStopLive').onclick = () => change({start:false});
    $('#liveProtect').onclick = () => change({protected:!state.live.protected});
    $('#liveSmartGate').onclick = () => change({smartGate:!state.live.smartGate});
  }

  function change(body) {
    const stop = body.start === false;
    return action(async () => {
      issue = '';
      try {
        if (!stop) {
          if (dirty()) throw Error('Apply or revert your edits first.');
          // Flush only an undo back to the applied settings. Never start on a draft.
          if (previewTimer || previewPending) await flushPreview();
          if (dirty()) throw Error('Apply or revert your edits first.');
        }
        const fresh = await api('/api/live', body);
        // Stop is independent of a failed or debounced preview. Keep those edits.
        if (stop && (dirty() || previewTimer || previewPending)) mergeWhileEditing(fresh);
        else takeState(fresh);
        if (fresh.live?.pending) setTimeout(ping, 700);
      } catch (e) {
        issue = e.message || 'Could not change the audio engine.';
        // A lost reply can leave a process running. Check before offering Start again.
        try { mergeWhileEditing(await api('/api/state')); } catch { render(); }
        throw e;
      }
    });
  }

  function onPing(next) {
    const prior = state.live;
    state.live = next;
    CablePreview.sync(state);
    if (!prior || prior.active !== next.active || prior.protected !== next.protected) syncAll();
    else if (prior.running !== next.running || prior.pending !== next.pending ||
        prior.error !== next.error || prior.status?.rebuffering !== next.status?.rebuffering) renderStatus();
    else {
      if (next.active) set($('#latChip'), delay());
      if (page === 'settings') renderPanel();
    }
  }

  // Avoid rewriting the DOM and dropping keyboard focus on every telemetry poll.
  function measures(id, entries) {
    const dl = $(id);
    if (!dl.childElementCount) {
      for (const [name] of entries) {
        const item = document.createElement('div'), label = document.createElement('dt');
        label.textContent = name;
        item.append(label, document.createElement('dd'));
        dl.append(item);
      }
    }
    entries.forEach(([, value, warning], i) => {
      const node = dl.children[i].lastElementChild;
      set(node, value);
      node.classList.toggle('live-alert', !!warning);
    });
  }

  function telemetry(l) {
    const t = l.status;
    $('#liveTelemetry').hidden = !(l.active && l.running && t);
    if ($('#liveTelemetry').hidden) return;
    const queue = Number.isFinite(t.queueMs) && Number.isFinite(t.targetMs)
      ? number(t.queueMs) + ' / ' + number(t.targetMs, ' ms') : '—';
    measures('#liveSummary', [
      ['DSP delay', ms(t.latencyMs)],
      ['Queue / target', queue],
      ['Mic glitches', number(t.micGlitches), t.micGlitches > 0],
      ['Underruns', number(t.underruns), t.underruns > 0],
      ['Clipped frames', number(t.clippedFrames), t.clippedFrames > 0]
    ]);
    measures('#liveDetails', [
      ['Peak', level(t.peak)],
      ['RMS', level(t.rms)],
      ['DSP clips', number(t.dspClipped), t.dspClipped > 0],
      ['Invalid DSP samples', number(t.dspInvalid), t.dspInvalid > 0],
      ['Audio CPU', number(t.audioCpuPct, '%', 1)],
      ['Mean block', number(t.meanMs, ' ms', 2)],
      ['99th percentile', number(t.p99Ms, ' ms', 2)],
      ['Slowest block', number(t.maxMs, ' ms', 2), t.maxMs > 10],
      ['Over 10 ms', number(t.overBudget), t.overBudget > 0],
      ['Partial block', ms(t.assemblyMs)],
      ['Transfer', ms(t.transferMs)],
      ['Buffer', ms(t.bufferMs)],
      ['Mic period', ms(t.micPeriodMs)],
      ['Output period', ms(t.outputPeriodMs)],
      ['Clock drift', number(t.driftPpm, ' ppm')],
      ['Overruns', number(t.overruns), t.overruns > 0],
      ['Empty device buffer', number(t.renderStarves), t.renderStarves > 0],
      ['Missing frames', number(t.missingFrames)],
      ['Invalid frames', number(t.invalidFrames), t.invalidFrames > 0],
      ['Possible clicks', number(t.clicks)],
      ['Late blocks', number(t.late)],
      ['Resyncs', number(t.resyncs)],
      ['Recoveries', number(l.recoveries)],
      ['Smart gate', l.smartGate ? db(t.gateDb) : 'Off'],
      ['Pro Audio priority', typeof t.proAudio === 'boolean' ? (t.proAudio ? 'Yes' : 'No') : '—']
    ]);
  }

  let testing = false, testError = '', lastResult = '';
  async function test(kind) {
    if (testing || !state.live) return;
    testing = true;
    testError = '';
    renderPanel();
    try {
      state.live.check = await api('/api/live/check', {test:kind});
    } catch(err) { testError = err.message; }
    finally { testing = false; renderPanel(); }
  }

  function session(l) {
    const t = l.active ? l.status : l.lastSession;
    $('#perfSession').hidden = !t?.blocks;
    if (!t?.blocks) return;
    const seconds = Math.floor(t.elapsedSec || 0);
    set($('#perfTitle'), l.active ? 'Signal check' : 'Last session');
    set($('#perfTime'), Math.floor(seconds/60)+' min '+seconds%60+' s · '+t.blocks.toLocaleString()+' blocks');
    const gaps = (t.micGlitches || 0) + (t.underruns || 0) + (t.overruns || 0);
    const faults = (t.invalidFrames||0) + (t.dspInvalid||0);
    const clips = Math.max(t.dspClipped||0,t.clippedFrames||0,t.clipRuns||0);
    measures('#perfEvents', [
      ['Stream gaps', number(gaps), gaps],
      ['Short silences', number(t.dropouts), t.dropouts],
      ['Repeated audio', number(t.repeats), t.repeats],
      ['Crackle bursts', number(t.crackles), t.crackles],
      ['Clip bursts', number(t.clipRuns), t.clipRuns]
    ]);
    const tips = [];
    if (gaps || t.overBudget || faults || l.recoveries)
      tips.push('Check USB and CPU load. '+(t.overBudget||0)+' blocks over 10 ms, '+faults+' invalid samples, '+l.recoveries+' recoveries.');
    if (clips) tips.push('Full-scale samples detected. Check the input gain and limiter.');
    if (t.repeats || t.dropouts || t.crackles) tips.push('Possible voice artifacts. Check a cable recording before retuning.');
    if (!tips.length) tips.push('No gaps or signal warnings detected so far.');
    tips.push('Signal warnings are estimates before Discord.');
    set($('#perfHint'),tips.join(' '));
    $('#perfHint').classList.toggle('live-alert',tips.length > 2 || !!(gaps || t.overBudget || faults || l.recoveries || clips || t.repeats || t.dropouts || t.crackles));
  }

  function renderCheck(l) {
    const c=l.check || {};
    const locked = l.active ? 'Stop Rust Live before running a performance test.' :
      dirty() ? 'Apply or revert your edits first.' :
      state.monitor?.on || state.bypass || state.voiceMeasuring ? 'Finish monitoring, bypass or recording first.' : '';
    $('#perfLoad').disabled = $('#perfDevices').disabled = $('#perfCompare').disabled = !!(testing || c.busy || locked || !l.available);
    $('#perfCancel').hidden = !c.busy;
    $('#perfCancel').disabled = testing;
    const busy = c.kind==='devices'?'Device timing test':c.kind==='load'?'Stress test':'Renderer comparison';
    const message = testError || c.error || (c.busy ? busy+' running · '+(c.seconds||0)+' s' :
       locked || (c.cancelled?'Test cancelled.':c.result?busy+' complete.':''));
    set($('#perfMessage'),message);
    $('#perfMessage').classList.toggle('live-alert',!!(testError || c.error));
    const v=c.result;
    $('#perfReport').hidden = !v;
    const identity=JSON.stringify(v);
    if (!v || lastResult === identity) return;
    lastResult=identity;
    const columns=$('#perfColumns'), rows=$('#perfRows');
    columns.replaceChildren();
    rows.replaceChildren();
    const cells=(tr,values,tag='td')=>values.forEach((value,i)=>{
      const cell=document.createElement(i===0?'th':tag);
      if (cell.tagName==='TH') cell.scope=tag==='th'?'col':'row';
      cell.textContent=value;
      tr.append(cell);
    });
    const row = (...values) => cells(rows.insertRow(),values);
    if(c.kind==='devices'){
      const {perf:a,stats:x}=v.baseline, {perf:b,stats:y}=v.loaded;
      cells(columns,['Device timing','Baseline','Under load'],'th');
      row('CPU · one core',number(a.audioCpuPct,'%',1),number(b.audioCpuPct,'%',1));
      row('99th percentile',number(a.p99Ms,' ms',2),number(b.p99Ms,' ms',2));
      row('Worst block',number(a.maxMs,' ms',2),number(b.maxMs,' ms',2));
      row('Over 10 ms',a.overBudget+' / '+a.blocks,b.overBudget+' / '+b.blocks);
      row('Mic gaps',number(x.micGlitches),number(y.micGlitches));
      row('Underruns',number(x.underruns),number(y.underruns));
      row('Overruns',number(x.overruns),number(y.overruns));
      row('Late writes',number(x.late),number(y.late));
      row('Final queue',ms(x.transferMs),ms(y.transferMs));
      set($('#perfNote'),v.loadWorkers+' load threads. The test sent silence. Final queue estimates include the Windows playback buffer. Discord, the network and gameplay are outside this test.');
    } else if(c.kind==='load'){
      const a=v.baseline,b=v.loaded;
      cells(columns,['Audio thread','Baseline','Under load'],'th');
      row('CPU · one core',number(a.audioCpuPct,'%',1),number(b.audioCpuPct,'%',1));
      row('99th percentile',number(a.p99Ms,' ms',2),number(b.p99Ms,' ms',2));
      row('Worst block',number(a.maxMs,' ms',2),number(b.maxMs,' ms',2));
      row('Deadlines missed',a.missedDeadlines+' / '+a.blocks,b.missedDeadlines+' / '+b.blocks);
      row('Clipped samples',number(a.clipped),number(b.clipped));
      row('Invalid samples',number(a.invalid),number(b.invalid));
      set($('#perfNote'),v.loadWorkers+' load threads. '+(v.sameOutput?'Both passes produced matching audio.':'Audio differed between runs.')+
        ' Deadlines include scheduling delays. The test excludes hardware and gameplay.');
    } else {
      const a=v.voices.voiceLab,b=v.voices.rustLive;
      cells(columns,['Offline render','Voice Lab','Rust Live'],'th');
      row('Median time',ms(a.medianWallMs),ms(b.medianWallMs));
      row('Worker CPU',ms(a.medianWorkerCpuMs),ms(b.medianWorkerCpuMs));
      row('Peak',number(a.peakDbfs,' dBFS',1),number(b.peakDbfs,' dBFS',1));
      row('Average RMS',number(a.rmsDbfs,' dBFS',1),number(b.rmsDbfs,' dBFS',1));
      row('Repeatable',a.repeatable?'Yes':'No',b.repeatable?'Yes':'No');
      set($('#perfNote'),v.runsPerWorker+' timed runs per engine after warm-up. Times include startup. '+
        (v.comparison.exactMatch?'Output samples match.':'Relative difference '+db(v.comparison.relativeErrorDb)+'.'));
    }
  }

  function renderPanel() {
    const l = state.live;
    if (!l) return;
    const active = !!l.active, attached = !state.apo.detached, pending = !!l.pending;
    const s = status();
    const edits = dirty() ? 'Apply or revert your edits first.' : '';
    const startBlock = edits || (l.check?.busy ? 'Finish the performance test first.' : '') || l.blocked || (!l.available ? 'The native engine is unavailable.' :
      attached ? 'Disconnect Equalizer APO before starting Rust Live.' :
      state.monitor?.on ? 'Turn off Monitor before starting Rust Live.' : '');
    const lock = edits || (pending ? 'Wait for the engine to finish switching.' : '');
    const gateLock = lock || (active && l.protected ? 'Turn off protected mode to change the gate while live.' : '');
    const problem = issue || l.error || '';
    set($('#liveStatus'), s.label);
    $('#liveStatus').className = s.lamp || (active ? 'running' : '');
    $('#liveSetup').hidden = active || !l.available || !attached || $('#detachBtn').hidden;
    $('#liveStart').hidden = active;
    $('#liveStart').disabled = !!startBlock || pending;
    $('#liveStop').hidden = !active;
    set($('#liveProblem'), problem);
    $('#liveProblem').hidden = !problem;
    const hint = active ? (l.protected && dirty() ? 'Your call keeps the applied sound until you choose Apply.' : '') :
      startBlock || 'Ready to send your applied sound to the virtual cable.';
    set($('#liveHint'), hint);
    $('#liveHint').hidden = !hint || hint === problem;
    const dev = currentDevice();
    set($('#liveSource'), dev ? [dev.adapter, dev.name].filter(Boolean).join(' · ') : 'No input');
    set($('#liveOutput'), l.output || 'CABLE Input');
    $('#liveProtect').disabled = !!lock;
    $('#liveProtect').setAttribute('aria-checked', String(!!l.protected));
    set($('#liveProtectHelp'), lock || (l.protected ?
      'Edits wait for Apply. Mute stays immediate. A/B and Auto level are paused.' :
      'Hold edits until Apply and pause automatic reloads on either engine.'));
    $('#liveSmartGate').disabled = !!gateLock || !l.available;
    $('#liveSmartGate').setAttribute('aria-checked', String(!!l.smartGate));
    const gateOn = cur.enabled && cur.gate?.on;
    set($('#liveGateHelp'), gateLock || (l.smartGate && !gateOn ?
      'Enable effects and Noise gate on the Mic page to use this.' :
      'Adapt the noise gate to your room in Rust Live. Requires Noise gate on.'));
    telemetry(l);
    session(l);
    renderCheck(l);
  }

  function render() {
    const l = state.live;
    $('#liveEngine').hidden = $('#liveBtn').hidden = !l;
    if (!l) return;
    const active = !!l.active;
    document.body.classList.toggle('live-protected', !!l.protected);
    $('#stStopLive').hidden = !active;
    $('#liveBtn').classList.toggle('running', active && l.running && !l.pending && !l.error);
    $('#deviceSel').disabled = $('#gOnTg').disabled = $('#stGuitar').disabled = active;
    $('#restoreBtn').disabled = active || !!l.protected;
    $('#autoLevelBtn').disabled = active || !!l.protected;
    for (const el of $$('[data-act="hook"]')) el.disabled = active;
    // The monitor also owns a short disabled state while it changes device.
    const monitor = $('#stMonitor');
    if (active || monitor.dataset.liveLock) {
      monitor.disabled = active;
      if (active) monitor.dataset.liveLock = '1';
      else delete monitor.dataset.liveLock;
    }
    $('#stMonitor').title = active ? 'Stop Rust Live before using Monitor.'
      : 'Hear the local input before Discord processing. Use headphones.';
    $('#meterBtn').title = active ? 'Measure the physical mic before Rust Live.' : 'Start or stop the live microphone meter';
    $('#stTest').title = active ? 'Record the physical mic before Rust Live. Use Discord’s Mic Test for the cable.'
      : 'Record 5 seconds and play them back';
    if (!recorder && player.paused && !$('#stTest').disabled) set($('#stTest span'), active ? 'Raw test' : 'Test');
    $('#latChip').title = active ? 'Estimated Rust block and effect delay. Device transfer and Discord are additional.'
      : 'Estimated delay reported by active plugins. Device and wireless delays are additional.';
    if (page === 'settings') renderPanel();
  }

  return Object.freeze({init, open, render, status, delay, onPing});
})();
