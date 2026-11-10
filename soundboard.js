(() => {
  'use strict';
  const root = document.querySelector('[data-page="soundboard"]');
  const $ = s => root.querySelector(s);
  const esc = s => String(s).replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const flat = {volume:.7,pitch:0,robot:0,echo:0,reverb:0,drive:0,telephone:false};
  let board, selected, loaded = false, busy = false, saving, timer, pollBusy = false, padSignature = '';
  let pending = new Map();
  let mode = 'preview', favoritesOnly = false, query = '', micFxEnabled = false;
  let revision = 0, actions = Promise.resolve(), queued = 0, stopGeneration = 0;
  const prefs = {
    get(key) {try {return localStorage.getItem('sb-' + key) || '';} catch {return '';}},
    set(key,val) {try {localStorage.setItem('sb-' + key,val);} catch {}}
  };
  root.innerHTML = `
    <div class="sb-top"><p class="desc">Quick reactions for voice chat. Pick a sound and hit play.</p>
      <button class="btn" id="sbImport">+ Add sounds</button><button class="btn sb-panic" id="sbStop">Stop all <kbd>Esc</kbd></button>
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
          <div class="sb-toolbar"><input id="sbSearch" type="search" placeholder="Find a sound…" aria-label="Find a sound"><button class="btn" id="sbFavorites" aria-pressed="false">★ Favorites</button><button class="btn" id="sbRandom">Random</button></div>
          <div id="sbPads" class="sb-pads"><div class="sb-empty">Loading your clips…</div></div>
          <div class="sb-actions sb-library-footer"><button class="btn" id="sbStarter">+ Reaction pack</button><span class="desc">6 built-in sounds, or drop audio files here.</span></div>
          <label class="sb-toggle"><input type="checkbox" id="sbKeys">Global hotkeys · Ctrl + Alt + 1–9</label><p class="desc">Assign shortcuts in Edit. Global shortcuts always send to chat, even in Listen here mode. Ctrl + Alt + 0 stops all clips. Mic Control can stay in the tray.</p>
        </section>
        <section class="card sb-routing"><h2>Capture what you hear</h2><p class="desc">Records the selected output, including voices, music and game sounds playing there. Maximum 2 minutes.</p>
          <div class="sb-fields"><label>Listen / record from<select id="sbCapture"></select></label></div>
          <div class="sb-actions"><button class="btn" id="sbRecord">● Record audio</button><button class="btn" id="sbDiscard" hidden>Discard capture</button><span class="desc" id="sbRecordTime">Ready to capture</span></div>
        </section>
        <details class="card sb-routing" id="sbSetup"><summary>Voice-chat setup <span id="sbSetupBadge">Output off</span></summary><p class="desc">Choose your cable and mic, enable output, then select the cable as your mic in your game.</p>
          <div class="sb-fields"><label>Virtual cable playback device<select id="sbOutput"></select></label><label>Your physical microphone<select id="sbInput"></select></label></div>
          <label class="sb-toggle"><input type="checkbox" id="sbIncludeMic" checked>Include my microphone</label>
          <div class="sb-actions"><button class="btn white" id="sbRoute">Enable voice-chat output</button><button class="btn" id="sbDevices">Refresh devices</button></div>
          <p class="sb-status" id="sbRouteStatus">Output is off. Preview is private.</p>
          <p class="desc" style="margin-top:10px">Select the matching virtual recording device as your mic in Discord or your game. For VB-CABLE: send to <b>CABLE Input</b>, select <b>CABLE Output</b> in chat. <a href="https://vb-audio.com/Cable/" target="_blank" rel="noreferrer">Get VB-CABLE</a>.</p>
        </details>
      </div>
      <section class="card sb-editor"><div class="card-head"><div><h2>Make it funny</h2><p class="desc">Pick a preset or tweak the sound. Changes save automatically.</p></div><span class="sb-live" id="sbSaveState" role="status">Saved</span></div>
        <div id="sbEditor"><div class="sb-empty"><strong>Select a sound</strong>Import audio or record a phrase to start.</div></div>
      </section>
    </div>`;

  function error(e) {$('#sbError').hidden = !e; $('#sbError').textContent = e ? e.message || String(e) : '';}
  async function request(action, data) {
    if(data!==undefined)revision++;
    const r = await fetch('/api/soundboard/' + action, data === undefined ? {} : {
      method:'POST',headers:{'X-Mic-Control':'1','Content-Type':'application/json'},body:JSON.stringify(data)
    });
    const body = await r.json(); if (!r.ok) throw Error(body.error || 'Soundboard request failed.'); return body;
  }
  function accept(data) {
    board = data;
    for (const [id,patch] of pending) {const c = board.clips.find(c => c.id === id); if(c) Object.assign(c,patch);}
    if (selected && !board.clips.some(c => c.id === selected)) {selected = null;micFxEnabled=false;editor();}
    if (!selected && board.clips.length) {selected = board.clips[0].id; editor();}
    pads(); status(); if (board.error) error(board.error);
  }
  const current = () => board?.clips.find(c => c.id === selected);
  const visibleClips = () => (board?.clips || []).filter(c => (!favoritesOnly || c.favorite) && c.name.toLowerCase().includes(query));
  function pads() {
    if (!board) return;
    const signature = JSON.stringify([board.clips,board.status.playing,selected,board.hotkeys,mode,query,favoritesOnly]);
    if(signature===padSignature)return;
    padSignature=signature;
    $('#sbCount').textContent = board.clips.length + (board.clips.length===1?' sound':' sounds');
    $('#sbRandom').disabled = !visibleClips().length;
    const focused = document.activeElement;
    const focusId = focused?.closest('.sb-pad')?.dataset.id, focusAction = focused?.dataset.action;
    $('#sbPads').innerHTML = visibleClips().map((c,i) => {
      const active = board.status.playing.filter(v => v.id === c.id);
      const playing = active.some(v=>v.preview===(mode==='preview'));
      return `<article class="sb-pad ${selected===c.id?'selected':''} ${active.length?'playing':''}" data-id="${c.id}">
        <div class="sb-pad-top"><span>${i<9?'Key '+(i+1):'Sound'}</span><button class="sb-star" data-favorite="${c.id}" data-action="favorite" aria-pressed="${!!c.favorite}" aria-label="Favorite ${esc(c.name)}">${c.favorite?'★':'☆'}</button></div>
        <button class="sb-trigger" data-play="${c.id}" data-action="play" aria-label="${playing?'Stop':mode==='preview'?'Preview':'Send'} ${esc(c.name)}"><span class="sb-play-icon">${playing?'■':'▶'}</span><strong>${esc(c.name)}</strong><small>${(c.end-c.start).toFixed(1)}s${c.loop?' · Loop':''}</small></button>
        <div class="sb-pad-bottom"><span>${active.length?active.some(v=>!v.preview)?'On air':'Previewing':c.hotkey?'Ctrl+Alt+'+c.hotkey:'Ready'}</span><button class="btn" data-edit="${c.id}" data-action="edit" aria-label="Edit ${esc(c.name)}">Edit</button></div></article>`;
    }).join('') || (board.clips.length ? '<div class="sb-empty"><strong>No matching sounds</strong>Try another search or turn off Favorites.</div>' : '<div class="sb-empty"><strong>Ready for your first reaction?</strong>Add the reaction pack below, drop in an audio file,<br>or record something you hear.</div>');
    if(focusId && focusAction) [...root.querySelectorAll('.sb-pad')].find(el=>el.dataset.id===focusId)?.querySelector(`[data-action="${focusAction}"]`)?.focus({preventScroll:true});
    $('#sbKeys').checked = board.hotkeys;
  }
  function status() {
    if (!board) return;
    const s=board.status;
    $('#sbHearSent').checked=!!board.listen;
    $('#sbListenHint').textContent=board.listen?'Next sent sound also plays through these headphones, including global hotkeys. Only clips play back here; your mic still goes to chat.':'Hear clips in your headphones while sending them to chat. Your microphone is not played back.';
    if(!s.route && mode==='chat')setMode('preview');
    if(!s.route){micFxEnabled=false;if($('#sbMicFx'))$('#sbMicFx').checked=false;}
    $('#sbSetupBadge').textContent=s.route?'Connected':'Output off';
    $('#sbDiscard').hidden=!board.pendingRecording;
    $('#sbRoute').textContent=s.route?'Disable voice-chat output':'Enable voice-chat output';
    $('#sbRoute').classList.toggle('on',s.route);
    $('#sbRouteStatus').textContent=s.route ? 'Output enabled · ' + (s.mic?'mic + clips':'clips only') : 'Output is off. Listen here works without a cable.';
    $('#sbRouteStatus').classList.toggle('live',s.route);
    for(const id of ['sbOutput','sbInput','sbIncludeMic']) $('#'+id).disabled=s.route;
    $('#sbRecord').textContent=board.pendingRecording?'■ Stop & save clip':'● Record audio';
    $('#sbRecord').classList.toggle('on',board.pendingRecording);
    $('#sbRecordTime').textContent=s.recording ? Math.floor(s.recordSeconds)+' / 120 seconds' : board.pendingRecording?'Recording ready — save your clip':'Ready to capture';
    $('#sbCapture').disabled=board.pendingRecording;
    $('#sbRoute').disabled=board.pendingRecording && !s.route;
    if(s.error) error(s.error);
    if(s.listenError) error(s.listenError);
    if($('#sbMicFx'))$('#sbMicFx').disabled=!s.route || !s.mic;
  }
  function deviceOptions() {
    const render=(id,list,defaultOption=false)=>{
      const el=$('#'+id), chosen=el.value || prefs.get(id);
      el.innerHTML=(defaultOption?'<option value="default">Windows default output</option>':'<option value="">Choose device…</option>')+list.map(d=>`<option value="${esc(d.id)}">${esc(d.name)}</option>`).join('');
      if([...el.options].some(o=>o.value===chosen)) el.value=chosen;
      return el;
    };
    const outs=board.devices.outputs, ins=board.devices.inputs;
    render('sbCapture',outs,true);
    const headphones=outs.filter(d=>!/cable|virtual|voicemeeter/i.test(d.name));
    const listen=render('sbPreview',headphones);
    if(headphones.some(d=>d.id===board.listenOutput))listen.value=board.listenOutput;
    if(!listen.value)listen.value=(headphones.find(d=>/headphones/i.test(d.name))||headphones[0])?.id || '';
    const virtual=outs.filter(d=>/cable|virtual|voicemeeter/i.test(d.name));
    const out=render('sbOutput',virtual); if(!out.value && virtual.length) out.value=virtual[0].id;
    const physical=ins.filter(d=>!/cable|virtual|voicemeeter/i.test(d.name));
    const input=render('sbInput',physical); if(!input.value) input.value=(physical.find(d=>/focusrite/i.test(d.name))||physical[0])?.id || '';
    $('#sbRouteStatus').dataset.missingCable=virtual.length?'':'No virtual cable found. Install VB-CABLE, then refresh devices.';
    status();
  }
  const controls=[['volume','Volume',0,1,.01],['pitch','Pitch',-12,12,1],['robot','Robot',0,1,.01],['echo','Echo',0,1,.01],['reverb','Reverb',0,1,.01],['drive','Distortion',0,1,.01]];
  const display=(key,val)=>key==='pitch'?`${val>0?'+':''}${val} st`:Math.round(val*100)+'%';
  function editor() {
    const c=current();
    if(!c) {$('#sbEditor').innerHTML='<div class="sb-empty"><strong>Select a sound</strong>Import audio or record a phrase to start.</div>';return;}
    $('#sbEditor').innerHTML=`<label>Clip name<input id="sbName" type="text" maxlength="80" value="${esc(c.name)}"></label>
      <div class="sb-actions" style="margin-top:14px"><button class="btn white" id="sbListen">▶ Preview</button><button class="btn" id="sbSend">▶ Send to chat</button><button class="btn" id="sbClipStop">■ Stop</button></div>
      <label class="sb-toggle"><input id="sbLoop" type="checkbox" ${c.loop?'checked':''}>Loop this clip until stopped</label>
      <div class="sb-fields"><label>Trim start (seconds)<input id="sbStart" type="number" min="0" max="${c.duration}" step=".01" value="${c.start.toFixed(2)}"></label><label>Trim end (seconds)<input id="sbEnd" type="number" min=".01" max="${c.duration}" step=".01" value="${c.end.toFixed(2)}"></label></div>
      <label>Global shortcut<select id="sbHotkey"><option value="0">No shortcut</option>${Array.from({length:9},(_,i)=>{const used=board.clips.some(other=>other.id!==c.id && other.hotkey===i+1);return `<option value="${i+1}" ${c.hotkey===i+1?'selected':''} ${used?'disabled':''}>Ctrl + Alt + ${i+1}${used?' (in use)':''}</option>`;}).join('')}</select></label>
      <div class="sb-fx"><p class="sec">Shape the voice · live</p><div class="sb-presets">${['Clean','Deep','Chipmunk','Robot','Radio','Space'].map(n=>`<button class="btn" data-preset="${n}">${n}</button>`).join('')}</div>
      ${controls.map(([key,label,min,max,step])=>`<label for="sbFx-${key}"><span>${label}</span><input id="sbFx-${key}" data-fx="${key}" type="range" min="${min}" max="${max}" step="${step}" value="${c.fx[key]}"><output id="sbVal-${key}">${display(key,c.fx[key])}</output></label>`).join('')}</div>
      <label class="sb-toggle"><input id="sbTelephone" type="checkbox" ${c.fx.telephone?'checked':''}>Telephone filter</label>
      <label class="sb-toggle"><input id="sbMicFx" type="checkbox" ${micFxEnabled?'checked':''} ${!board.status.route||!board.status.mic?'disabled':''}>Also change my voice in chat</label>
      <p class="desc">Pitch changes preserve speed. The mic option works while voice-chat output is enabled; it resets when you select another clip.</p>
      <button class="btn ghost" id="sbRemove" style="margin-top:16px">Remove from board</button><div id="sbRemoveConfirm" class="sb-actions" hidden><span class="desc">Remove this pad? Original audio stays on disk.</span><button class="btn" id="sbRemoveYes">Remove</button><button class="btn" id="sbRemoveNo">Keep it</button></div>`;
    $('#sbName').onchange=e=>edit({name:e.target.value});
    $('#sbLoop').onchange=e=>edit({loop:e.target.checked},true);
    const trim=()=>{
      const start=Number($('#sbStart').value),end=Number($('#sbEnd').value);
      if(!Number.isFinite(start)||!Number.isFinite(end)||start<0||end>c.duration+.005||end-start<.01) {error('Choose a valid trim range within the clip.');editor();return;}
      edit({start,end:Math.min(end,c.duration)});
    };
    $('#sbStart').onchange=trim; $('#sbEnd').onchange=trim;
    $('#sbHotkey').onchange=e=>edit({hotkey:Number(e.target.value)});
    $('#sbListen').onclick=()=>enqueuePlay(c.id,true);
    $('#sbSend').onclick=()=>enqueuePlay(c.id,false);
    $('#sbClipStop').onclick=()=>act(()=>mutate('stop',{id:c.id}));
    for(const el of root.querySelectorAll('[data-fx]')) el.oninput=()=>{
      $('#sbVal-'+el.dataset.fx).textContent=display(el.dataset.fx,Number(el.value));
      edit({fx:{...current().fx,[el.dataset.fx]:Number(el.value)}});
    };
    $('#sbTelephone').onchange=e=>edit({fx:{...current().fx,telephone:e.target.checked}},true);
    $('#sbMicFx').onchange=e=>{const enabled=e.target.checked;act(async()=>{await flush();await request('micfx',{fx:enabled?current().fx:{...flat,volume:1}});micFxEnabled=enabled;});};
    for(const el of root.querySelectorAll('[data-preset]')) el.onclick=()=>{
      const options={Clean:{},Deep:{pitch:-5},Chipmunk:{pitch:7},Robot:{robot:1,pitch:-2},Radio:{telephone:true,drive:.2},Space:{reverb:.65,echo:.35}};
      const fx={...flat,volume:current().fx.volume,...options[el.dataset.preset]};
      edit({fx},true);
      for(const [key] of controls){$('#sbFx-'+key).value=fx[key];$('#sbVal-'+key).textContent=display(key,fx[key]);}
      $('#sbTelephone').checked=fx.telephone;
    };
    $('#sbRemove').onclick=()=>{$('#sbRemoveConfirm').hidden=false;$('#sbRemoveYes').focus();};
    $('#sbRemoveNo').onclick=()=>{$('#sbRemoveConfirm').hidden=true;$('#sbRemove').focus();};
    $('#sbRemoveYes').onclick=()=>act(async()=>{await flush();await resetMicFx();accept(await request('remove',{id:c.id}));editor();});
  }
  function edit(patch,immediate=false) {
    if(!current())return;
    const id=selected;Object.assign(current(),patch);pending.set(id,{...pending.get(id),...patch});
    $('#sbSaveState').textContent='Saving…';
    clearTimeout(timer);timer=setTimeout(()=>act(flush),immediate?0:90);
  }
  async function flush() {
    clearTimeout(timer);
    if(saving) {await saving;if(pending.size)return flush();return;}
    saving=(async()=>{
      while(pending.size){
        const [id,patch]=pending.entries().next().value;pending.delete(id);
        try {accept(await request('update',{id,...patch}));}
        catch(e){$('#sbSaveState').textContent='Not saved';accept(await request('state'));editor();throw e;}
        if(id===selected && $('#sbMicFx')?.checked) await request('micfx',{fx:current().fx});
      }
    })();
    try{await saving;$('#sbSaveState').textContent='Saved';}finally{saving=null;}
  }
  async function mutate(action,data){accept(await request(action,data));}
  function setMode(next){
    mode=next;
    for(const [id,value] of [['sbModePreview','preview'],['sbModeChat','chat']]){$('#'+id).classList.toggle('on',mode===value);$('#'+id).setAttribute('aria-pressed',String(mode===value));}
    $('#sbModeHint').textContent=mode==='preview'?'Only you hear these sounds. Keys 1–9 play the visible pads.':'Pads send to your game / chat. Hold your game’s push-to-talk key if needed.';
    pads();
  }
  function setup(){ $('#sbSetup').open=true;$('#sbSetup').scrollIntoView({behavior:'smooth',block:'center'});$('#sbRoute').focus({preventScroll:true});error($('#sbRouteStatus').dataset.missingCable || 'Enable voice-chat output below, then choose the matching cable input in your game.'); }
  async function resetMicFx(){await request('micfx',{fx:{...flat,volume:1}});micFxEnabled=false;}
  async function play(id,preview){
    if(!preview && !board?.status.route){setup();return;}
    const generation=stopGeneration;
    await flush();if(generation!==stopGeneration)return;
    await mutate('play',{id,preview,output:$('#sbPreview').value});
  }
  function act(fn){
    queued++;root.setAttribute('aria-busy','true');
    actions=actions.then(async()=>{try{error(null);await fn();}catch(e){error(e);}finally{queued--;root.setAttribute('aria-busy',String(queued>0));}});
    return actions;
  }
  function enqueuePlay(id,preview){const generation=stopGeneration;return act(()=>generation===stopGeneration?play(id,preview):undefined);}
  function trigger(id){return enqueuePlay(id,mode==='preview');}
  $('#sbPads').onclick=e=>{
    const p=e.target.closest('[data-play]'),editButton=e.target.closest('[data-edit]'),favorite=e.target.closest('[data-favorite]');
    if(p)trigger(p.dataset.play);
    if(editButton){const id=editButton.dataset.edit;$('#sbEditor').inert=true;act(async()=>{try{await flush();await resetMicFx();selected=id;editor();pads();if(matchMedia('(max-width:1000px)').matches)$('#sbEditor').scrollIntoView({block:'center'});}finally{$('#sbEditor').inert=false;}});}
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
    let added=0;const failed=[];
    try{await flush();await resetMicFx();for(const [i,file] of files.entries()){
      $('#sbNotice').textContent=`Adding ${i+1} of ${files.length}: ${file.name}`;
      try{
      if(!/\.(wav|mp3|m4a|aac|flac|aiff?|wma)$/i.test(file.name))throw Error('Unsupported format');
      if(file.size>25*1024*1024)throw Error('Over 25 MB');
      revision++;
      const r=await fetch('/api/soundboard/import?name='+encodeURIComponent(file.name),{method:'POST',headers:{'X-Mic-Control':'1'},body:file});
      const data=await r.json();if(!r.ok)throw Error(data.error);
      accept(data);selected=data.clips.at(-1).id;editor();pads();added++;
      }catch(e){failed.push(`${file.name}: ${e.message}`);}
    }$('#sbNotice').textContent=`Added ${added} sound${added===1?'':'s'}.`;if(failed.length)error(failed.join(' · '));
    }finally{$('#sbImport').disabled=false;}
  });}
  $('#sbFile').onchange=()=>{const files=[...$('#sbFile').files];$('#sbFile').value='';importFiles(files);};
  let dragDepth=0;
  $('#sbDrop').ondragover=e=>{e.preventDefault();};
  $('#sbDrop').ondragenter=e=>{e.preventDefault();dragDepth++;$('#sbDrop').classList.add('dragging');};
  $('#sbDrop').ondragleave=()=>{if(--dragDepth<=0)$('#sbDrop').classList.remove('dragging');};
  $('#sbDrop').ondrop=e=>{e.preventDefault();dragDepth=0;$('#sbDrop').classList.remove('dragging');importFiles([...e.dataTransfer.files]);};
  async function stopAll(){stopGeneration++;try{await mutate('stop',{});$('#sbNotice').textContent='All sounds stopped.';}catch(e){error(e);}}
  $('#sbStop').onclick=stopAll;
  document.addEventListener('keydown',e=>{
    if(!root.classList.contains('on') || e.repeat)return;
    if(e.key==='Escape'){e.preventDefault();stopAll();return;}
    if(e.ctrlKey||e.altKey||e.metaKey||e.shiftKey||e.target.closest('input,select,textarea,[contenteditable]'))return;
    if(/^[1-9]$/.test(e.key)){const c=visibleClips()[Number(e.key)-1];if(c){e.preventDefault();trigger(c.id);}}
  });
  $('#sbKeys').onchange=e=>{const on=e.target.checked;act(async()=>{try{await mutate('hotkeys',{on});}finally{$('#sbKeys').checked=board.hotkeys;}});};
  $('#sbRecord').onclick=()=>act(async()=>{
    if(busy)return;busy=true;$('#sbRecord').disabled=true;
    try{await flush();const recording=board.pendingRecording;await mutate(recording?'record-stop':'record-start',{output:$('#sbCapture').value});
      if(recording){await resetMicFx();selected=board.clips.at(-1)?.id;editor();pads();}}
    finally{busy=false;$('#sbRecord').disabled=false;}
  });
  $('#sbDiscard').onclick=()=>act(()=>mutate('record-discard',{}));
  $('#sbRoute').onclick=()=>act(async()=>{
    $('#sbRoute').disabled=true;
    try{await flush();await mutate('route',{on:!board.status.route,output:$('#sbOutput').value,input:$('#sbInput').value,mic:$('#sbIncludeMic').checked});
      if($('#sbMicFx'))$('#sbMicFx').checked=false;
      micFxEnabled=false;setMode(board.status.route?'chat':'preview');
    }finally{status();}
  });
  $('#sbDevices').onclick=()=>act(async()=>{accept(await request('state?refresh=1'));deviceOptions();});
  for(const id of ['sbCapture','sbOutput','sbInput'])$('#'+id).onchange=e=>prefs.set(id,e.target.value);
  const saveListening=()=>{
    const on=$('#sbHearSent').checked,output=$('#sbPreview').value;
    $('#sbHearSent').disabled=true;$('#sbPreview').disabled=true;
    act(async()=>{try{await mutate('listen',{on,output});prefs.set('sbPreview',output);}
      catch(e){accept(await request('state'));throw e;}
      finally{$('#sbHearSent').disabled=false;$('#sbPreview').disabled=false;deviceOptions();}});
  };
  $('#sbHearSent').onchange=saveListening;
  $('#sbPreview').onchange=saveListening;
  async function poll(){
    if(pollBusy || saving || busy || pending.size || queued)return;
    if(!root.classList.contains('on') && loaded)return;
    pollBusy=true;
    const startedAt=revision;
    try{const data=await request('state');if(!saving && !pending.size && !queued && startedAt===revision){accept(data);if(!loaded){loaded=true;deviceOptions();editor();}}}
    catch(e){error(e);}finally{pollBusy=false;}
  }
  new MutationObserver(()=>{if(root.classList.contains('on'))poll();}).observe(root,{attributes:true,attributeFilter:['class']});
  setInterval(poll,1000);
  window.addEventListener('beforeunload',e=>{if(pending.size || saving || queued){e.preventDefault();e.returnValue='';}});
})();
