// The studio surface shares the app's preview, undo and mute paths. It never opens a second audio device.
const Studio = (() => {
  const colors = ['#61dfbf','#71b6ff','#bf9bff','#ff94ac','#ffc377'];
  const labels = ['Bass','Low mids','Presence','Sibilance','Air'];
  const sections = {eqPanel:'EQ', inputPanel:'Input', cleanupPanel:'Cleanup', dynamicsPanel:'Dynamics', tonePanel:'Tone', effectsPanel:'Effects'};
  const fragments = new Map();
  const memory = new Map();
  let preferredSnapshot;
  let tuner, ownsMeter = false, selected = 'bass', expanded = false, observer;
  const svg = (path,size = 16) => `<svg width="${size}" height="${size}" viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"><path d="${path}"/></svg>`;
  function placeLibrary() {
    const wide = matchMedia('(min-width:1101px)').matches;
    for (const [name, {el, parent}] of fragments) {
      const dest = wide ? $('#railLibrary') : parent;
      if (el.parentElement !== dest) dest.prepend(el);
      el.hidden = wide && page !== name;
    }
    $('#railLibrary').hidden = !wide || !fragments.has(page);
    revealPreset();
  }
  function revealPreset() {
    const rail = $('#railLibrary');
    if (rail.hidden) return;
    requestAnimationFrame(() => {
      if (rail.hidden) return;
      const item = $('.presets:not([hidden]) .pitem[aria-pressed=true]', rail);
      if (!item || rail.querySelector('.rename')) return;
      const view = rail.getBoundingClientRect(), rect = item.getBoundingClientRect();
      if (rect.top < view.top) rail.scrollTop += rect.top - view.top - 10;
      else {
          const save = $('.presets:not([hidden]) .save-row',rail);
          const bottom = Math.min(view.bottom, save?.getBoundingClientRect().top ?? view.bottom);
          if (rect.bottom > bottom) rail.scrollTop += rect.bottom - bottom + 5;
        }
    });
  }
  function showPage(name) {
    placeLibrary();
    tuner?.setVisible(name === 'guitar' && !document.hidden);
    if (name !== 'mic' && expanded) expand(false);
    $('#deskDeviceArrow').hidden = $('#deviceQuick').hidden = !['mic','guitar','home'].includes(name);
    if (name === 'mic') requestAnimationFrame(() => { if (cur) draw(); });
  }
  function jump(id) {
    if (page !== 'mic') go('mic');
    if (expanded && id !== 'eqPanel') expand(false);
    const el = document.getElementById(id);
    if (!el) return;
    $('#scroll').scrollTo({top: $('#scroll').scrollTop + el.getBoundingClientRect().top - $('#scroll').getBoundingClientRect().top - 6});
    const heading = $('h2', el);
    heading.tabIndex = -1;
    heading.focus({preventScroll:true});
    if (!matchMedia('(prefers-reduced-motion:reduce)').matches) el.animate(
      [{outline:'1px solid #9ea9ff'}, {outline:'1px solid transparent'}], {duration:650});
  }
  function expand(on) {
    expanded = on;
    $('#micGrid').classList.toggle('expanded', on);
    $('#expandEq').setAttribute('aria-pressed', String(on));
    $('#expandEq span').textContent = on ? 'Collapse' : 'Expand';
    $('#expandEq').title = on ? 'Return to the compact view' : 'Expand the equalizer';
    if (on) $('#scroll').scrollTop = 0;
    requestAnimationFrame(draw);
  }
  // Slots are deliberately scoped to this open window and contain no recording or device settings.
  function snapshot(letter, write) {
    if (!cur || actionBusy || $('.modal') || page !== 'mic') return;
    preferredSnapshot = letter;
    if (write || !memory.has(letter)) {
      memory.set(letter, {sound:clone(cur),key:toneKey(cur)});
      refresh();
      toast(`Snapshot ${letter} captured for this session.`);
      return;
    }
    if (memory.get(letter).key === toneKey(cur) && !bypass) { refresh(); return; }
    const kept = memory.get(letter).sound;
    cur = {...clone(kept), route:cur.route, mute:cur.mute, guitar:cur.guitar, enabled:cur.enabled};
    changed();
    toast(state.live?.protected ? `Snapshot ${letter} loaded as a draft.` : `Previewing ${letter}. Apply to keep this sound.`);
  }
  function buildSnapshots() {
    for (const letter of ['A','B']) {
      const group = $('#snap' + letter);
      group.innerHTML = `<button class="recall">${letter}</button><button class="replace" aria-label="Replace snapshot ${letter}" title="Replace ${letter} with the current mic sound (Alt+Shift+${letter})">${svg('M4 10a6 6 0 1 1 2 4.5M4 5v5h5',13)}</button>`;
      $('.recall', group).onclick = () => snapshot(letter, false);
      $('.replace', group).onclick = () => snapshot(letter, true);
    }
  }
  function selectBand(key) {
    if (!BANDS[key]) return;
    selected = key;
    $$('.band-cell').forEach(el => {
      const on = el.dataset.key === key;
      el.classList.toggle('selected', on);
      $('button', el).setAttribute('aria-pressed', String(on));
    });
    for (const panel of $$('#eqFine [data-band]')) panel.hidden = panel.dataset.band !== key;
    updateHint(); draw();
  }
  function updateHint() {
    if (!cur) return;
    const b = cur[selected], i = Object.keys(BANDS).indexOf(selected);
    const txt = bypass || !cur.enabled ? 'EQ bypassed' : `${labels[i]}   ·   ${fmtHz(b.freq)}   ·   ${fmtDb(b.gain)}   ·   Q ${b.q.toFixed(2)}`;
    if ($('#eqHint').textContent !== txt) $('#eqHint').textContent = txt;
  }
  function buildBands() {
    const target = $('#eqFaders');
    Object.entries(BANDS).forEach(([key, b], i) => {
      const cell = document.createElement('div');
      cell.className = 'band-cell';
      cell.dataset.key = key;
      cell.style.setProperty('--band', colors[i]);
      cell.innerHTML = `<button aria-pressed="${key===selected}" title="Select ${labels[i]} and adjust its gain"><i></i>${labels[i]}</button>
        <output></output><span></span><input type="range" aria-label="${labels[i]} gain" min="${b.gain[0]}" max="${b.gain[1]}" step="0.5">`;
      if (key === selected) cell.classList.add('selected');
      target.appendChild(cell);
      const slider = $('input', cell), value = $('output', cell), freq = $('span',cell);
      const update = () => {
        const s = cur[key];
        if (cell.dataset.value === s.freq + '/' + s.gain) return;
        cell.dataset.value = s.freq + '/' + s.gain;
        slider.value = s.gain;
        slider.setAttribute('aria-valuetext',fmtDb(s.gain));
        value.textContent = fmtDb(s.gain);
        freq.textContent = fmtHz(s.freq);
        const fraction = x => ((x-b.gain[0])/(b.gain[1]-b.gain[0])*100) + '%';
        slider.style.setProperty('--pos',fraction(s.gain));
        slider.style.setProperty('--mid',fraction(0));
      };
      $('button',cell).onclick = () => {
        selectBand(key);
        const target = document.body.classList.contains('fine') ? $('#eqFine [data-band="'+key+'"] input') : slider;
        target?.focus();
      };
      slider.addEventListener('keydown',e=>{
        if (e.key==='Enter' && document.body.classList.contains('fine')) {
          e.preventDefault(); $('#eqFine [data-band="'+key+'"] input')?.focus();
        }
      });
      slider.onfocus = () => selectBand(key);
      slider.onpointerdown = () => { newGesture(); selectBand(key); };
      slider.oninput = () => { cur[key].gain = +slider.value; changed(slider); };
      slider.ondblclick = () => { cur[key].gain=0; changed(); };
      addSync(update);
    });
  }
  function decorateDials() {
    for (const id of ['boostDial','gBoostDial']) {
      const el = $('#' + id + ' svg');
      let marks = '';
      for (let i = 0; i <= 72; i++) {
        const a = 225 + 270 * i / 72;
        marks += `<path transform="rotate(${a} 110 110)" d="M110 20v${i%6 ? 4 : 9}" stroke="${i%6 ? '#39404c' : '#8692a1'}" stroke-width="${i%6 ? 1 : 1.8}"/>`;
      }
      el.insertAdjacentHTML('afterbegin',`<defs><linearGradient id="${id}Bevel" x2="0" y2="1"><stop stop-color="#38383b"/><stop offset="1" stop-color="#202023"/></linearGradient></defs>
        <circle cx="110" cy="110" r="75" fill="url(#${id}Bevel)" stroke="#0b0c10" stroke-width="3"/>${marks}`);
    }
  }
  function refresh() {
    if (!cur) return;
    const dev = currentDevice();
    const description = dev ? `${dev.adapter.replace(' USB Audio','')}  ·  ${dev.name}` : 'Choose input';
    const link = $('#deviceQuick span');
    if (link.textContent !== description) link.textContent = description;
    const label=dev?.channels===1 ? 'Mono input' : cur.route==='guitar' ? 'Mic on 1  /  Guitar on 2' : 'Input routing';
    $('#routeSeg').hidden=cur.route==='guitar';
    const heading=$('.routing-copy b');
    if (heading.textContent!==label) heading.textContent=label;
    $('#inputPanel').title = '';
    $('#routeSeg').title = $('#routeHint').textContent;
    $('#autoLevelBtn').title = $('#levelInfo').textContent;
    tuner?.setGuitar?.(cur.route === 'guitar', cur.guitar.mute);
    const key = memory.size ? toneKey(cur) : '';
    const match = [preferredSnapshot, 'A', 'B'].find(id => memory.get(id)?.key === key);
    for (const letter of ['A','B']) {
      const group = $('#snap' + letter), saved = memory.get(letter), btn = $('.recall', group);
      const label = (saved ? 'Recall' : 'Capture') + ' snapshot ' + letter;
      const sig = label + (letter === match);
      if (group.dataset.sig === sig) continue;
      group.dataset.sig = sig;
      btn.title = label + ' (Alt+' + letter + ')';
      btn.setAttribute('aria-label', label);
      btn.setAttribute('aria-pressed', String(letter === match));
      btn.innerHTML = (saved ? '' : svg('M4 10h12M10 4v12',13)) + letter;
      $('.replace', group).hidden = !saved;
    }
    updateHint();
  }
  // Preserve the earlier input calibration with the sound. Neither recipe
  // carries routing, mute or instrument changes into the active session.
  const recipeLists = new WeakMap();
  function voicePresets(list) {
    if (!list) return [];
    if (recipeLists.has(list)) return recipeLists.get(list);
    const template = list.find(p => p.builtin && p.name==='Podcast Deep');
    if (!template) return list;
    const recipes = [...list];
    for (const [name, suppress] of [['Studio Classic',true],['Classic · No AI',false]]) {
      if (list.some(p=>p.name===name)) continue;
      const settings = clone(template.settings);
      settings.gain = 4;
      settings.gate.thresh = -39;
      settings.bass.gain = 7;
      settings.comp.thresh = -26;
      settings.comp.makeup = 7;
      settings.deesser.thresh = -32;
      settings.denoise.on = suppress;
      settings.denoise.model = "rnnoise";
      recipes.push({name,builtin:true,fixedLevel:true,settings,
        hint:'Classic voice · +4 dB gain · −39 dB gate · ' + (suppress?'light noise suppression':'noise suppression off')});
    }
    recipeLists.set(list,recipes);
    return recipes;
  }

  // One source, two parallel encoders. Neither track is connected to a speaker.
  // Release the temporary stream before offering playback on the chosen sink.
  function voiceCheck() {
    if (!state || actionBusy || $('.modal')) return;
    if (recorder || micOpening || !player.paused || $('#stTest').disabled) return toast('Finish your mic test first.');
    const prior=document.activeElement;
    const modal=document.createElement('div');
    modal.className='modal voice-check';
    modal.innerHTML=`<div class="modal-panel" role="dialog" aria-modal="true" aria-labelledby="checkTitle">
      <div class="check-head"><h3 id="checkTitle">Voice check</h3><button class="btn" data-vc="close">Close</button></div>
      <p class="desc">Compare the same six seconds of speech. Use headphones and turn off direct monitoring on your interface.</p>
      <div class="check-device"></div>
      <div class="check-level" hidden></div>
      <div class="check-capture"><button data-vc="record" class="btn white">Record 6 seconds</button>
        <span role="status">Stays in memory until you close this panel.</span></div>
      <div class="check-progress"><i></i></div>
      <div class="check-results" hidden aria-live="polite">
        <canvas width="900" height="92" aria-label="Local microphone waveform"></canvas>
        <div><span>Mic peak<b data-vc="peak"></b></span><span>Clipped samples<b data-vc="clipped"></b></span><span>Duration<b data-vc="duration"></b></span></div>
        <p class="desc" data-vc="note"></p>
      </div>
      <div class="check-players">
        <button data-vc="pcm" disabled><strong>Local mic</strong><small>Windows input · mono PCM</small></button>
        <button data-vc="opus" disabled><strong>Voice chat</strong><small>Mono Opus · 32 kbps target</small></button>
      </div>
      <p class="desc">Voice chat simulates compression only. It cannot reproduce Discord filters, network dropouts or another listener’s setup.</p>
      <div class="check-guide"><b>Listen in Discord</b><p class="desc">Settings → Voice &amp; Video → Mic Test → Let’s Check. Select the same input. Try Krisp off first if Mic Control already removes noise.</p></div>
    </div>`;
    const find=s=>$(s,modal), button=find('[data-vc=record]'), status=find('[role=status]');
    const playback=$$('.check-players button',modal), progress=find('.check-progress i');
    const dev=currentDevice(), level=state.level;
    const profile=$('#micBuiltins [aria-pressed=true], #micCustom [aria-pressed=true]')?.textContent;
    const dry=bypass || !cur.enabled || !micConnected();
    find('.check-device').textContent=[dev?.adapter,dev?.name,state.live?.active?'Raw Windows mic · before Rust Live':!micConnected()?'Processing unavailable':cur.mute?'Mic muted':dry?'Processing off':profile||'Custom sound'].filter(Boolean).join('  ·  ');
    if (level && !dry) {
      const info=find('.check-level');
      info.hidden=false;
      const near=cur.gate.on && level.speech+cur.gain<cur.gate.thresh+4;
      const line=`Last Auto level · ${level.when.slice(0,10)}\nVoice ${fmtDb(level.speech)}FS before effects. Suggested ${fmtDb(level.gain)}. Current gain ${fmtDb(cur.gain)}.`;
      info.textContent=line+(near?'\nIf your distance and interface gain are unchanged, the gate may cut quiet words. Test with Noise gate off.':'');
      info.classList.toggle('caution',near);
    }
    let closed=false, session=null, audio=null, playId=0;
    const clips=new Map(), report=find('.check-results');
    let generation=0;
    const signature=s=>JSON.stringify([s.deviceId, !!s.bypass, !!s.monitor?.on, !!s.live?.active, !!s.apo?.detached,
      !!s.apo?.smartGate, !!s.apo?.error, !!s.apo?.hooked, s.current?.route, !!s.current?.mute, !!s.current?.enabled]);
    async function analyze(run) {
      const pcm=await ctx.decodeAudioData(await run.pcm.arrayBuffer());
      if (closed || run.id!==generation) return;
      const x=pcm.getChannelData(0), canvas=find('canvas'), c=canvas.getContext('2d');
      const w=canvas.width, h=canvas.height, bins=new Float32Array(w);
      let peak=0, clips=0, zeros=0, gaps=0, started=false;
      for (let i=0;i<x.length;i++) {
        const a=Math.abs(x[i]), bin=Math.floor(i*w/x.length);
        bins[bin]=Math.max(bins[bin],a);
        peak=Math.max(peak,a);
        if (a>=1) ++clips;
        if (a===0) { ++zeros; continue; }
        if (started && zeros>=pcm.sampleRate*.02) ++gaps;
        if (a>.001) started=true;
        zeros=0;
      }
      c.clearRect(0,0,w,h);
      c.fillStyle='#40505f';c.fillRect(0,h/2,w,1);
      const scale=(h-4)/Math.max(peak,.001);
      for (let i=0;i<w;i++) {
        const height=bins[i]*scale;
        c.fillStyle=bins[i]>=1?'#ff8585':'#73dec1';
        c.fillRect(i,(h-height)/2,1,height);
      }
      find('[data-vc=peak]').textContent=peak>1e-6?(20*Math.log10(peak)).toFixed(1)+' dBFS':'Silent';
      find('[data-vc=clipped]').textContent=String(clips);
      find('[data-vc=duration]').textContent=pcm.duration.toFixed(2)+' s';
      const notes=[];
      if (peak<.001) notes.push('Very little signal. Check mute and input gain.');
      if (clips) notes.push('Full scale reached. Try less gain.');
      if (gaps) notes.push('Digital silence of 20 ms or longer inside the take. The gate can also cause this.');
      if (pcm.duration<run.duration-.25) notes.push('The recording ended up short. Listen for interruptions.');
      find('[data-vc=note]').textContent=notes.join(' ') || 'Local Windows input. Waveform scaled to the loudest peak.';
      report.hidden=false;
    }
    const say=text=>{ status.textContent=text; };
    function stopAudio() {
      ++playId;
      if (audio) {
        audio.onended=audio.onerror=null;
        audio.pause(); audio.removeAttribute('src'); audio.load(); audio=null;
      }
      for (const b of playback) b.setAttribute('aria-pressed','false');
    }
    function discard() {
      ++generation;
      report.hidden=true;
      const graph=find('canvas');
      graph.getContext('2d').clearRect(0,0,graph.width,graph.height);
      stopAudio();
      for (const url of clips.values()) URL.revokeObjectURL(url);
      clips.clear();
      for (const b of playback) b.disabled=true;
    }
    function cleanup(run) {
      clearInterval(run.tick); clearTimeout(run.timer); clearTimeout(run.timeout);
      for (const r of run.recorders) {
        r.ondataavailable=r.onstop=r.onerror=null;
        try { if (r.state!=='inactive') r.stop(); } catch {}
      }
      if (run.bus) {
        try { run.source.disconnect(run.bus); } catch {}
        run.bus.stream.getTracks().forEach(track=>track.stop());
      }
      if (session!==run) return;
      session=null;
      if (cancelRecording===run.lost) cancelRecording=null;
      if (!run.keep && run.request===micRequest) releaseMic();
      button.disabled=false; button.classList.remove('red');
      button.textContent='Record 6 seconds'; progress.style.width='0%';
    }
    function abort(run,message) {
      if (session!==run) return;
      cleanup(run);
      discard();
      if (!closed) say(message);
    }
    function end(run) {
      if (session!==run || run.stopping) return;
      if (!run.recorders.length) return abort(run,'Cancelled.');
      run.duration=(performance.now()-run.started)/1000;
      run.stopping=true; clearInterval(run.tick); clearTimeout(run.timer);
      button.disabled=true; say('Preparing both versions…');
      run.timeout=setTimeout(()=>abort(run,'The recording did not finish. Try again.'),2500);
      for (const r of run.recorders) if (r.state==='recording') r.stop();
    }
    async function record() {
      if (session) return end(session);
      if (state.monitor.on) return say('Turn off Monitor in the bottom bar, then try again.');
      if (cur.mute && !state.apo.detached) return say('Your mic is muted. Unmute it when ready.');
      if (!window.MediaRecorder || !['pcm','opus'].every(c=>MediaRecorder.isTypeSupported('audio/webm;codecs='+c))) {
        return say('This browser cannot compare both formats. Use Test or Discord’s Mic Test.');
      }
      discard();
      const run=session={id:generation,keep:!!stream?.active,recorders:[]};
      button.textContent='Cancel'; say('Opening the selected microphone…');
      try {
        await flushPreview();
        if (session!==run) return;
        if (cur.mute && micConnected()) throw Error('Your mic is muted. Unmute it when ready.');
        const before=await api('/api/state');
        if (session!==run) return;
        run.route=signature(before);
        if (before.deviceId!==dev?.id || run.route!==signature(state) || before.monitor?.on)
          throw Error('Mic settings changed. Close Voice check and reopen it.');
        const opening=ensureMic();
        run.request=micRequest;
        const ok=await opening;
        if (session!==run) return;
        if (!ok) throw Error('Check microphone access and the selected input.');
        run.lost=cancelRecording=()=>abort(run,'Microphone disconnected. Please try again.');
        run.source=source;
        const bus=run.bus=ctx.createMediaStreamDestination();
        bus.channelCount=1;
        source.connect(bus);
        for (const codec of ['pcm','opus']) {
          const options={mimeType:'audio/webm;codecs='+codec};
          if (codec==='opus') options.audioBitsPerSecond=32000;
          const r=new MediaRecorder(bus.stream,options), chunks=[];
          run.recorders.push(r);
          r.ondataavailable=e=>{ if (e.data.size) chunks.push(e.data); };
          r.onerror=()=>abort(run,'Recording failed. Try again.');
          r.onstop=async()=>{
            if (session!==run) return;
            if (!run.stopping || !chunks.length || performance.now()-run.started<400) return abort(run,'Record a longer sample.');
            const blob=new Blob(chunks,{type:r.mimeType});
            if (codec==='pcm') run.pcm=blob;
            clips.set(codec,URL.createObjectURL(blob));
            if (clips.size!==2) return;
            // Close our capture before checking the controller or decoding the local take.
            if (!run.keep && run.request===micRequest) releaseMic();
            try {
              const latest=await api('/api/state');
              if (session!==run) return;
              if (signature(latest)!==run.route)
                return abort(run,'Mic settings changed during recording. Reopen Voice check and try again.');
            } catch { return abort(run,'Could not confirm the input. Reconnect and try again.'); }
            cleanup(run);
            for (const b of playback) b.disabled=false;
            say('Listen to both versions at the same volume.');
            try { await analyze(run); }
            catch { if (!closed && run.id===generation) say('Meter unavailable. Both recordings are ready.'); }
          };
        }
        for (const r of run.recorders) r.start();
        run.started=performance.now();
        button.classList.add('red');button.textContent='Stop recording';
        say('Speak normally, then try a quiet phrase.');
        run.tick=setInterval(()=>{progress.style.width=Math.min(100,(performance.now()-run.started)/60)+'%';},60);
        run.timer=setTimeout(()=>end(run),6000);
      } catch(e) { abort(run,e.message); }
    }
    async function listen(b) {
      const playing=b.getAttribute('aria-pressed')==='true';
      stopAudio();
      if (playing) { say('Stopped.'); return; }
      if (state.monitor.on) return say('Turn Monitor off before playback.');
      const id=playId, sink=state.monitor.output, a=audio=new Audio();
      b.setAttribute('aria-pressed','true');
      const done=text=>{ if (id===playId) {stopAudio();say(text);} };
      try {
        await routePlayer(a);
        if (id!==playId || closed) return;
        if (sink!==state.monitor.output) throw Error('Output changed. Check Settings.');
        a.onended=()=>done('Play either version again or record a new take.');
        a.onerror=()=>done('Playback failed. Check your output device.');
        a.src=clips.get(b.dataset.vc);
        say('Playing '+$('strong',b).textContent+'. Click again to stop.');
        await a.play();
      } catch(e) { done(e.message); }
    }
    function close() {
      if (closed) return;
      closed=true;
      if (session) cleanup(session);
      discard();
      window.removeEventListener('pagehide',close);
      document.removeEventListener('visibilitychange',hidden);
      modal.remove(); $('.app').inert=false;
      prior?.focus?.({preventScroll:true});
    }
    function hidden() { if (document.hidden && (session || audio)) close(); }
    button.onclick=record;
    for (const b of playback) b.onclick=()=>listen(b);
    find('[data-vc=close]').onclick=close;
    modal.onclick=e=>{ if (e.target===modal) close(); };
    modal.onkeydown=e=>{
      if (e.key==='Escape') { e.preventDefault(); close(); }
      if (e.key==='Tab') {
        const items=$$('button:enabled',modal);
        if (e.shiftKey && e.target===items[0]) { e.preventDefault(); items.at(-1).focus(); }
        if (!e.shiftKey && e.target===items.at(-1)) { e.preventDefault(); items[0].focus(); }
      }
    };
    window.addEventListener('pagehide',close);
    document.addEventListener('visibilitychange',hidden);
    document.body.appendChild(modal); $('.app').inert=true;
    if (state.monitor.on) say('Turn off Monitor in the bottom bar before recording.');
    button.focus();
  }


  function palette() {
    if (!state || actionBusy || $('.modal')) return;
    $('#pageList:popover-open')?.hidePopover();
    const el = document.createElement('div');
    el.className = 'modal action-finder';
    el.innerHTML = `<div class="modal-panel" role="dialog" aria-label="Find controls" aria-modal="true">
      <div class="search-row">${svg('M14 8.5a5.5 5.5 0 1 1-11 0 5.5 5.5 0 0 1 11 0zm-1 4 5 5',21)}
      <input aria-label="Search controls" placeholder="Find a preset, setting or page…" autocomplete="off" role="combobox" aria-controls="results" aria-expanded="true"><kbd>Esc</kbd></div>
      <div id="results" role="listbox" aria-label="Results"></div>
      <div class="deskCommandFoot"><span>Mic Control</span><span>Navigate</span><kbd>↑</kbd><kbd>↓</kbd><span>Open</span><kbd>↵</kbd></div></div>`;
    let rows, index;
    const previousFocus = document.activeElement, input = $('input', el), list = $('#results',el);
    const close = () => {
      document.removeEventListener('keydown', keydown, true);
      el.remove(); $('.app').inert = false;
      previousFocus?.focus?.({preventScroll:true});
    };
    const commands = [
      ...Object.entries(sections).map(([id,name]) => [name, 'Microphone', () => jump(id)]),
      ...Object.entries({'Noise suppression':'cleanupPanel','Noise gate':'cleanupPanel','Hiss cut':'cleanupPanel','Low cut':'cleanupPanel','Compressor':'dynamicsPanel','Limiter':'dynamicsPanel','De-esser':'dynamicsPanel','Warmth':'tonePanel'}).map(([effect,id])=>[effect, 'Microphone', () => jump(id)]),
      ...Object.keys(BANDS).map((key,i)=>[labels[i], 'EQ band', () => {jump('eqPanel'); $('.band-cell[data-key="'+key+'"] input').focus({preventScroll:true});}]),
      ['Rust Live', 'Audio engine · CABLE Output', LiveEngine.open],
      ['Protected mode', 'Hold edits until Apply', LiveEngine.open],
      ['Voice Lab', 'Calibrate and compare presets', () => {go('mic'); VoiceLab.open();}],
      ['Voice check','Microphone · Opus', () => {go('mic'); voiceCheck();}],
      ['Auto level','Microphone', () => {go('mic'); autoLevel();}],
      ['Voice level history','Microphone', () => VoiceHistory.open()],
      ['Input device and headphones','Settings', () => {go('settings'); $('#deviceSel').focus();}],
      ...(Desk.valid('guitar') ? [['Tune guitar', 'Guitar', () => go('guitar')]] : []),
      ...Object.entries(TITLES).filter(([id])=>Desk.valid(id)).map(([id,name]) => [name, 'Page', () => go(id)]),
      ...['mic','guitar'].filter(Desk.valid).flatMap(kind => {
        const pre = kind === 'mic' ? '#mic' : '#g';
        return $$(pre+'Builtins .pitem, '+pre+'Custom .pitem').map(b => [b.textContent, (kind==='mic'?'Mic':'Guitar')+' preset', () => {if (Desk.valid(kind)) {go(kind); b.click();}}]);
      }),
      ...(Desk.valid('sound') ? state.sound.modes : []).map(m => [m.name, 'Sound mode', () => {
        if (!Desk.valid('sound')) return;
        go('sound'); $('#modeGrid [data-mode="'+CSS.escape(m.id)+'"]')?.click();
      }])
    ];
    function select(idx, scroll=true) {
      index = idx;
      $$('.command',el).forEach((item,i) => item.setAttribute('aria-selected',String(i===idx)));
      if (rows.length) {
        input.setAttribute('aria-activedescendant','cmd'+idx);
        if (scroll) list.children[idx]?.scrollIntoView({block:'nearest'});
      } else input.removeAttribute('aria-activedescendant');
    }
    function run() {
      if (!rows[index]) return;
      const work=rows[index][2]; close(); work();
    }
    const search = () => {
      const parts = input.value.toLowerCase().trim().split(/\s+/);
      rows = commands.filter(([name,kind])=>parts.every(word => (name+' '+kind).toLowerCase().includes(word)));
      list.innerHTML = rows.map(([name,kind],i)=>`<button id="cmd${i}" tabindex="-1" data-index="${i}" role="option" class="command">${Desk.commandIcon(name,kind)}<span>${esc(name)}</span><small>${esc(kind)}</small></button>`).join('') || '<p class="empty">No matches. Try a preset or effect name.</p>';
      select(0);
    };
    function keydown(e) {
      e.stopPropagation();
      if (e.key === 'Escape') { e.preventDefault(); close(); }
      else if (e.key === 'Enter' && !e.isComposing) { e.preventDefault(); run(); }
      else if (e.key === 'Tab' || ['ArrowUp','ArrowDown'].includes(e.key)) {
        e.preventDefault();
        if (rows.length) select((index+(e.key==='ArrowUp'||e.shiftKey?-1:1)+rows.length)%rows.length);
      }
    }
    list.onpointermove = e => {
      const b=e.target.closest('[data-index]');
      if (b && e.pointerType==='mouse' && (e.movementX || e.movementY) && index!==+b.dataset.index) select(+b.dataset.index,false);
    };
    list.onmousedown = e => e.preventDefault();
    list.onclick = e => { const b=e.target.closest('button'); if(b) { index=+b.dataset.index; run(); } };
    el.onclick = e => { if (e.target===el) close(); };
    document.body.appendChild(el); $('.app').inert=true;
    document.addEventListener('keydown',keydown,true);
    input.oninput=search; search(); input.focus();
  }
  function init() {
    for (const el of $$('.presets')) fragments.set(el.closest('[data-page]').dataset.page, {el,parent:el.parentElement});
    matchMedia('(min-width:1101px)').addEventListener('change',placeLibrary);
    const nav = $('#signalPath');
    nav.innerHTML = Object.entries(sections).map(([id,title],i)=>`<button data-target="${id}">${Desk.sectionIcon(i)}${title}</button>`).join('');
    let currentPanel;
    const mark = panel => {
      if (!panel || currentPanel === panel.id) return;
      currentPanel=panel.id;
      for (const b of $$('button',nav)) {
        if (b.dataset.target===currentPanel) b.setAttribute('aria-current','true');
        else b.removeAttribute('aria-current');
      }
    };
    const grid=$('#micGrid');
    for (const event of ['focusin','pointerdown']) grid.addEventListener(event,e => mark(e.target.closest('section[id]')));
    mark($('#eqPanel'));
    nav.onclick = e => { if (e.target.dataset.target) jump(e.target.dataset.target); };
    $('#deviceQuick').onclick = () => go('settings');
    $('#findAction').onclick = palette;
    $('#voiceCheckBtn').onclick = voiceCheck;
    $('#voiceLabBtn').onclick = VoiceLab.open;
    $('#spectrumBtn').onclick = () => $('#meterBtn').click();
    $('#freezeGraph').onclick = () => {
      frozen = !frozen;
      $('#freezeGraph').setAttribute('aria-pressed',String(frozen));
      $('#freezeGraph').textContent = frozen ? 'Resume' : 'Freeze';
      draw();
    };
    $('#clearPeak').onclick = () => {
      if (!meterTap) { $('#meterBtn').click(); return; }
      meterTap.reset(); resetReadout();
    };
    $('#resetEq').onclick = () => { if(!cur) return; for(const key of Object.keys(BANDS)) cur[key].gain=0; changed(); };
    $('#expandEq').onclick = () => expand(!expanded);
    observer = new ResizeObserver(() => { if (cur && page==='mic') draw(); });
    observer.observe($('#curve'));
    buildSnapshots();
    document.addEventListener('keydown', e => {
      if (capturingHotkey || actionBusy || !state || $('.modal') || e.defaultPrevented || e.repeat) return;
      if (e.key==='Escape' && expanded) { expand(false); return; }
      if ((e.ctrlKey || e.metaKey) && !e.altKey && ['k','p'].includes(e.key.toLowerCase())) { e.preventDefault(); palette(); return; }
      if (page==='mic' && e.altKey && !e.ctrlKey && !e.metaKey && ['KeyA','KeyB'].includes(e.code) && !e.target.closest('input, textarea, select, [contenteditable]')) {
        e.preventDefault(); snapshot(e.code.slice(-1),e.shiftKey);
      }
    });
    if (window.GuitarTuner) tuner = GuitarTuner.mount($('#guitarTuner'), {
      async onStart(attach) {
        if (recorder || !player.paused || $('#stTest').disabled) { toast('Finish your mic test first.'); return false; }
        ownsMeter = !stream?.active && !micOpening;
        if (!await ensureMic() || page!=='guitar' || document.hidden) return false;
        return attach(ctx,source);
      },
      onStop() {
        const stop = ownsMeter;
        ownsMeter = false;
        if (stop && !recorder) releaseMic();
      }
    });
    document.addEventListener('visibilitychange', () => {
      tuner?.setVisible(page==='guitar' && !document.hidden);
      if (!document.hidden && state) { ping(); draw(); }
    });
  }
  function stopTuner() { tuner?.stop(true); }
  function resetTuner() { ownsMeter=false; tuner?.stop(); }
  return {init,showPage,jump,revealPreset,refresh,voicePresets,buildBands,selectBand,colors,decorateDials,resetTuner,stopTuner,get selected(){return selected;}};
})();
