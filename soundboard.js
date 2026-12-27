const Soundboard = (() => {
  'use strict';
  const root = document.querySelector('[data-page="soundboard"]');
  const $ = s => root.querySelector(s);
  const esc = s => String(s).replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const flat = {volume:.7,pitch:0,robot:0,echo:0,reverb:0,drive:0,telephone:false};
  const presets={Clean:{},Deep:{pitch:-5},Chipmunk:{pitch:7},Robot:{robot:1,pitch:-2},Radio:{telephone:true,drive:.2},Space:{reverb:.65,echo:.35}};
  let board, selected, busy = false, routing = false, saving, timer, pollBusy = false, pollTimer, waveEditor;
  const padNodes = new Map();
  const pending = new Map();
  let saveFailed = false;
  let mode = 'preview', favoritesOnly = false, query = '', stopping;
  let revision = 0, actions = Promise.resolve(), queued = 0, stopGeneration = 0;
  const prefs = {
    get(key) {try {return localStorage.getItem('sb-' + key) || '';} catch {return '';}},
    set(key,val) {try {localStorage.setItem('sb-' + key,val);} catch {}}
  };
  root.innerHTML = `
    <div class="sb-top"><p class="desc" id="sbActivity" role="status"></p>
      <button class="btn" id="sbDisconnect" hidden>Disconnect chat</button>
      <button class="btn" id="sbImport">+ Add sounds</button><button class="btn sb-panic" id="sbStop" title="Stop all clips. Voice-chat routing and recording stay active.">Stop all <kbd>Esc</kbd></button>
      <input id="sbFile" type="file" accept=".wav,.mp3,.m4a,.aac,.flac,.aiff,.aif,.wma" multiple hidden>
    </div>
    <div id="sbError" class="sb-error" role="alert" hidden></div>
    <div id="sbNotice" class="sb-status" role="status" aria-live="polite"></div>
    <div class="sb-grid">
      <div>
        <section class="card sb-library" id="sbDrop"><div class="card-head"><div><h2>Your soundboard</h2><p class="desc">Click a pad to play. Click again to stop.</p></div><span class="sb-live" id="sbCount">0 sounds</span></div>
          <div class="sb-mode" role="group" aria-label="Where pads play"><button class="btn on" id="sbModePreview" aria-pressed="true">Listen here</button><button class="btn" id="sbModeChat" aria-pressed="false">Send to chat</button></div>
          <p class="desc" id="sbModeHint">Only you hear these sounds. Chat setup is below.</p>
          <div class="sb-listen"><label class="sb-toggle"><input type="checkbox" id="sbHearSent">Hear sent sounds</label><label>Hear through<select id="sbPreview"></select></label></div>
          <p class="desc" id="sbListenHint">Hear clips in your headphones while sending them to chat. Your microphone is not played back.</p>
          <div class="sb-toolbar"><input id="sbSearch" type="search" placeholder="Find a sound (/)" aria-label="Find a sound" aria-keyshortcuts="/" title="Press / to search. Enter focuses the first pad. Move between pads with the arrow keys."><button class="btn" id="sbFavorites" aria-pressed="false">★ Favorites</button><button class="btn" id="sbRandom">Random</button></div>
          <div id="sbPads" class="sb-pads"><div class="sb-empty">Loading your clips…</div></div>
          <div class="sb-actions sb-library-footer"><button class="btn" id="sbStarter">+ Reaction pack</button><span class="desc">6 built-in sounds, or drop audio files here.</span></div>
          <label class="sb-toggle"><input type="checkbox" id="sbKeys">Global hotkeys · Ctrl + Alt + 1–9</label><p class="desc">Assign shortcuts in Edit. Global shortcuts always send to chat, even in Listen here mode. Ctrl + Alt + 0 stops all clips. Mic Control can stay in the tray.</p>
        </section>
        <section class="card sb-routing"><h2>Capture what you hear</h2><p class="desc">Records the selected output, including voices, music and game sounds playing there. Maximum 2 minutes.</p>
          <div class="sb-fields"><label>Listen / record from<select id="sbCapture"></select></label></div>
          <div class="sb-actions"><button class="btn" id="sbRecord">● Record audio</button><button class="btn" id="sbDiscard" hidden>Discard capture</button><span class="desc" id="sbRecordTime">Ready to capture</span></div>
        </section>
        <details class="card sb-routing" id="sbSetup"><summary>Voice-chat setup <span id="sbSetupBadge">Output off</span></summary><p class="desc">Choose the cable your game uses. You can send clips alone or add your microphone.</p>
          <div class="sb-fields"><label>Virtual cable playback device<select id="sbOutput"></select></label><label>Microphone from Settings<select id="sbInput" disabled></select></label></div>
          <div class="sb-actions"><label class="sb-toggle"><input type="checkbox" id="sbIncludeMic" aria-describedby="sbMicHint">Include my microphone</label>
            <button class="btn ghost" id="sbMicSettings" hidden>Microphone settings</button></div>
          <p class="desc" id="sbMicHint" style="margin-bottom:14px"></p>
          <div class="sb-actions"><button class="btn white" id="sbRoute">Enable voice-chat output</button><button class="btn" id="sbDevices">Refresh devices</button></div>
          <p class="sb-status" id="sbRouteStatus" role="status">Output is off. Preview is private.</p>
          <p class="desc" style="margin-top:10px">Select the matching virtual recording device as your mic in Discord or your game. For VB-CABLE: send to <b>CABLE Input</b>, select <b>CABLE Output</b> in chat. <a href="https://vb-audio.com/Cable/" target="_blank" rel="noreferrer">Get VB-CABLE</a>.</p>
        </details>
      </div>
      <section class="card sb-editor"><div class="card-head"><div><h2>Clip editor</h2><p class="desc">Trim, loop or add effects. Edits save automatically.</p></div><span class="sb-live" id="sbSaveState" role="status">Saved</span></div>
        <div id="sbSaveRecovery" class="sb-error" hidden>
          <p>The last edit couldn’t be confirmed. Retry it or reload the saved clip.</p>
          <div class="sb-actions"><button class="btn" id="sbRetrySave">Retry save</button><button class="btn" id="sbReloadSaved">Reload saved</button></div>
        </div>
        <div id="sbEditor"><div class="sb-empty"><strong>Select a sound</strong>Import audio or record a phrase to start.</div></div>
      </section>
    </div>`;

  // The live connection notice can wrap at narrow widths or high display scaling.
  // Keep focused controls and the sticky editor below the actual toolbar.
  new ResizeObserver(([entry])=>{
    const height=entry.target.offsetHeight;
    if(height)root.style.setProperty('--sb-toolbar-height',height+'px');
  }).observe($('.sb-top'));

  function error(e) {$('#sbError').hidden = !e; $('#sbError').textContent = e ? e.message || String(e) : '';}
  async function request(action, data, signal) {
    if(data!==undefined && !['waveform','poll','warmup'].includes(action))revision++;
    const r = await fetch('/api/soundboard/' + action, {
      signal:signal || AbortSignal.timeout(30000),
      ...(data===undefined?{}:{method:'POST',headers:{'X-Mic-Control':'1','Content-Type':'application/json'},body:JSON.stringify(data)})
    });
    const body = await r.json();
    if (!r.ok) throw Error(body?.error || 'Soundboard request failed.');
    if ((action === 'state' || action === 'update') && (!Array.isArray(body?.clips) || !body.status))
      throw Error('The engine did not confirm the soundboard changes.');
    return body;
  }
  function accept(data, selectId) {
    if(!enabled())return;
    const old = board;
    // Escape bypasses the normal queue. Older replies must never relight
    // stopped pads or roll back a newer edit.
    if (data.sequence && old?.sequence > data.sequence) return;
    if (!data.clips && data.revision !== old?.revision) { schedulePoll(0); return; }
    if(!data.clips && old && data.revision === old.revision) {
      const same = old.pendingRecording === data.pendingRecording && old.micFxId === data.micFxId &&
        JSON.stringify(old.status) === JSON.stringify(data.status);
      if (same && !data.error) {
        old.sequence=data.sequence;
        return;
      }
      board = {...old, ...data};
      if (old.micFxId !== board.micFxId && board.micFxId && selected !== board.micFxId) {
        selected = board.micFxId;
        editor();
      }
      if (old.micFxId !== board.micFxId || JSON.stringify(old.status.playing)!==JSON.stringify(board.status.playing) ||
          JSON.stringify(old.status.listening)!==JSON.stringify(board.status.listening)) pads();
      status();
      if (board.error) error(board.error);
      return;
    }
    board = data;
    // Failed patches are held for an explicit retry. Show the confirmed
    // controls so an uncommitted effect never looks live.
    if (!saveFailed) for (const [id,patch] of pending) {const c = board.clips.find(c => c.id === id); if(c) Object.assign(c,patch);}
    if (selectId || !current() || (board.micFxId && selected !== board.micFxId)) {
      selected = board.micFxId || selectId || board.clips[0]?.id;
      editor();
    }else if(saveFailed || (!pending.has(selected) && !saving))syncEditor(current());
    if(!old || old.listenOutput!==board.listenOutput || JSON.stringify(old.devices)!==JSON.stringify(board.devices))deviceOptions();
    $('.sb-grid').inert=false;
    pads(); status(); schedulePoll(); if (board.error) error(board.error);
  }
  $('.sb-grid').inert=true;
  const current = () => board?.clips.find(c => c.id === selected);
  const visibleClips = () => (board?.clips || []).filter(c => (!favoritesOnly || c.favorite) && c.name.toLowerCase().includes(query));
  function pads() {
    if (!board) return;
    const visible=visibleClips();
    $('#sbCount').textContent = (visible.length!==board.clips.length?visible.length+' of ':'')+board.clips.length + (board.clips.length===1?' sound':' sounds');
    $('#sbRandom').disabled = !visible.length;
    const container = $('#sbPads');
    const desired = new Set(visible.map(c => c.id));
    for (const [id,entry] of padNodes) {
      if (!desired.has(id)) { entry.node.remove(); padNodes.delete(id); }
    }
    if (!visible.length) {
      container.innerHTML = board.clips.length ?
        '<div class="sb-empty"><strong>No matching sounds</strong>Try another search or turn off Favorites.</div>' :
        '<div class="sb-empty"><strong>Add your first sound</strong>Drop an audio file here, record a clip or add the reaction pack.</div>';
      return;
    }
    container.querySelector('.sb-empty')?.remove();
    // Reuse the pad and its three buttons. A playing indicator or a trim
    // change must not recreate a hundred pads or steal keyboard focus.
    visible.forEach((c,i) => {
      const active = board.status.playing.filter(v => v.id === c.id);
      const playing = active.some(v => v.preview === (mode === 'preview'));
      const sent = active.some(v => !v.preview);
      const heard = !!board.status.listening?.includes(c.id);
      const mic = board.micFxId === c.id;
      const key = JSON.stringify([i, mode, c.name, c.favorite, c.start, c.end, c.loop, c.hotkey,
        board.hotkeys, active, heard, mic, selected===c.id]);
      let entry = padNodes.get(c.id);
      if (!entry) {
        const node = document.createElement('article');
        node.className = 'sb-pad';
        node.dataset.id = c.id;
        node.innerHTML = `<div class="sb-pad-top"><span></span><button class="sb-star" data-action="favorite"></button></div>
          <button class="sb-trigger" data-action="play"><span class="sb-play-icon" aria-hidden="true"></span><strong></strong><small></small></button>
          <div class="sb-pad-bottom"><span></span><button class="btn" data-action="edit">Edit</button></div>`;
        entry = { node, star:node.querySelector('.sb-star'), trigger:node.querySelector('.sb-trigger'),
                  edit:node.querySelector('[data-action="edit"]') };
        entry.star.dataset.favorite = entry.trigger.dataset.play = entry.edit.dataset.edit = c.id;
        padNodes.set(c.id, entry);
      }
      const {node, star, trigger, edit} = entry;
      if (container.children[i] !== node) container.insertBefore(node, container.children[i] || null);
      if (entry.key === key) return;
      entry.key = key;
      node.classList.toggle('selected', selected === c.id);
      node.classList.toggle('playing', !!active.length);
      node.classList.toggle('on-air', sent);
      node.classList.toggle('mic-source', mic);
      node.querySelector('.sb-pad-top span').textContent = i < 9 ? 'Key ' + (i+1) : 'Sound';
      star.setAttribute('aria-pressed',String(!!c.favorite));
      star.setAttribute('aria-label','Favorite ' + c.name);
      star.textContent = c.favorite ? '★' : '☆';
      const monitoring = mode==='preview' && heard && !playing;
      trigger.setAttribute('aria-label', (monitoring ? 'Monitoring ' : playing ? 'Stop ' : mode==='preview' ? 'Preview ' : 'Send ') + c.name);
      trigger.setAttribute('aria-pressed',String(playing));
      if(i<9)trigger.setAttribute('aria-keyshortcuts',String(i+1));
      else trigger.removeAttribute('aria-keyshortcuts');
      trigger.disabled=monitoring;
      trigger.title=monitoring?'Already playing through your listening device. Stop sending to end playback.':'';
      trigger.querySelector('.sb-play-icon').textContent = playing ? '■' : '▶';
      trigger.querySelector('strong').textContent = c.name;
      const duration = c.end-c.start;
      trigger.querySelector('small').textContent = duration.toFixed(duration<1?2:1) + 's' + (c.loop ? ' · Loop' : '');
      const indicators=[sent?'On air':'',active.some(v=>v.preview)?'Previewing':heard?'Monitoring':'',mic?'Mic FX':''].filter(Boolean);
      node.querySelector('.sb-pad-bottom span').textContent = indicators.join(' \u00b7 ') ||
        (c.hotkey && board.hotkeys ? 'Ctrl+Alt+' + c.hotkey : 'Ready');
      edit.textContent=selected===c.id?'Editing':'Edit';
      edit.setAttribute('aria-label', 'Edit ' + c.name);
      edit.setAttribute('aria-pressed', String(selected===c.id));
    });
  }
  let connected=false;
  function routeControls(s){
    const mic=$('#sbInput'), include=$('#sbIncludeMic'), cable=$('#sbOutput'), start=$('#sbRoute');
    const selected=s.route && s.mic ? s.routeInput : s.controlledInput;
    const input=selected && board.devices.inputs.find(d=>d.id.toLowerCase()===selected.toLowerCase() &&
      !/cable|virtual|voicemeeter/i.test(d.name));
    const id=input?.id || (s.route && s.mic ? s.routeInput : '') || '';
    const name=input?.name || (id?'Connected input unavailable':'No connected microphone');
    // The processing target can change without a device list change. Bind
    // consent to exactly one input, even across a stop and reconnect.
    if(s.route)include.checked=!!s.mic;
    else if(connected || mic.value!==id)include.checked=false;
    connected=!!s.route;
    if(mic.value!==id || mic.options[0]?.textContent!==name){
      mic.replaceChildren(new Option(name,id));mic.title=name;
    }
    if(s.route && s.routeOutput)cable.value=s.routeOutput;
    cable.title=cable.selectedOptions[0]?.textContent || '';
    cable.disabled=routing || !!s.route;
    include.disabled=routing || !!s.route || !input;
    $('#sbMicSettings').hidden=typeof Guide==='undefined' || !!s.route;
    $('#sbMicHint').textContent=s.route && s.mic?'Disconnect chat before changing your microphone. Mic mute leaves clips audible.':
      !input?'To include your voice, connect a processed microphone in Settings and refresh devices. You can still send clips alone.':
      include.checked?'Your selected microphone will go to chat. Mic mute leaves clips audible.':'Only clips will go to chat.';
    const label=s.mic ? (s.micMuted?'Mic muted · clips live':'Mic + clips live') : 'Clips live';
    $('#sbSetupBadge').textContent=s.route?label:'Output off';
    start.textContent=s.route?'Disconnect chat':include.checked?'Connect mic + clips':'Connect clips only';
    start.classList.toggle('on',!!s.route);
    start.setAttribute('aria-pressed',String(!!s.route));
    start.disabled=routing || (!s.route && (board.pendingRecording || !cable.value || (include.checked && !input)));
    const message=s.route ? label : board.pendingRecording?'Save or discard your recording before connecting chat.':
      !cable.value?$('#sbRouteStatus').dataset.missingCable || 'Choose a connected virtual cable to enable chat.':
      'Output is off. Listen here works without a cable.';
    const info=$('#sbRouteStatus');
    if(info.textContent!==message)info.textContent=message;
    info.classList.toggle('live',!!s.route);
  }
  function status() {
    if (!board) return;
    const s=board.status;
    $('#sbKeys').checked = board.hotkeys;
    const sent=s.playing.filter(v=>!v.preview).length, local=s.playing.length-sent;
    const activity=[s.route?(s.mic?(s.micMuted?'Chat connected · mic muted':'Mic live in chat'):'Chat connected'):'',s.recording?'Recording':'',sent?sent+' on air':'',local?local+' previewing':'',board.micFxId?'Mic effects on':''].filter(Boolean).join(' · ');
    const summary=activity || 'Press / to search, then Enter to focus the first pad.';
    if($('#sbActivity').textContent!==summary)$('#sbActivity').textContent=summary;
    $('#sbActivity').classList.toggle('active',!!activity);
    $('#sbHearSent').checked=!!board.listen;
    $('#sbListenHint').textContent=!$('#sbPreview').value?'Choose a connected device to preview clips privately.':board.listen?'You’ll hear sent clips and global hotkeys here. Your mic goes only to chat.':'Hear sent clips in your headphones without playing your mic back.';
    if(!s.route && mode==='chat')setMode('preview');
    // A second window can activate a different route. Locked controls must
    // display what the native worker is using, even after a device refresh.
    routeControls(s);
    if(board.pendingRecording && s.captureOutput)$('#sbCapture').value=s.captureOutput;
    $('#sbDiscard').hidden=!board.pendingRecording;
    $('#sbRecord').textContent=s.recording?'■ Stop & save clip':board.pendingRecording?'Save capture':'● Record audio';
    $('#sbRecord').classList.toggle('on',board.pendingRecording);
    $('#sbRecord').setAttribute('aria-pressed',String(!!s.recording));
    $('#sbRecordTime').textContent=s.recording ? Math.floor(s.recordSeconds)+' / 120 seconds' : board.pendingRecording?'Recording ready — save your clip':
      $('#sbCapture').value?'Ready to capture':'Choose a connected output to record.';
    $('#sbCapture').disabled=!!board.pendingRecording || busy;
    $('#sbRecord').disabled=busy || (!board.pendingRecording && !$('#sbCapture').value);
    $('#sbDisconnect').hidden=!s.route;
    $('#sbDisconnect').disabled=routing;
    if(s.error) error(s.error);
    if(s.listenError) error(s.listenError);
    if($('#sbMicFx')){
      $('#sbMicFx').disabled=!s.route || !s.mic;
      $('#sbMicFx').checked=!!board.micFxId && board.micFxId===selected;
      const playing=s.playing.filter(v=>v.id===selected);
      const preview=playing.some(v=>v.preview), chat=playing.some(v=>!v.preview);
      $('#sbListen').textContent=preview?'■ Stop preview':'▶ Preview';
      $('#sbSend').textContent=chat?'■ Stop sending':'▶ Send to chat';
      const monitoring=!!s.listening?.includes(selected) && !preview;
      if(monitoring)$('#sbListen').textContent='Monitoring';
      $('#sbListen').disabled=monitoring;
      $('#sbListen').setAttribute('aria-pressed',String(preview || monitoring));
      $('#sbSend').setAttribute('aria-pressed',String(chat));
      $('#sbClipStop').disabled=!playing.length;
    }
  }
  function deviceOptions() {
    const render=(id,list,defaultOption=false)=>{
      const el=$('#'+id), chosen=el.value || prefs.get(id);
      el.innerHTML=(defaultOption?'<option value="default">Windows default output</option>':'<option value="">Choose device…</option>')+list.map(d=>`<option value="${esc(d.id)}">${esc(d.name)}</option>`).join('');
      if([...el.options].some(o=>o.value===chosen)) el.value=chosen;
      else if(chosen && defaultOption){
        const missing=new Option('Saved output unavailable','');
        missing.disabled=true;el.prepend(missing);el.value='';
      }
      return el;
    };
    const outs=board.devices.outputs;
    render('sbCapture',outs,true);
    const headphones=outs.filter(d=>!/cable|virtual|voicemeeter/i.test(d.name));
    const listen=render('sbPreview',headphones);
    const preferred=board.listenOutput || prefs.get('sbPreview');
    if(preferred)listen.value=headphones.some(d=>d.id===preferred)?preferred:'';
    else if(!listen.value)listen.value=(headphones.find(d=>/headphones/i.test(d.name))||headphones[0])?.id || '';
    const virtual=outs.filter(d=>/cable|virtual|voicemeeter/i.test(d.name));
    const prior=$('#sbOutput').value || prefs.get('sbOutput');
    const out=render('sbOutput',virtual);
    if(!prior && virtual.length===1)out.value=virtual[0].id;
    $('#sbRouteStatus').dataset.missingCable=virtual.length?'':'No virtual cable found. Install VB-CABLE, then refresh devices.';
  }
  const controls=[['volume','Volume',0,1,.01],['pitch','Pitch',-12,12,1],['robot','Robot',0,1,.01],['echo','Echo',0,1,.01],['reverb','Reverb',0,1,.01],['drive','Distortion',0,1,.01]];
  const display=(key,val)=>key==='pitch'?`${val>0?'+':''}${val} st`:Math.round(val*100)+'%';
  function showPreset(fx){
    for(const el of root.querySelectorAll('[data-preset]')){
      const expected={...flat,...presets[el.dataset.preset]};
      const active=Object.keys(expected).every(k=>k==='volume' || fx[k]===expected[k]);
      el.setAttribute('aria-pressed',String(active));
      el.classList.toggle('on',active);
    }
  }
  // A second window can edit the same clip. Keep controls in sync without
  // replacing the editor or disturbing an unfinished name or trim.
  function syncEditor(c){
    for(const [id,value] of [['sbName',c.name],['sbHotkey',String(c.hotkey || 0)]]){
      const el=$('#'+id);
      if(el!==document.activeElement && el.value!==value)el.value=value;
    }
    // Other windows can claim or release a shortcut while this editor stays open.
    const reserved=new Set(board.clips.filter(other=>other.id!==c.id).map(other=>other.hotkey));
    for(const option of $('#sbHotkey').options){
      const key=Number(option.value);
      if(!key)continue;
      const used=reserved.has(key);
      if(option.disabled!==used){
        option.disabled=used;
        option.textContent='Ctrl + Alt + '+key+(used?' (in use)':'');
      }
    }
    waveEditor?.sync(c);
    $('#sbLoop').checked=c.loop;
    $('#sbTelephone').checked=c.fx.telephone;
    for(const [key] of controls){
      const el=$('#sbFx-'+key);
      if(Number(el.value)!==c.fx[key]){
        el.value=c.fx[key];
        $('#sbVal-'+key).textContent=display(key,c.fx[key]);
      }
    }
    showPreset(c.fx);
  }
  function mountWaveform({id,duration,start,end}) {
    const track=$('.sb-timeline'), canvas=$('#sbWave'), notice=$('#sbWaveNotice'), area=$('#sbRange');
    const handles=[$('#sbIn'),$('#sbOut')], fields=[$('#sbStart'),$('#sbEnd')];
    const zoom=$('#sbZoom'), undo=$('#sbUndoTrim'), silence=$('#sbCutSilence');
    const controller=new AbortController();
    const clamp=(n,min,max)=>Math.min(max,Math.max(min,n));
    const ms=n=>Math.round(n*1000)/1000;
    let left=0, right=duration, peaks, crop, previous, drag, frame, loading=false;
    const ratio=t=>(t-left)/(right-left);
    // Paint only when the selection, data or rendered size changes.
    function paint(){
      frame=null;
      const w=track.clientWidth, h=track.clientHeight;
      if(!w || !h)return;
      const scale=Math.min(3,window.devicePixelRatio||1);
      canvas.width=w*scale;canvas.height=h*scale;
      const ctx=canvas.getContext('2d');
      ctx.scale(scale,scale);
      const from=ratio(start)*w, to=ratio(end)*w, axis=(h-20)/2;
      ctx.fillStyle='#63dfce12';
      ctx.fillRect(from,0,to-from,h-20);
      ctx.font='10px Lexend, sans-serif';
      const steps=w<320?2:4;
      for(let i=0;i<=steps;i++){
        const x=i*w/steps;
        ctx.fillStyle='#ffffff16';ctx.fillRect(Math.floor(x),0,1,h-20);
        ctx.fillStyle='#a1adbf';ctx.textAlign=i===0?'left':i===steps?'right':'center';
        ctx.fillText((left+(right-left)*i/steps).toFixed(right-left<1?3:2)+'s',clamp(x,6,w-6),h-5);
      }
      ctx.fillStyle='#ffffff26';ctx.fillRect(0,axis,w,1);
      if(!peaks)return;
      // Preserve short transients, even in a two-minute clip on a narrow screen.
      const bin=x=>Math.floor((left+(right-left)*x/w)*peaks.length/duration);
      for(let x=0;x<w;x+=2){
        const first=bin(x), last=Math.min(peaks.length,Math.max(first+1,bin(x+2)));
        let peak=0;
        for(let i=first;i<last;i++)peak=Math.max(peak,peaks[i]);
        const radius=Math.max(.65,(axis-5)*peak/255);
        ctx.fillStyle=x>=from && x<to?'#63dfce':'#53647a';
        ctx.fillRect(x,axis-radius,1.45,2*radius);
      }
    }
    function draw(){if(!frame)frame=requestAnimationFrame(paint);}
    const observer=new ResizeObserver(draw);
    observer.observe(track);
    function displayRange(force=false){
      if(start<left || end>right){left=0;right=duration;}
      const full=start===0 && end===duration, zoomed=left>0 || right<duration;
      area.style.left=ratio(start)*100+'%';
      area.style.width=(ratio(end)-ratio(start))*100+'%';
      area.classList.toggle('full',full);
      handles.forEach((el,i)=>{
        const value=i?end:start;
        el.style.left=ratio(value)*100+'%';
        el.setAttribute('aria-valuemin',i?ms(start+.01):0);
        el.setAttribute('aria-valuemax',i?ms(duration):ms(end-.01));
        el.setAttribute('aria-valuenow',ms(value));
        el.setAttribute('aria-valuetext',value.toFixed(3)+' seconds');
        if(force || document.activeElement!==fields[i])fields[i].value=value.toFixed(3);
      });
      $('#sbSelection').textContent=(end-start).toFixed(3)+' s selected';
      zoom.textContent=zoomed?'Zoom out':'Zoom in';
      zoom.disabled=!zoomed && full;
      zoom.setAttribute('aria-pressed',String(zoomed));
      silence.disabled=!crop || (crop[0]===start && crop[1]===end);
      undo.disabled=!previous;
      $('#sbFull').disabled=full;
      draw();
    }
    function commit(a,b,prior=[start,end]){
      [start,end]=[a,b];
      if(a!==prior[0] || b!==prior[1]){
        previous=prior;
        edit({start,end});
      }
      displayRange(true);
    }
    function boundary(i,value,a=start,b=end){
      if(i)return [a,value>=ms(duration)?duration:clamp(ms(value),a+.01,duration)];
      return [clamp(ms(value),0,Math.max(0,b-.01)),b];
    }
    handles.forEach((el,i)=>{
      el.onkeydown=e=>{
        const step=e.shiftKey ? .001 : e.ctrlKey ? .1 : .01, value=i?end:start;
        const target={ArrowLeft:value-step,ArrowDown:value-step,ArrowRight:value+step,
          ArrowUp:value+step,Home:0,End:duration}[e.key];
        if(typeof target!=='number' || drag)return;
        e.preventDefault();
        commit(...boundary(i,target));
      };
      const field=fields[i];
      field.onchange=()=>{
        const value=field.valueAsNumber;
        if(Number.isFinite(value))commit(...boundary(i,value));
        else displayRange(true);
      };
      field.onkeydown=e=>{
        if(e.key==='Escape')displayRange(true);
        if(e.key==='Enter')field.blur();
      };
    });
    zoom.onclick=()=>{
      if(left>0 || right<duration){left=0;right=duration;}
      else {
        const pad=Math.min((end-start)*.12,Math.max(start,duration-end)/2);
        left=Math.max(0,start-pad);right=Math.min(duration,end+pad);
      }
      displayRange();
    };
    $('#sbFull').onclick=()=>commit(0,duration);
    undo.onclick=()=>{if(previous){const range=previous;commit(...range);previous=null;undo.disabled=true;}};
    silence.onclick=()=>{if(crop)commit(...crop);};
    function timeAt(e){
      const rect=track.getBoundingClientRect();
      return left+clamp((e.clientX-rect.left)/rect.width,0,1)*(right-left);
    }
    track.onpointerdown=e=>{
      if(e.button!==0 || drag)return;
      e.preventDefault();
      if(fields.includes(document.activeElement))document.activeElement.blur();
      const time=timeAt(e), distance=12*(right-left)/track.clientWidth;
      const nearEdge=time<start+distance || time>end-distance;
      const edge=nearEdge || handles.includes(e.target) ? (time<=(start+end)/2?0:1) : -1;
      const creating=edge===-1 && (e.shiftKey || (start===0 && end===duration));
      const anchor=edge===0?start:end;
      const offset=edge!==-1 && Math.abs(time-anchor)<=distance ? time-anchor : 0;
      handles[edge]?.focus({preventScroll:true});
      track.setPointerCapture(e.pointerId);
      drag={pointer:e.pointerId,time,start,end,edge,offset,creating};
      track.classList.toggle('moving',edge===-1 && !creating);
    };
    track.onpointermove=e=>{
      if(drag?.pointer!==e.pointerId)return;
      const time=timeAt(e);
      if(drag.creating){
        const a=clamp(ms(Math.min(time,drag.time)),left,right);
        const b=clamp(ms(Math.max(time,drag.time)),left,right);
        if(b-a>=.01-1e-12){start=a;end=b;}
        else {start=drag.start;end=drag.end;}
      }else if(drag.edge===-1){
        const shift=clamp(ms(time-drag.time),left-drag.start,right-drag.end);
        start=Math.max(left,drag.start+shift);end=Math.min(right,drag.end+shift);
      }else [start,end]=boundary(drag.edge,time-drag.offset,drag.start,drag.end);
      displayRange(true);
    };
    track.onpointerup=e=>{
      if(drag?.pointer!==e.pointerId)return;
      track.onpointermove(e);
      const original=[drag.start,drag.end];
      drag=null;track.classList.remove('moving');
      commit(start,end,original);
    };
    function cancel(){
      if(!drag)return;
      ({start,end}=drag);drag=null;track.classList.remove('moving');
      displayRange(true);
    }
    track.onlostpointercapture=track.onpointercancel=cancel;
    async function load(){
      if(!activePage() || loading || peaks)return;
      loading=true;
      try{
        const signal=AbortSignal.any([controller.signal,AbortSignal.timeout(18000)]);
        const data=await request('waveform',{id},signal);
        if(signal.aborted || data.id!==id || !data.peaks)throw Error();
        peaks=Uint8Array.from(atob(data.peaks),ch=>ch.charCodeAt(0));
        notice.hidden=true;
        $('#sbPeak').textContent=data.peakDb==null?'Silent':data.peakDb.toFixed(1)+' dBFS';
        // The server encodes sqrt(amplitude). One tenth of the peak here
        // corresponds to a -40 dB gate. Leave 15 ms around the detected audio.
        const gate=Math.max(1,Math.max(...peaks)*.1);
        const a=peaks.findIndex(p=>p>=gate), b=peaks.findLastIndex(p=>p>=gate);
        if(a>=0){
          const first=Math.max(0,ms(duration*a/peaks.length-.015));
          const last=Math.min(duration,ms(duration*(b+1)/peaks.length+.015));
          if(first || last<duration)crop=[first,last];
        }
        displayRange();
      }catch{
        if(!controller.signal.aborted)notice.textContent='Waveform unavailable. Drag to trim.';
      }finally{loading=false;}
    }
    displayRange();load();
    return {
      load,cancel,
      get dragging(){return !!drag;},
      sync(c){
        if(drag || (c.start===start && c.end===end))return;
        start=c.start;end=c.end;previous=null;displayRange();
      },
      destroy(){controller.abort();observer.disconnect();cancelAnimationFrame(frame);}
    };
  }

  function editor() {
    waveEditor?.destroy();
    waveEditor = null;
    const c=current();
    if(!c) {$('#sbEditor').innerHTML='<div class="sb-empty"><strong>Select a sound</strong>Import audio or record a phrase to start.</div>';return;}
    $('#sbEditor').innerHTML=`<label>Clip name<input id="sbName" type="text" maxlength="80" value="${esc(c.name)}"></label>
      <div class="sb-actions" style="margin-top:14px"><button class="btn white" id="sbListen">▶ Preview</button><button class="btn" id="sbSend">▶ Send to chat</button><button class="btn" id="sbClipStop">■ Stop</button></div>
      <label class="sb-toggle"><input id="sbLoop" type="checkbox" ${c.loop?'checked':''}>Loop this clip until stopped</label>
      <div class="sb-trim" role="group" aria-label="Trim audio">
        <div class="sb-range-info"><span id="sbSelection"></span><span id="sbPeak" title="Source peak before trim and effects"></span></div>
        <div class="sb-timeline">
          <canvas id="sbWave" aria-hidden="true"></canvas>
          <div id="sbRange" aria-hidden="true"></div>
          <div class="sb-boundary" id="sbIn" role="slider" tabindex="0" aria-label="Trim start" aria-describedby="sbTrimHint"></div>
          <div class="sb-boundary" id="sbOut" role="slider" tabindex="0" aria-label="Trim end" aria-describedby="sbTrimHint"></div>
          <span id="sbWaveNotice" role="status">Loading waveform…</span>
        </div>
        <p id="sbTrimHint">Drag to select, then move the selection or its edges. Arrow keys adjust by 10 ms, Shift + arrow by 1 ms.</p>
        <div class="sb-fields">
          <label>Start (s)<input id="sbStart" type="number" min="0" max="${c.duration.toFixed(3)}" step=".001"></label>
          <label>End (s)<input id="sbEnd" type="number" min=".01" max="${c.duration.toFixed(3)}" step=".001"></label>
        </div>
        <div class="sb-trim-tools">
          <button class="btn" id="sbCutSilence" disabled>Trim silence</button>
          <button class="btn" id="sbZoom" disabled>Zoom in</button>
          <button class="btn" id="sbUndoTrim" disabled>Undo trim</button>
          <button class="btn" id="sbFull">Reset</button>
        </div>
      </div>
      <label>Global shortcut<select id="sbHotkey"><option value="0">No shortcut</option>${Array.from({length:9},(_,i)=>{const used=board.clips.some(other=>other.id!==c.id && other.hotkey===i+1);return `<option value="${i+1}" ${c.hotkey===i+1?'selected':''} ${used?'disabled':''}>Ctrl + Alt + ${i+1}${used?' (in use)':''}</option>`;}).join('')}</select></label>
      <div class="sb-fx"><p class="sec">Live effects</p><div class="sb-presets">${Object.keys(presets).map(n=>`<button class="btn" data-preset="${n}">${n}</button>`).join('')}</div>
      ${controls.map(([key,label,min,max,step])=>`<label for="sbFx-${key}"><span>${label}</span><input id="sbFx-${key}" data-fx="${key}" type="range" min="${min}" max="${max}" step="${step}" value="${c.fx[key]}"><output id="sbVal-${key}">${display(key,c.fx[key])}</output></label>`).join('')}</div>
      <label class="sb-toggle"><input id="sbTelephone" type="checkbox" ${c.fx.telephone?'checked':''}>Telephone filter</label>
      <label class="sb-toggle"><input id="sbMicFx" type="checkbox" ${board.micFxId===c.id?'checked':''} ${!board.status.route||!board.status.mic?'disabled':''}>Also change my voice in chat</label>
      <p class="desc">Pitch changes preserve speed. Mic effects turn off when you edit another clip or disconnect chat.</p>
      <button class="btn ghost" id="sbRemove" style="margin-top:16px">Remove from board</button><div id="sbRemoveConfirm" class="sb-actions" hidden><span class="desc">Remove this pad? Original audio stays on disk.</span><button class="btn" id="sbRemoveYes">Remove</button><button class="btn" id="sbRemoveNo">Keep it</button></div>`;
    $('#sbName').onchange=e=>{
      e.target.value=e.target.value.trim() || 'Clip';
      edit({name:e.target.value});
    };
    $('#sbLoop').onchange=e=>edit({loop:e.target.checked},true);
    waveEditor = mountWaveform(c);
    $('#sbHotkey').onchange=e=>edit({hotkey:Number(e.target.value)});
    $('#sbListen').onclick=e=>enqueuePlay(c.id,true,e.currentTarget);
    $('#sbSend').onclick=e=>enqueuePlay(c.id,false,e.currentTarget);
    $('#sbClipStop').onclick=()=>act(()=>mutate('stop',{id:c.id}));
    for(const el of root.querySelectorAll('[data-fx]')) el.oninput=()=>{
      $('#sbVal-'+el.dataset.fx).textContent=display(el.dataset.fx,Number(el.value));
      edit({fx:{...current().fx,[el.dataset.fx]:Number(el.value)}});
    };
    $('#sbTelephone').onchange=e=>edit({fx:{...current().fx,telephone:e.target.checked}},true);
    $('#sbMicFx').onchange=e=>{
      const enabled=e.target.checked;
      act(async()=>{
        try{if(enabled)await flush();if(c.id===selected)await mutate('micfx',{id:enabled?c.id:null});}
        finally{status();}
      });
    };
    for(const el of root.querySelectorAll('[data-preset]')) el.onclick=()=>{
      const fx={...flat,volume:current().fx.volume,...presets[el.dataset.preset]};
      edit({fx},true);
      for(const [key] of controls){$('#sbFx-'+key).value=fx[key];$('#sbVal-'+key).textContent=display(key,fx[key]);}
      $('#sbTelephone').checked=fx.telephone;
    };
    $('#sbRemove').onclick=()=>{$('#sbRemoveConfirm').hidden=false;$('#sbRemoveYes').focus();};
    $('#sbRemoveNo').onclick=()=>{$('#sbRemoveConfirm').hidden=true;$('#sbRemove').focus();};
    $('#sbRemoveYes').onclick=()=>act(async()=>{await flush();accept(await request('remove',{id:c.id}));});
    showPreset(c.fx);
    lockEdits(saveFailed);
    status();
  }
  function lockEdits(on) {
    // Keep the stop and microphone controls available during recovery.
    for (const el of root.querySelectorAll('#sbName,#sbLoop,.sb-trim,#sbHotkey,.sb-fx,#sbTelephone,#sbRemove,#sbRemoveConfirm'))
      el.inert = on;
  }
  function saveState(label) {
    const previous = saveFailed;
    saveFailed = label === 'Not saved';
    if (previous !== saveFailed) lockEdits(saveFailed);
    root.dataset.unsaved = String(label !== 'Saved');
    $('#sbSaveState').classList.toggle('failed',saveFailed);
    $('#sbSaveState').textContent = label;
    $('#sbSaveRecovery').hidden = !saveFailed;
  }
  $('#sbRetrySave').onclick = () => {
    if (!saveFailed) return;
    saveState('Saving…');
    act(flush);
  };
  $('#sbReloadSaved').onclick = () => {
    if (!saveFailed) return;
    const editor = $('#sbEditor'), controls = $('#sbSaveRecovery');
    editor.inert = controls.inert = true;
    act(async () => {
      try {
        const latest = await request('state');
        if (latest.sequence && board?.sequence > latest.sequence)
          throw Error('The soundboard changed. Reload again.');
        pending.clear();
        accept(latest);
        saveState('Saved');
      } finally { editor.inert = controls.inert = false; }
    });
  };
  function edit(patch,immediate=false) {
    if(!current())return;
    const id=selected;
    pending.set(id,{...pending.get(id),...patch});
    // Making a failed editor inert can commit a focused field on blur.
    // Keep that change for Retry without silently resuming autosave.
    if(saveFailed)return;
    Object.assign(current(),patch);
    if(patch.fx)showPreset(patch.fx);
    if(!patch.fx) pads();
    saveState('Saving…');
    clearTimeout(timer);timer=setTimeout(()=>act(flush),immediate?0:90);
  }
  async function flush() {
    clearTimeout(timer);
    if(saving) {await saving;if(pending.size)return flush();return;}
    if(!pending.size)return;
    if(saveFailed)throw Error('Retry the unsaved clip or reload its saved version first.');
    saving=(async()=>{
      while(pending.size){
        const [id,patch]=pending.entries().next().value;
        try {
          // Keep the patch overlaid on incoming snapshots until confirmed.
          // Edits made while awaiting this response have their own object.
          const result=await request('update',{id,...patch});
          if(pending.get(id)===patch)pending.delete(id);
          accept(result);
        }
        catch(e){
          clearTimeout(timer);
          if (!pending.has(id)) pending.set(id,patch);
          saveState('Not saved');
          const restored=await request('state').catch(()=>null);
          if(restored && saveFailed)accept(restored);
          throw e;
        }
      }
    })();
    try{
      await saving;
      saveState('Saved');
      if(current() && !pending.has(selected))syncEditor(current());
    }finally{saving=null;}
  }
  async function mutate(action,data){accept(await request(action,data));}
  function setMode(next){
    mode=next;
    for(const [id,value] of [['sbModePreview','preview'],['sbModeChat','chat']]){$('#'+id).classList.toggle('on',mode===value);$('#'+id).setAttribute('aria-pressed',String(mode===value));}
    $('#sbModeHint').textContent=mode==='preview'?'Only you hear these sounds. Keys 1–9 play the visible pads.':'Pads send to your game / chat. Hold your game’s push-to-talk key if needed.';
    pads();
  }
  function setup(){
    $('#sbSetup').open=true;
    $('#sbSetup').scrollIntoView({behavior:matchMedia('(prefers-reduced-motion:reduce)').matches?'instant':'smooth',block:'center'});
    ($('#sbRoute').disabled?$('#sbOutput'):$('#sbRoute')).focus({preventScroll:true});
    error($('#sbRouteStatus').dataset.missingCable || 'Connect your voice-chat output below, then choose the matching cable input in your game.');
  }
  async function resetMicFx(){if(board?.micFxId)await mutate('micfx',{id:null});}
  async function play(id,preview,output,expectedRoute,expectedRouteId){
    if(!preview && !board?.status.route){setup();return;}
    const generation=stopGeneration;
    await stopping;
    await flush();if(generation!==stopGeneration)return;
    if(preview && output!==$('#sbPreview').value)
      throw Error('The listening device changed. Check Hear through and preview again.');
    if(!preview && (!expectedRoute || expectedRoute!==board.status.routeOutput || expectedRouteId!==board.status.routeId))
      throw Error('The chat output changed. Check the selected cable and send again.');
    // An empty ID means the system default to the helper. Never fall back to
    // speakers when the user's chosen private preview device disconnected.
    if(preview && board.status.listening?.includes(id) && !board.status.playing.some(v=>v.preview && v.id===id)){
      throw Error('Already listening to this sent sound. Stop sending to end playback.');
    }
    if(preview && !output){
      if(board.status.playing.some(v=>v.preview && v.id===id))return mutate('stop',{id,target:'preview'});
      $('#sbPreview').focus();
      throw Error('Choose a connected device under Hear through before previewing.');
    }
    $('#sbNotice').textContent='';
    const result=await request('play',{id,preview,output,expectedRoute,expectedRouteId});
    // A slow play can reach the helper *after* an immediate Escape request.
    // Silence it before allowing any newly queued playback.
    if(generation!==stopGeneration){await mutate('stop',{id});return;}
    accept(result);
  }
  function act(fn){
    queued++;root.setAttribute('aria-busy','true');
    actions=actions.then(async()=>{try{error(null);await fn();}catch(e){error(e);}finally{queued--;root.setAttribute('aria-busy',String(queued>0));}});
    return actions;
  }
  // Never translate a visible Stop into a native playback toggle. A short
  // clip can finish before the next poll, or while the button is held.
  let pressedPad;
  function rememberPad(e){
    const button=e.target.closest('[data-play],#sbListen,#sbSend');
    pressedPad=button && board ? {button, stop:button.getAttribute('aria-pressed')==='true',
      preview:button.id==='sbListen' || (button.hasAttribute('data-play') && mode==='preview'),
      output:$('#sbPreview').value, routeId:board.status.routeId} : null;
  }
  root.addEventListener('pointerdown',rememberPad,true);
  root.addEventListener('pointercancel',()=>{pressedPad=null;},true);
  root.addEventListener('keydown',e=>{
    if(e.key!==' ' && e.key!=='Enter')return;
    if(!e.repeat)rememberPad(e);
    else if(e.target.closest('[data-play],#sbListen,#sbSend'))e.preventDefault();
  },true);
  function enqueuePlay(id,preview,button){
    if(!board || !enabled())return;
    const press=button && pressedPad?.button===button ? pressedPad : null;
    pressedPad=null;
    const stop=press?.stop ? press : null;
    if(stop || board?.status.playing.some(v=>v.id===id && v.preview===preview)){
      const target=(stop?.preview ?? preview)?'preview':'chat';
      return act(()=>mutate('stop',{id,target}));
    }
    const generation=stopGeneration, output=$('#sbPreview').value;
    const expectedRoute=preview?undefined:board.status.routeOutput;
    const expectedRouteId=preview?undefined:board.status.routeId;
    if(press && (press.preview!==preview || (preview ? press.output!==output : press.routeId!==expectedRouteId)))
      return error('The output changed. Check where the clip will play and try again.');
    return act(()=>generation===stopGeneration?play(id,preview,output,expectedRoute,expectedRouteId):undefined);
  }
  function trigger(id,button){return enqueuePlay(id,mode==='preview',button);}
  $('#sbPads').onclick=e=>{
    const p=e.target.closest('[data-play]'),editButton=e.target.closest('[data-edit]'),favorite=e.target.closest('[data-favorite]');
    if(p)trigger(p.dataset.play,p);
    if(editButton){
      const id=editButton.dataset.edit;
      $('#sbEditor').inert=true;
      act(async()=>{
        try{
          await flush();
          if(id!==selected){
            await resetMicFx();
            selected=id;editor();pads();
          }
          $('.sb-editor').scrollTop=0;
          if(matchMedia('(max-width:1000px)').matches)$('#sbEditor').scrollIntoView({block:'start'});
        }finally{$('#sbEditor').inert=false;}
        $('#sbName')?.focus({preventScroll:true});
      });
    }
    if(favorite){const id=favorite.dataset.favorite;act(async()=>{await flush();const c=board.clips.find(c=>c.id===id);await mutate('update',{id,favorite:!c.favorite});});}
  };
  $('#sbModePreview').onclick=()=>setMode('preview');
  $('#sbModeChat').onclick=()=>board?.status.route?setMode('chat'):setup();
  $('#sbSearch').oninput=e=>{query=e.target.value.trim().toLowerCase();pads();};
  $('#sbFavorites').onclick=()=>{favoritesOnly=!favoritesOnly;$('#sbFavorites').setAttribute('aria-pressed',String(favoritesOnly));$('#sbFavorites').classList.toggle('on',favoritesOnly);pads();};
  $('#sbRandom').onclick=()=>{const clips=visibleClips();if(clips.length)trigger(clips[Math.floor(Math.random()*clips.length)].id);};
  $('#sbStarter').onclick=()=>{ $('#sbStarter').disabled=true;act(async()=>{try{await flush();await mutate('starter-pack',{});$('#sbNotice').textContent='Reaction pack ready: Air horn, Fail slide, Censor beep, Level up, Crickets and Suspense.';}finally{$('#sbStarter').disabled=false;}}); };
  $('#sbImport').onclick=()=>$('#sbFile').click();
  function importFiles(files){return act(async()=>{
    $('#sbImport').disabled=true;
    let added=0,last;const failed=[];
    try{await flush();for(const [i,file] of files.entries()){
      $('#sbNotice').textContent=`Adding ${i+1} of ${files.length}: ${file.name}`;
      try{
      if(!/\.(wav|mp3|m4a|aac|flac|aiff?|wma)$/i.test(file.name))throw Error('Unsupported format');
      if(file.size>25*1024*1024)throw Error('Over 25 MB');
      revision++;
      const r=await fetch('/api/soundboard/import?name='+encodeURIComponent(file.name),{method:'POST',headers:{'X-Mic-Control':'1'},body:file,signal:AbortSignal.timeout(60000)});
      const data=await r.json();if(!r.ok)throw Error(data.error);
      last=data;added++;
      }catch(e){failed.push(`${file.name}: ${e.message}`);}
    }
    // Build the editor and decode a waveform just once for a batch import.
    if(last){
      const addedId=last.clips.at(-1).id;
      // Invalid drops and failed batches must never change the live microphone.
      if(last.micFxId)last=await request('micfx',{id:null});
      accept(last,addedId);
    }
    $('#sbNotice').textContent=`Added ${added} sound${added===1?'':'s'}.`;if(failed.length)error(failed.join(' · '));
    }finally{$('#sbImport').disabled=false;}
  });}
  $('#sbFile').onchange=()=>{const files=[...$('#sbFile').files];$('#sbFile').value='';importFiles(files);};
  let dragDepth=0;
  $('#sbDrop').ondragover=e=>{e.preventDefault();};
  $('#sbDrop').ondragenter=e=>{e.preventDefault();dragDepth++;$('#sbDrop').classList.add('dragging');};
  $('#sbDrop').ondragleave=()=>{if(--dragDepth<=0)$('#sbDrop').classList.remove('dragging');};
  $('#sbDrop').ondrop=e=>{e.preventDefault();dragDepth=0;$('#sbDrop').classList.remove('dragging');importFiles([...e.dataTransfer.files]);};
  function stopAll(){
    const generation=++stopGeneration;
    $('#sbNotice').textContent='Stopping sounds...';
    stopping=(async()=>{
      try{
        const stop=request('stop',{}),sentAt=revision;
        const result=await stop;
        if(generation!==stopGeneration)return;
        if(sentAt===revision)accept(result);
        $('#sbNotice').textContent='All sounds stopped.'+(board?.status.route?' Chat output is still connected.':'')+
          (board?.status.recording?' Capture is still recording.':'');
      }catch(e){if(generation===stopGeneration){$('#sbNotice').textContent='';error(e);}}
    })();
    return stopping;
  }
  $('#sbStop').onclick=stopAll;
  // Searching and moving through results never play or send a sound.
  $('#sbSearch').onkeydown=e=>{
    if(e.isComposing || e.repeat || e.altKey || e.ctrlKey || e.metaKey || e.shiftKey)return;
    if(e.key==='Enter' || e.key==='ArrowDown'){
      e.preventDefault();
      $('#sbPads [data-play]:enabled')?.focus();
    }
  };
  $('#sbPads').onkeydown=e=>{
    if(!e.target.matches('[data-play]') || e.isComposing || e.altKey || e.ctrlKey || e.metaKey || e.shiftKey)return;
    if(!['ArrowLeft','ArrowRight','ArrowUp','ArrowDown','Home','End'].includes(e.key))return;
    e.preventDefault();
    const buttons=[...$('#sbPads').querySelectorAll('[data-play]')];
    const cols=getComputedStyle($('#sbPads')).gridTemplateColumns.split(' ').length;
    const delta={ArrowLeft:-1,ArrowRight:1,ArrowUp:-cols,ArrowDown:cols,Home:1,End:-1}[e.key];
    let i=e.key==='Home'?0:e.key==='End'?buttons.length-1:buttons.indexOf(e.target)+delta;
    while(buttons[i]?.disabled)i+=delta;
    buttons[i]?.focus();
  };
  document.addEventListener('keydown',e=>{
    if(!root.classList.contains('on') || e.isComposing || e.repeat || root.closest('[inert]') || e.defaultPrevented)return;
    if(e.key==='Escape'){e.preventDefault();waveEditor?.cancel();stopAll();return;}
    if(e.ctrlKey||e.altKey||e.metaKey||e.shiftKey||e.target.closest('input,select,textarea,[contenteditable],[role=slider]'))return;
    if(e.key==='/'){e.preventDefault();$('#sbSearch').focus();$('#sbSearch').select();return;}
    if(/^[1-9]$/.test(e.key)){const c=visibleClips()[Number(e.key)-1];if(c){e.preventDefault();trigger(c.id);}}
  });
  $('#sbKeys').onchange=e=>{const on=e.target.checked;act(async()=>{try{await mutate('hotkeys',{on});}finally{$('#sbKeys').checked=board.hotkeys;}});};
  // Native disconnects, a finished capture or a second window may change
  // the meaning of a button before the user releases it. Never activate its
  // new meaning on a stale press, including Space (which clicks on keyup).
  function intentClick(id,read,run){
    const button=$(id);
    let pointer,space;
    const remember=()=>board && JSON.stringify(read());
    button.addEventListener('pointerdown',e=>{if(e.isPrimary && !e.button)pointer=remember();});
    button.addEventListener('pointercancel',()=>{pointer=null;});
    button.addEventListener('keydown',e=>{
      if(e.key!==' ' && e.key!=='Enter')return;
      if(e.repeat){e.preventDefault();return;}
      if(e.key===' ')space=remember();
    });
    button.addEventListener('blur',()=>{space=null;});
    button.onclick=e=>{
      const press=e.detail || e.pointerType ? pointer : space;
      pointer=space=null;
      if(!board || !enabled() || button.disabled)return;
      if(press && press!==remember())return error('The controls changed while you were pressing. Check the current status first.');
      run();
    };
  }
  const captureIntent=()=>[!!board.pendingRecording,board.status.captureId,$('#sbCapture').value];
  function capture(action){
    if(busy || !board)return;
    const output=$('#sbCapture').value, expectedCaptureId=board.status.captureId;
    if(action==='record-start' && !output)return error('Choose a connected output to record.');
    busy=true;$('#sbRecord').disabled=$('#sbDiscard').disabled=true;
    $('#sbCapture').disabled=true;
    act(async()=>{
      try{
        // A failed clip save must never prevent stopping or discarding an active capture.
        if(action==='record-start'){
          await flush();
          if(output!==$('#sbCapture').value || board.pendingRecording)
            throw Error('Capture changed. Check the selected output before recording.');
        }
        await mutate(action,{output,expectedCaptureId});
        if(action==='record-stop' && !pending.size){await resetMicFx();selected=board.clips.at(-1)?.id;editor();pads();}
      }finally{busy=false;$('#sbDiscard').disabled=false;status();}
    });
  }
  intentClick('#sbRecord',captureIntent,()=>capture(board.pendingRecording?'record-stop':'record-start'));
  intentClick('#sbDiscard',captureIntent,()=>capture('record-discard'));
  const routeIntent=()=>[!!board.status.route,board.status.routeId,$('#sbOutput').value,
    $('#sbIncludeMic').checked,$('#sbInput').value];
  function setRoute(on){
    if(routing || !board)return;
    // Capture the intention now. A device loss or a second click during
    // autosave must never turn a disconnect into an enable request.
    const intent=JSON.stringify(routeIntent()), mic=on && $('#sbIncludeMic').checked;
    const change={on,output:$('#sbOutput').value,input:mic?$('#sbInput').value:'',mic,expectedRouteId:board.status.routeId};
    routing=true;
    status();
    act(async()=>{
      try{
        if(on){
          await flush();
          if(intent!==JSON.stringify(routeIntent()))
            throw Error('Chat setup changed. Review the input and cable before connecting.');
        }
        await mutate('route',change);
        $('#sbNotice').textContent=on?'':'Chat output disconnected.';
        setMode(on && board.status.route?'chat':'preview');
      }finally{routing=false;status();}
    });
  }
  intentClick('#sbRoute',routeIntent,()=>setRoute(!board.status.route));
  $('#sbDisconnect').onclick=()=>setRoute(false);
  $('#sbDevices').onclick=()=>act(async()=>{accept(await request('state?refresh=1'));});
  for(const id of ['sbCapture','sbOutput'])$('#'+id).onchange=e=>{prefs.set(id,e.target.value);status();};
  $('#sbIncludeMic').onchange=()=>routeControls(board.status);
  $('#sbMicSettings').onclick=()=>Guide.jump('mic');
  const saveListening=()=>{
    const on=$('#sbHearSent').checked,output=$('#sbPreview').value || board.listenOutput || '';
    $('#sbHearSent').disabled=true;$('#sbPreview').disabled=true;
    act(async()=>{try{await mutate('listen',{on,output});prefs.set('sbPreview',output);}
      catch(e){accept(await request('state'));throw e;}
      finally{$('#sbHearSent').disabled=false;$('#sbPreview').disabled=false;deviceOptions();status();}});
  };
  $('#sbHearSent').onchange=saveListening;
  $('#sbPreview').onchange=saveListening;
  const enabled = () => root.dataset.enabled==='true' || !document.querySelector('[data-feature=soundboard]');
  const activePage = () => enabled() && root.classList.contains('on') && !document.hidden;
  const editing = () => !!(busy || routing || queued || saving || pending.size || waveEditor?.dragging);
  const activeAudio = () => !!(board?.pendingRecording || board?.status.recording || board?.status.playing.length);
  // A missing output disables Record even on an idle board. A search can hide
  // a playing pad. Use the session, never button or tile styles, to guard Mini.
  const blocksNavigation = () => enabled() && (editing() || activeAudio());
  let navigationRead;
  function refreshForNavigation() {
    // Hidden pages stop polling. Recheck a previously active clip once when
    // leaving Studio, so a finished sound cannot trap the user in the editor.
    if (!enabled() || activePage() || editing() || !activeAudio()) return;
    if (!navigationRead) {
      const startedAt=revision;
      navigationRead=request('poll',{revision:board.revision},AbortSignal.timeout(1000))
        .then(data=>{
          if (startedAt===revision && !editing() && !activePage() && data.status) accept(data);
        })
        .catch(()=>{}) // Keep the guard if the engine cannot confirm an idle board.
        .finally(()=>{navigationRead=null;});
    }
    return navigationRead;
  }
  function schedulePoll(delay) {
    clearTimeout(pollTimer);
    if (!activePage()) return;
    const active = board?.status.playing.length || board?.status.recording;
    pollTimer = setTimeout(poll, delay ?? (active ? 350 : board?.hotkeys ? 750 : 2000));
  }
  async function poll(){
    if (!activePage() || pollBusy) return;
    if (saving || busy || (pending.size && !saveFailed) || queued || waveEditor?.dragging) { schedulePoll(350); return; }
    pollBusy=true;
    const startedAt=revision;
    try {
      const data = board?.revision ? await request('poll',{revision:board.revision}) : await request('state');
      if (!saving && (!pending.size || saveFailed) && !queued && !waveEditor?.dragging && startedAt===revision) accept(data);
    } catch(e){error(e);}
    finally {pollBusy=false;schedulePoll();}
  }
  function pageChange(){
    if(activePage()) { poll(); waveEditor?.load(); }
    else { clearTimeout(pollTimer); waveEditor?.cancel(); }
  }
  new MutationObserver(pageChange).observe(root,{attributes:true,attributeFilter:['class']});
  document.addEventListener('visibilitychange',pageChange);
  function featureChange(){
    pageChange();
    if(!enabled()){
      // A subsequent opt-in must start from a fresh snapshot. Do not leave
      // the previous session's Send controls usable while it reconnects.
      ++revision; ++stopGeneration;
      board=selected=pressedPad=null;
      connected=false;$('#sbIncludeMic').checked=false;
      $('.sb-grid').inert=true;
      $('#sbDisconnect').hidden=true;
      $('#sbActivity').textContent='';
      $('#sbPads').replaceChildren(); padNodes.clear();
      $('#sbNotice').textContent=''; error(null);
      editor(); setMode('preview');
      return;
    }
    // Warm up saved hotkeys only after the user has opted in.
    if(!activePage()) request('warmup',{}).catch(error);
  }
  root.addEventListener('featurechange',featureChange);
  featureChange();
  window.addEventListener('beforeunload',e=>{if(pending.size || saving || queued){e.preventDefault();e.returnValue='';}});
  return {blocksNavigation,refreshForNavigation};
})();
