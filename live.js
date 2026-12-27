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
    if (l.active && l.reconnectSec!=null) return {label:'Reconnecting · '+l.reconnectSec+' s',lamp:'warn'};
    if (l.active && l.pulse?.link==='stale') return {label:'No fresh data',lamp:'bad'};
    if (l.running && l.mutePending) return {label:cur.mute?'Muting':'Unmuting',lamp:'warn'};
    if (l.status?.rejected && l.error) return {label:'Previous sound',lamp:'warn'};
    if (l.error) return {label: l.active ? 'Interrupted' : 'Stopped', lamp: 'bad'};
    if (l.pending) return {label: l.running ? 'Updating' : 'Starting', lamp: 'warn'};
    if (!l.active) return {label: l.available ? 'Off' : 'Unavailable', lamp: ''};
    if (!l.running) return {label: 'Waiting', lamp: 'warn'};
    if (l.status?.rebuffering) return {label: 'Buffering', lamp: 'warn'};
    if (cur.mute || l.status?.muted) return {label:'Cable muted',lamp:'bad'};
    if (l.pulse?.link==='waiting') return {label:'No cable write',lamp:'warn'};
    if (l.pulse?.link==='signal') {
      const sound=l.protected ? state.applied : cur;
      return {label:sound.enabled && !bypass && !state.voiceMeasuring?'Cable signal':'Bypassed signal',lamp:''};
    }
    if (l.pulse?.link==='quiet') return {label:'Cable quiet',lamp:''};
    return {label:'Running',lamp:''};
  };
  const delay = () => {
    const l = state.live, value = l.status?.latencyMs;
    if (l.pulse?.link==='stale') return 'No fresh data';
    if (l.running && Number.isFinite(l.pulse?.pathMs)) return '≈ '+Math.round(l.pulse.pathMs)+' ms local';
    return l.running && Number.isFinite(value) ? '≈ ' + Math.round(value) + ' ms DSP' : 'Rust Live';
  };

  function open() {
    go('settings');
    $('#cableOptions').open = true;
    requestAnimationFrame(() => {
      if (page !== 'settings') return;
      const card = $('#liveEngine');
      card.scrollIntoView({block:'start'});
      card.focus({preventScroll:true});
    });
  }

  // The regular heartbeat runs every three seconds. Refresh only while the
  // user is waiting for a mute acknowledgement and the window is visible.
  let confirmation;
  function confirmMute() {
    if (confirmation || document.hidden || !state.live?.mutePending) return;
    confirmation = setTimeout(async () => {
      try { if (state.live?.mutePending && !document.hidden) await ping(); }
      finally { confirmation = null; confirmMute(); }
    }, 160);
  }

  // Read the small counter snapshot only while Rust Live has a visible client.
  // A slow response must never undo Stop, a newer heartbeat or a mute request.
  let polling=false, gameBusy=false, healthTimer;
  function scheduleHealth() {
    if (document.hidden || !state?.live?.active || !state.live.pulse) {
      clearTimeout(healthTimer);
      healthTimer = null;
    } else if (!healthTimer) {
      healthTimer = setTimeout(() => {
        healthTimer = null;
        pollHealth();
        scheduleHealth();
      }, 400);
    }
  }
  async function pollHealth() {
    const prior=state?.live;
    if (polling || !prior?.active || !prior.pulse || document.hidden || actionBusy || pingPending || gameBusy) return;
    polling=true;
    const queue=mutationQueue;
    const fresh=()=>prior===state?.live && queue===mutationQueue && !document.hidden && !actionBusy && !pingPending && !gameBusy;
    try {
      const next=await api('/api/live/status',undefined,1450);
      if (!fresh()) return;
      if (!next?.active || !next.pulse || next.protected!==prior.protected || next.adaptive!==prior.adaptive || next.distance!==prior.distance || next.focus!==prior.focus ||
          typeof next.desiredMute==='boolean' && next.desiredMute!==cur.mute) {
        await ping();
      } else onPing(next);
    } catch {
      if (fresh()) onPing({...prior,pulse:{link:'stale'}});
    } finally { polling=false; }
  }

  function updateStrip(l) {
    if (!l.active) return;
    const s=status(), hint=l.pulse?.alert;
    const alert=hint && describe(hint);
    const caption='Rust Live · '+s.label;
    $('#liveBtn').classList.toggle('running', l.running && !l.pending && !l.error && !s.lamp);
    set($('#stLive span'),caption);
    $('#stLive i').className='lamp '+(s.lamp || (alert?'warn':''));
    $('#stLive').title=[caption,alert, 'Open engine settings'].filter(Boolean).join(' · ');
    if(page==='home') set($('#deskEngine'),caption);
  }

  function health(l, measured) {
    const t=l.status||{}, p=l.pulse||{}, events=p.alert||{};
    const chart=$('#healthPlot'), tag=$('#healthState');
    const recent=p.trend||[];
    chart.hidden=!l.running || p.link==='stale' || recent.length<2;
    if(!chart.hidden) {
      const top=Math.max(100, Math.ceil(Math.max(...recent.map(r=>r[1]||0))/50)*50);
      const line=(index,max)=>{
        let prior=Infinity, result='';
        for(const row of recent) {
          if(!Number.isFinite(row[index]))continue;
          const x=595-10*row[0], y=(66-clamp(row[index]/max,0,1)*60).toFixed(1);
          result+=(prior-row[0]===1?'L':'M')+x+' '+y;
          prior=row[0];
        }
        return result;
      };
      const mark=type=>recent.filter(r=>r[3]===type).map(r=>'M'+(595-r[0]*10)+' 61v8').join('');
      for(const [id,d] of [['Delay',line(1,top)],['CPU',line(2,100)],['Pressure',mark(1)],['Fault',mark(2)]]) {
        const path=$('#health'+id);
        if(path.getAttribute('d')!==d)path.setAttribute('d',d);
      }
      set($('#healthScale'),'0\u2013'+top+' ms  /  0\u2013100% of one core');
      set($('#healthEvents'),recent.some(r=>r[3])?'Low buffer (amber)  \u00b7  Warning (red)':'');
    }
    const clipped=events.dspClipped||events.clippedFrames||events.resampleClips||events.clipRuns;
    const reserve=t.renderReserveMs>0;
    let text='Awaiting audio', tone='', help='';
    if(!measured)text=status().label;
    else if(events.micGlitches) {
      text='Input interrupted';tone='bad';help='The mic missed audio. Check the USB connection and the interface clock before changing your preset.';
    } else if(events.overBudget) {
      text='Processing spike';tone='warn';help='Processing exceeded 10 ms. Try the CPU load test after the call.';
    } else if(events.underruns||events.overruns) {
      text='Queue interrupted';tone='bad';help='A queue emptied or overflowed. Run the device timing test after the call to check both clocks.';
    } else if(clipped) {
      text='Clipping detected';tone='bad';help='Check input gain on the loudest words. Listen to the cable preview before adding gain.';
    } else if(Object.keys(events).length) {
      text='Check signal';tone='warn';help='Review Recent events and compare the cable recording with the received audio.';
    } else if(reserve || recent.some(r=>r[0]<8 && r[3]===1)) {
      text=reserve?'Extra buffering':'Low buffer';tone='warn';
      help=reserve?'Windows needed more playback time. The reserve shrinks after 12 stable seconds.':'The playback buffer ran low. A late callback can still finish without a gap.';
    } else if(p.link==='signal') {
      text='Signal stable';tone='ok';
    } else text='Cable quiet';
    set(tag,text);tag.dataset.tone=tone;
    set($('#healthAdvice'),help);
  }

  function linkPanel(l) {
    $('#liveHealth').hidden=!l.active;
    if(!l.active) return;
    const t=l.status||{}, p=l.pulse||{}, s=status();
    const ready=l.running && !l.mutePending && !l.pending && !l.error && !cur.mute && !t.muted && !t.rebuffering;
    const measured=ready && ['signal','quiet'].includes(p.link);
    const sound=l.protected ? state.applied : cur;
    const processed=sound.enabled && !bypass && !state.voiceMeasuring;
    health(l,measured);
    const signal=measured && p.link==='signal';
    const label=$('#linkState');
    set(label,signal?(processed?'Processed signal sent to CABLE Input':'Bypassed signal sent to CABLE Input'):
      measured?'Cable connected · quiet':s.label);
    label.dataset.tone=signal?'signal':s.lamp;
    set($('#linkLevel'),measured?level(t.peak):'');
    const fraction=measured && t.peak>0 ? clamp(1+20*Math.log10(t.peak)/60,0,1) : 0;
    $('#linkTrack i').style.transform='scaleX('+fraction+')';
    set($('#linkHint'),measured ?
      'Windows accepted the cable write. Signal means a recent peak above −60 dBFS. Use Discord’s Mic Test to verify reception.' :
      l.reconnectSec!=null ? 'Waiting for the original microphone and cable. No fallback device will be used.' :
      p.link==='stale'?'No fresh engine report. Cable output is unconfirmed.':
      l.error || (cur.mute || t.muted ? 'Cable mute leaves the physical microphone live.' : 'Waiting for confirmed cable output.'));
    $('#linkStats').hidden=!l.running || p.link==='stale';
    measures('#linkStats',[
      ['DSP + queues',ms(p.pathMs)],
      ['Audio CPU · 2 s',number(t.recentCpuPct,'%',1)],
      ['Peak CPU',number(t.peakCpuPct,'%',1)],
      ['Queue',ms(t.transferMs)],
      ['Underruns',number(t.underruns),t.underruns],
      ['Clip bursts',number(t.clipRuns),t.clipRuns],
      ['Extra buffer',ms(t.renderReserveMs)]
    ]);
    const alert=describe(p.alert||{});
    $('#linkAlert').hidden=!alert;
    set($('#linkAlert'),alert?'Recent warning · '+alert:'');
  }

  async function gameAction() {
    if(gameBusy || !state.live) return;
    gameBusy=true;
    const wasActive=state.live.game?.active;
    const issue=$('#gameError');
    issue.hidden=true;
    $('#gameAction').disabled=true;
    try {
      const game=await api('/api/live/game',{action:wasActive?'finish':'begin'});
      if (state.live && (!game.active || state.live.active)) state.live.game=game;
    } catch(e) {
      set(issue,e.message || 'Could not update the game check.');
      issue.hidden=false;
    } finally {
      gameBusy=false;
      gamePanel(state.live);
      ping();
    }
  }

  function gamePanel(l) {
    const g=l.game || {}, active=!!g.active, hasRun='blocks' in g;
    $('#gameCheck').hidden=!l.active && !hasRun;
    if ($('#gameCheck').hidden) return;
    const action=$('#gameAction');
    action.hidden=!l.active && !active;
    action.disabled=gameBusy || (!active && (!l.running || l.pending || l.pulse?.link==='stale'));
    action.setAttribute('aria-pressed',String(active));
    set(action,active?'Finish game check':hasRun?'New game check':'Start game check');
    set($('#gameTitle'),active?'Checking game session':hasRun?'Last game check':'Game check');
    set($('#gameTime'),hasRun?Math.floor(g.seconds/60)+' min '+(g.seconds%60)+' s · '+number(g.blocks)+' blocks':'');
    const gaps=(g.underruns||0)+(g.overruns||0)+(g.micGlitches||0);
    const signal=(g.dropouts||0)+(g.crackles||0)+(g.repeats||0)+(g.clicks||0)+(g.clipRuns||0);
    const faults=(g.invalidFrames||0)+(g.dspInvalid||0);
    const clips=Math.max(g.clippedFrames||0,g.dspClipped||0,g.resampleClips||0);
    const issues=gaps || signal || g.overBudget || g.interruptions || faults || clips;
    const text=!hasRun?'Start before a match and finish afterwards. It runs in the tray and keeps only counters in memory. No extra CPU load test or recording.':
      active?'Minimize Mic Control and play normally. Finish here after the match. Stopping Rust Live also ends the check.' :
      !g.blocks?'No audio blocks measured. Run a longer check.':
      issues?'Warnings detected. Review recent session events and check the cable before adjusting your sound.' :
      !g.cableFrames?'No cable writes confirmed.':!g.signalPackets?'Cable writes confirmed, but no signal above −60 dBFS.':
      'Cable signal confirmed. No stream gaps, missed processing deadlines or signal warnings detected during the check.';
    const details=issues?describe(g):'';
    const timing=g.late?' Late writes can be covered by the buffer. Stream gaps are counted separately.':'';
    set($('#gameHint'),(details?text+' '+details:text)+timing);
    $('#gameStats').hidden=!hasRun;
    if(!hasRun) return;
    measures('#gameStats',[
      ['Late writes',number(g.late)],['Stream gaps',number(gaps),gaps],
      ['Signal warnings',number(signal+faults+clips),signal+faults+clips],['Over 10 ms',number(g.overBudget),g.overBudget],
      ['Interruptions',number(g.interruptions),g.interruptions],
      ['Peak CPU',number(g.peakCpuPct,'%',1)],['Max DSP + queues',ms(g.maxPathMs)],
      ['Cable signal',g.signalPackets?'Detected':'None']
    ]);
  }

  function init() {
    document.addEventListener('visibilitychange', scheduleHealth);
    $('#gameAction').onclick = gameAction;
    $('#perfSoak').onclick = () => test('soak');
    $('#perfExtended').onclick = () => test('extended');
    $('#copySession').onclick = copySession;
    $('#perfDevices').onclick = () => test('devices');
    $('#perfLoad').onclick = () => test('load');
    $('#perfCompare').onclick = () => test('compare');
    $('#perfCancel').onclick = () => test('cancel');
    $('#liveBtn').onclick = open;
    $('#stLive').onclick = () => state.live?.active ? open() : go('settings');
    $('#liveSetup').onclick = () => {
      $('#detachBtn').scrollIntoView({block:'center'});
      $('#detachBtn').focus({preventScroll:true});
    };
    $('#liveStart').onclick = () => change({start:true});
    $('#liveStop').onclick = $('#stStopLive').onclick = () => change({start:false});
    $('#liveProtect').onclick = () => change({protected:!state.live.protected});
    $('#profileStandard').onclick = () => { if (state.live.adaptive) change({adaptive:false}); };
    $('#profileAdaptive').onclick = () => { if (!state.live.adaptive) change({adaptive:true}); };
    $('#liveFocus').onclick = () => change({focus:!state.live.focus});
    $('#focusCompare').onclick = () => VoiceLab.open('focus');
    $('#liveDistance').onclick = () => change({distance:!state.live.distance});
    $('#compareProfiles').onclick = () => VoiceLab.open(true);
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
    scheduleHealth();
    if (!prior?.active && !next.active && !next.mutePending && JSON.stringify(prior) === JSON.stringify(next)) return;
    if (prior?.pulse?.link !== next.pulse?.link) renderMonitor();
    updateStrip(next);
    confirmMute();
    CablePreview.sync(state);
    if (!prior || prior.active !== next.active || prior.protected !== next.protected || prior.adaptive !== next.adaptive || prior.distance !== next.distance || prior.focus !== next.focus) syncAll();
    else if (prior.running !== next.running || prior.pending !== next.pending || prior.mutePending !== next.mutePending ||
        prior.status?.muted !== next.status?.muted || (prior.reconnectSec == null) !== (next.reconnectSec == null) ||
        (prior.pulse?.link === 'muted') !== (next.pulse?.link === 'muted') || (prior.pulse?.link === 'stale') !== (next.pulse?.link === 'stale') ||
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
    $('#liveTelemetry').hidden = !(l.active && l.running && t) || l.pulse?.link==='stale';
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
      ['Resampler clips', number(t.resampleClips), t.resampleClips > 0],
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
      ['Rate correction', number(t.driftPpm, ' ppm')],
      ['Overruns', number(t.overruns), t.overruns > 0],
      ['Empty device buffer', number(t.renderStarves), t.renderStarves > 0],
      ['Missing frames', number(t.missingFrames)],
      ['Invalid frames', number(t.invalidFrames), t.invalidFrames > 0],
      ['Possible clicks', number(t.clicks)],
      ['Late writes', number(t.late)],
      ['Low buffer events', number(t.lowPadding)],
      ['Longest write gap',ms(t.maxWriteGapMs)],
      ['Extra render buffer', ms(t.renderReserveMs)],
      ['Resyncs', number(t.resyncs)],
      ['Recoveries', number(l.recoveries)],
      ['Smart gate', l.smartGate || l.adaptive ? db(t.gateDb) : 'Off'],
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

  const eventNames = {
    clicks:'Possible clicks', deviceLost:'Device disconnected', workerLost:'Audio engine interrupted', clockLost:'Audio clock interrupted',
    micGlitches:'Mic gaps', underruns:'Buffer underruns', overruns:'Buffer overruns',
    overBudget:'Blocks over 10 ms', dropouts:'Short silences', repeats:'Possible repeats',
    crackles:'Possible crackles', clipRuns:'Clip bursts', invalidFrames:'Invalid input samples',
    dspInvalid:'Invalid DSP samples', dspClipped:'DSP clips', clippedFrames:'Full-scale frames',
    resampleClips:'Resampler clips'
  };

  const describe = counts => Object.keys(eventNames)
    .filter(key => Number.isSafeInteger(counts[key]) && counts[key] > 0)
    .map(key => eventNames[key] + (counts[key] > 1 ? ' × '+counts[key] : '')).join(' · ');

  async function copySession() {
    const l = state.live, t = l.active ? l.status : l.lastSession;
    if (!t?.blocks) return;
    // Only diagnostic numbers and recognized event codes may leave the panel.
    const events = (t.events || []).filter(e => /^\d{2}:\d{2}:\d{2}$/.test(e.time));
    const g=l.game||{};
    const lines = [
      'Mic Control / Rust Live / '+(l.active ? 'Current' : 'Last')+' session',
      number(t.elapsedSec,' s',1)+' · '+number(t.blocks)+' blocks · '+number(l.recoveries)+' restart attempts',
      'DSP delay '+ms(t.latencyMs)+' · worst block '+number(t.maxMs,' ms',2)+' · over 10 ms '+number(t.overBudget),
      'Mic gaps '+number(t.micGlitches)+' · underruns '+number(t.underruns)+' · overruns '+number(t.overruns)+' · late writes '+number(t.late),
      'Repeats '+number(t.repeats)+' · short silences '+number(t.dropouts)+' · crackles '+number(t.crackles)+' · clip bursts '+number(t.clipRuns),
      'DSP clips '+number(t.dspClipped)+' · full-scale frames '+number(t.clippedFrames)+' · resampler clips '+number(t.resampleClips),
      'Low buffer events '+number(t.lowPadding)+' / longest write gap '+ms(t.maxWriteGapMs),
      'Invalid input '+number(t.invalidFrames)+' · invalid DSP '+number(t.dspInvalid),
      'Signal warnings are estimates before Discord.',
      ...(g.blocks ? [
        'Game check · '+number(g.seconds)+' s · '+number(g.blocks)+' blocks · interruptions '+number(g.interruptions)+' · late writes '+number(g.late),
        'Peak audio CPU '+number(g.peakCpuPct,'%',1)+' · max DSP + queues '+ms(g.maxPathMs),
        'Cable writes (frames) '+number(g.cableFrames)+' · signal packets '+number(g.signalPackets),
        describe(g) || 'No counted game warnings'
      ]:[]),
      ...events.map(e => e.time+'  '+describe(e.counts))
    ];
    try {
      await navigator.clipboard.writeText(lines.join('\n'));
      toast('Session report copied without recordings or device names.');
    } catch { toast('Allow clipboard access to copy the report.'); }
  }

  function historyRows(events = []) {
    const rows = $('#signalRows'), panel = $('#signalHistory');
    panel.hidden = !events.length;
    const key = JSON.stringify(events);
    if (key === rows.dataset.events) return;
    rows.dataset.events = key;
    rows.replaceChildren(...events.map(({time,counts}) => {
      const item = document.createElement('li');
      const clock = document.createElement('time');
      clock.textContent = time;
      const detail = document.createElement('span');
      detail.textContent = describe(counts);
      item.append(clock,detail);
      return item;
    }));
  }

  function session(l) {
    const t = l.active ? l.status : l.lastSession;
    $('#perfSession').hidden = !t?.blocks;
    historyRows(t?.events);
    if (!t?.blocks) return;
    const seconds = Math.floor(t.elapsedSec || 0);
    set($('#perfTitle'), l.active ? 'Signal check' : 'Last session');
    set($('#perfTime'), Math.floor(seconds/60)+' min '+seconds%60+' s · '+t.blocks.toLocaleString()+' blocks');
    const gaps = (t.micGlitches || 0) + (t.underruns || 0) + (t.overruns || 0);
    const faults = (t.invalidFrames||0) + (t.dspInvalid||0);
    const clips = Math.max(t.dspClipped||0,t.clippedFrames||0,t.clipRuns||0,t.resampleClips||0);
    measures('#perfEvents', [
      ['Stream gaps', number(gaps), gaps],
      ['Short silences', number(t.dropouts), t.dropouts],
      ['Repeated audio', number(t.repeats), t.repeats],
      ['Crackle bursts', number(t.crackles), t.crackles],
      ['Clip bursts', number(t.clipRuns), t.clipRuns]
    ]);
    const tips = [];
    if (t.clicks) tips.push('Possible clicks detected. Check recent events.');
    if (t.micGlitches) tips.push('Mic packets were missed. Check your USB connection.');
    if (t.underruns || t.overruns) tips.push('The buffer lost audio. Run Test device timing after stopping Rust Live.');
    if (t.overBudget) tips.push(t.overBudget+' blocks took over 10 ms. Check CPU load.');
    if (faults) tips.push(faults+' invalid samples. Check the mic and effects.');
    if (l.recoveries) tips.push('Engine restart attempts • '+l.recoveries+'.');
    if (l.error && !l.running) tips.push('The stream was interrupted. See the status above.');
    if (clips) tips.push('Full-scale samples detected. Check the input gain and limiter.');
    if (t.repeats || t.dropouts || t.crackles) tips.push('Possible voice artifacts. Check a cable recording before retuning.');
    const warning = tips.length > 0;
    if (!warning) tips.push('No gaps or signal warnings detected.');
    if (t.late) tips.push('Late writes • '+t.late+'. A late write can be covered by the buffer.');
    if (t.repeats || t.dropouts || t.crackles) tips.push('Signal warnings are estimates before Discord.');
    set($('#perfHint'),tips.join(' '));
    $('#perfHint').classList.toggle('live-alert',warning);
  }

  function renderCheck(l) {
    const c=l.check || {};
    const locked = l.active ? 'Stop Rust Live before running a performance test.' :
      dirty() ? 'Apply or revert your edits first.' :
      state.monitor?.on || state.bypass || state.voiceMeasuring ? 'Finish monitoring, bypass or recording first.' : '';
    $('#perfSoak').disabled = $('#perfExtended').disabled = $('#perfLoad').disabled = $('#perfDevices').disabled = $('#perfCompare').disabled = !!(testing || c.busy || locked || !l.available);
    $('#perfCancel').hidden = !c.busy;
    $('#perfCancel').disabled = testing;
    const busy = c.kind==='soak'?'30-minute stress test':c.kind==='extended'?'Two-minute stress test':c.kind==='devices'?'Device timing test':c.kind==='load'?'Stress test':'Renderer comparison';
    const progress = c.kind==='soak' && c.busy ?
      busy+' · '+Math.floor((c.seconds||0)/60)+':'+String((c.seconds||0)%60).padStart(2,'0')+' / 30:00' : '';
    const message = testError || c.error || progress || (c.busy ? busy+' running · '+(c.seconds||0)+' s' :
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
    if(c.kind==='soak'){
      const b=v.loaded;
      cells(columns,['Continuous test','Under load'],'th');
      row('Audio CPU · one core',number(b.audioCpuPct,'%',1));
      row('99th percentile',number(b.p99Ms,' ms',2));
      row('Worst block',number(b.maxMs,' ms',2));
      row('Deadlines missed',b.missedDeadlines+' / '+b.blocks);
      row('Slow starts, work within 10 ms',number(b.schedulingMisses));
      row('Processing over 10 ms',number(b.overBudget));
      row('Possible dropouts',number(b.dropouts));
      row('Repeat / crackle warnings',number(b.repeats)+' / '+number(b.crackles));
      row('Clipped / invalid samples',number(b.clipped)+' / '+number(b.invalid));
      set($('#perfNote'),v.loadWorkers+' load threads. Generated audio, no devices. Late scheduling can miss a deadline even when processing fits the block. The live buffer can absorb short delays.');
    } else if(c.kind==='devices'){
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
      row('Low buffer events',number(x.lowPadding),number(y.lowPadding));
      row('Longest write gap',ms(x.maxWriteGapMs),ms(y.maxWriteGapMs));
      row('Final queue',ms(x.transferMs),ms(y.transferMs));
      set($('#perfNote'),v.loadWorkers+' load threads. The test sent silence. Final queue estimates include the Windows playback buffer. Discord, the network and gameplay are outside this test.');
    } else if(c.kind==='load'||c.kind==='extended'){
      const a=v.baseline,b=v.loaded;
      cells(columns,['Audio thread','Baseline','Under load'],'th');
      row('CPU · one core',number(a.audioCpuPct,'%',1),number(b.audioCpuPct,'%',1));
      row('99th percentile',number(a.p99Ms,' ms',2),number(b.p99Ms,' ms',2));
      row('Worst block',number(a.maxMs,' ms',2),number(b.maxMs,' ms',2));
      row('Deadlines missed',a.missedDeadlines+' / '+a.blocks,b.missedDeadlines+' / '+b.blocks);
      row('Slow starts, work within 10 ms',number(a.schedulingMisses),number(b.schedulingMisses));
      row('Processing over 10 ms',number(a.overBudget),number(b.overBudget));
      row('Worst start delay',ms(a.worstStartMs),ms(b.worstStartMs));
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
      attached ? 'Disconnect the mic in Settings before starting the cable.' :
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
    const apo = micConnected();
    const sound = l.protected ? state.applied : cur;
    const raw = !sound.enabled || bypass || state.voiceMeasuring;
    const focusActive=l.adaptive && l.focus && sound.denoise?.model==='rnnoise' && sound.denoise?.on && !raw && !l.error && !pending;
    const engine = active ? (focusActive ? 'Rust Live \u00b7 Neural Focus' : l.adaptive ? 'Rust Live \u00b7 Adaptive' : 'Rust Live') : apo ? 'Equalizer APO' : state.apo.detached ? 'Disconnected' : 'Check setup';
    const detail = active && (!l.running || l.pulse?.link==='stale') ? ' · '+s.label : active && l.mutePending ? ' · '+s.label :
      (active || apo) ? cur.mute ? ' · Muted' : raw ? ' · Bypassed' : '' : '';
    set($('#liveOutput'), engine + detail);
    set($('#liveDestination'), !dev ? 'Check microphone' : active ?
      (l.running && l.pulse?.link!=='stale' ? 'CABLE Output' : 'Wait for Rust Live') : dev.name);
    set($('#liveRail'), active ?
      'Rust Live sends to CABLE Input. Cable mute silences this voice feed only. Apps using your physical mic still hear it. Quit stops the feed.' :
      apo ? 'Choose your microphone in Discord. Closing the window keeps your saved effects on this input.' :
      state.apo.detached ? 'Reconnect to restore effects directly on your mic. Start cable only if you want to use CABLE Output instead.' :
      'Check the microphone and Equalizer APO connection before relying on effects or mute.');
    $('#liveProtect').disabled = !!lock;
    $('#liveProtect').setAttribute('aria-checked', String(!!l.protected));
    set($('#liveProtectHelp'), lock || (l.protected ?
      'Edits wait for Apply. Mute stays immediate. A/B and Auto level are paused.' :
      'Hold edits until Apply and pause automatic reloads on either engine.'));
    const profileLock = lock || (!l.available ? 'Rust Live is unavailable.' :
      active && l.protected ? 'Turn off protected mode to switch profiles while live.' : '');
    $('#focusRow').hidden = !l.adaptive || cur.denoise?.model==='df3';
    const focusReady = cur.enabled && cur.denoise?.on;
    $('#liveFocus').disabled = !!profileLock || (!focusReady && !l.focus);
    $('#focusCompare').disabled = pending || !focusReady || !l.available;
    $('#liveFocus').setAttribute('aria-checked', String(!!l.focus));
    set($('#focusHint'), profileLock || (!focusReady ?
      (l.focus?'Paused. ':'')+'Enable effects and RNNoise on the Mic page to use Neural Focus.' :
      'Reduces leftover background noise and helps quiet speech. Compare it on your voice before using it in a call.'));
    $('#distanceRow').hidden = !l.adaptive;
    $('#liveDistance').disabled = !!profileLock || !cur.enabled || !cur.comp?.on;
    $('#liveDistance').setAttribute('aria-checked', String(!!l.distance));
    set($('#distanceHint'), profileLock || (!cur.enabled || !cur.comp?.on ? 'Enable effects and Compressor to use distance assist.' :
      'Speak normally at first. Sustained level changes are corrected by up to 4.5 dB. Long pauses reset the reference.'));
    $('#profileStandard').disabled = $('#profileAdaptive').disabled = !!profileLock;
    $('#profileStandard').setAttribute('aria-pressed', String(!l.adaptive));
    $('#profileAdaptive').setAttribute('aria-pressed', String(!!l.adaptive));
    $('#compareProfiles').disabled = !l.available || pending || !cur.enabled;
    set($('#profileHint'), profileLock || (!cur.enabled ? 'Enable effects on the Mic page to hear and compare profiles.' :
      l.adaptive ? 'Adaptive softens clicks and breaths, follows room noise and balances speech. Your preset stays intact.' :
      'Standard uses your existing chain. Try Adaptive for quiet words, loud callouts and softer breaths.') +
      (!active && l.available ? ' Applies only in Rust Live.' : ''));
    $('#liveSmartGate').disabled = !!gateLock || !l.available || !!l.adaptive;
    $('#liveSmartGate').setAttribute('aria-checked', String(!!(l.smartGate || l.adaptive)));
    const gateOn = cur.enabled && cur.gate?.on;
    set($('#liveGateHelp'), l.adaptive ?
      (gateOn ? 'Included in Adaptive. Standard restores your gate preference.' : 'Enable effects and Noise gate on the Mic page to use Smart gate.') :
      gateLock || (l.smartGate && !gateOn ?
      'Enable effects and Noise gate on the Mic page to use this.' :
      cur.denoise?.on && cur.denoise.model==='df3' ?
      'Use DeepFilterNet3 to follow quiet words and reduce isolated taps. Noise gate sets the highest opening threshold.' :
      'Adapt the noise gate to your room in Rust Live. Requires Noise gate on.'));
    linkPanel(l);
    gamePanel(l);
    telemetry(l);
    session(l);
    renderCheck(l);
  }

  function render() {
    const l = state.live;
    scheduleHealth();
    const options = $('#cableOptions');
    options.hidden = $('#liveBtn').hidden = !l;
    if (l?.active) options.open = true;
    options.querySelector('summary').hidden = !!l?.active;
    if (!l) return;
    confirmMute();
    const active = !!l.active;
    document.body.classList.toggle('live-protected', !!l.protected);
    syncProp($('#stStopLive'), 'hidden', !active);
    if (!active) $('#liveBtn').classList.toggle('running', false);
    $('#deviceSel').disabled = $('#stGuitar').disabled = active;
    $('#gOnTg').disabled = active || (cur.route !== 'guitar' && currentDevice()?.channels === 1);
    $('#restoreBtn').disabled = active || !!l.protected;
    $('#autoLevelBtn').disabled = active || !!l.protected;
    for (const el of $$('[data-act="hook"]')) el.disabled = active;
    syncProp($('#meterBtn'), 'title', active ? 'Measure the physical mic before Rust Live.' : 'Start or stop the live microphone meter');
    syncProp($('#stTest'), 'title', active ? 'Record the physical mic before Rust Live. Use Discord’s Mic Test for the cable.'
      : 'Record 5 seconds and play them back');
    if (!recorder && player.paused && !$('#stTest').disabled) set($('#stTest span'), active || state.apo?.detached ? 'Raw test' : 'Test');
    syncProp($('#latChip'), 'title', active ? 'Estimated local delay includes DSP, partial block and queued frames. Microphone hardware and Discord add delay.'
      : 'Estimated delay reported by active plugins. Device and wireless delays are additional.');
    if (active) updateStrip(l);
    else syncProp($('#stLive'), 'title', 'Open microphone settings');
    if (page === 'settings') renderPanel();
  }

  return Object.freeze({init, open, render, status, delay, onPing});
})();
