'use strict';
// Routes shared by the desktop host, command finder, Settings and Help.
// Opening a destination never changes an audio setting or starts capture.
const Guide=(()=>{
  const destinations={
    mic:['setMic','#deviceSel'], headphones:['setPhones','#outSel'],
    shortcuts:['setShortcut','#hkBtn'], app:['setApp','#autoTg'],
    backup:['setBackup','#backupBtn'], repair:['setRepair','#diagBtn'],
    tools:['setTools','#gOnTg'], plugins:['techOptions','summary'],
    cable:['cableOptions','summary'], keys:['keyMap','summary']
  };
  const targets={denoise:'cleanupPanel',gate:'cleanupPanel',hicut:'cleanupPanel',lowcut:'cleanupPanel',
                 comp:'dynamicsPanel',limiter:'dynamicsPanel',deesser:'dynamicsPanel',warmth:'tonePanel'};
  function mark(el,focus,margin=8) {
    if(!el)return;
    const box=$('#scroll'),top=el.getBoundingClientRect().top-box.getBoundingClientRect().top;
    box.scrollTo({top:Math.max(0,box.scrollTop+top-margin),behavior:'instant'});
    if(!focus || focus.disabled) {focus=el;el.tabIndex=-1;}
    focus.focus({preventScroll:true});
    if(!matchMedia('(prefers-reduced-motion:reduce)').matches)
      el.animate([{outline:'1px solid var(--accent)'},{outline:'1px solid transparent'}],{duration:820});
  }
  function jump(key) {
    if(!state || actionBusy || $('.modal') || !Object.hasOwn(destinations,key))return;
    const [id,child]=destinations[key], pageId=key==='keys'?'help':'settings';
    if(page!==pageId)go(pageId);
    if(pageId==='help')resetSearch();
    const card=document.getElementById(id);
    if(card.tagName==='DETAILS')card.open=true;
    const nav=$('#settingsNav');
    const pinned=pageId==='settings' && getComputedStyle(nav).position==='sticky';
    mark(card,$(child,card),pinned?nav.offsetHeight+10:8);
  }
  function effect(key) {
    if(!state || actionBusy || $('.modal') || !Object.hasOwn(targets,key))return;
    Studio.jump(targets[key]);
    const control=key==='denoise'?$('#noiseModel [aria-pressed=true]')||$('#noiseModel button'):$('[data-switch="'+key+'.on"]');
    if(!control)return;
    const row=control.closest('.row')||$('#noiseModel');
    const view=$('#scroll').getBoundingClientRect(), rect=row.getBoundingClientRect();
    if(rect.bottom>view.bottom-6 || rect.top<view.top)mark(row,control);
    else {
      control.focus({preventScroll:true});
      if(!matchMedia('(prefers-reduced-motion:reduce)').matches)
        row.animate([{backgroundColor:'var(--selected)'},{backgroundColor:'transparent'}],{duration:900});
    }
  }
  function sync(){
    if(page!=='help' || !state || !cur)return;
    const dev=currentDevice(), cable=!!state.live?.active, direct=micConnected() &&
      !['recovering','disconnected'].includes(state.directHealth?.status);
    const route=cable?'CABLE Output':dev?[dev.name,dev.adapter?'('+dev.adapter+')':''].filter(Boolean).join(' '):'Select a microphone';
    const hint=cable?'Choose this in your call. Cable mute leaves the physical microphone live.':
      !dev?'Connect your microphone, then select it in Settings.':
      !direct?'Check your connection. Software mute may be unavailable.':
      cur.mute?'Your Windows microphone is muted.':
      bypass || !cur.enabled?'Your microphone is connected with effects bypassed.':
      'Use the same input in your call or game to hear this mix.';
    syncProp($('#routeTitle'),'textContent',route);
    syncProp($('#routeHintHelp'),'textContent',hint);
    syncProp($('#routeText'),'textContent',cable?'Virtual input':'Windows input');
    syncProp($('#helpRoute'),'title',route);
    syncProp($('#helpRouteAction'),'textContent',cable?'Cable settings':'Audio devices');
    $('#helpRoute').classList.toggle('attention',!cable && (!direct || !!cur.mute || bypass || !cur.enabled));
    syncProp($('#helpLevel'),'disabled',$('#autoLevelBtn').disabled || !!state.live?.protected || cable);
  }
  const fold=t=>t.toLowerCase().normalize('NFD').replace(/\p{Diacritic}/gu,'').replace(/[^\p{Letter}\p{Number}]+/gu,' ').trim();
  let topics;
  function filter(){
    const words=fold($('#helpSearch').value).split(/\s+/).filter(Boolean);
    let count=0;
    for(const {el,haystack} of topics){
      const match=words.every(word=>haystack.includes(word));
      el.hidden=!match;
      if(match)count++;
    }
    $('#helpClear').hidden=!$('#helpSearch').value;
    $('#helpEmpty').hidden=!!count;
    syncProp($('#helpCount'),'textContent',words.length?count+' '+(count===1?'result':'results'):'');
  }
  function resetSearch(){
    if(!$('#helpSearch').value)return;
    $('#helpSearch').value='';filter();
  }
  function reserved(combo){
    const h=state?.hotkeys;
    return !!(combo && h?.tray && h.ok!==false && h.mute===combo);
  }
  function snapshotHint(letter){
    const group=$('#snap'+letter), recall=$('.recall',group), replace=$('.replace',group);
    if(!recall || !replace)return;
    const key=letter.toLowerCase();
    const title=recall.getAttribute('aria-label')||'Capture snapshot '+letter;
    recall.title=title+(reserved('alt+'+key)?'':' (Alt+'+letter+')');
    replace.title='Replace '+letter+' with the current mic sound'+(reserved('alt+shift+'+key)?'':' (Alt+Shift+'+letter+')');
  }
  let shownCombo;
  function shortcutHints(){
    const combo=reserved(state.hotkeys?.mute)?state.hotkeys.mute:'';
    if (combo===shownCombo)return;
    let collision=false;
    for (const key of $$('[data-hotkey]')){
      const taken=!!combo && key.dataset.hotkey.split(' ').includes(combo);
      key.classList.toggle('reserved',taken);
      collision ||= taken && !key.hidden;
    }
    $('#keyReserved').hidden=!collision;
    $('#keyReserved').textContent=collision?prettyKeys(combo)+' is reserved for global mute. Use the on-screen control or change your shortcut in Settings.':'';
    for(const row of $$('[data-rail-shortcut]'))row.hidden=row.dataset.railShortcut===combo;
    $('#findAction kbd').hidden=combo==='ctrl+k';
    $('#findAction').title='Find a preset, setting or action'+(combo==='ctrl+k'?'':' (Ctrl+K)');
    const gain=$('#deskGain');
    gain.title='Enter exact input gain'+(combo==='ctrl+g'?'':' (Ctrl+G)');
    if(combo==='ctrl+g')gain.removeAttribute('aria-keyshortcuts');
    else gain.setAttribute('aria-keyshortcuts','Control+g');
    $('#applyBtn').title=combo==='ctrl+s'?'Apply the current sound':'Ctrl+S';
    $('#undoBtn').title=combo==='ctrl+z'?'Undo':'Undo (Ctrl+Z)';
    $('#redoBtn').title=combo==='ctrl+y'?'Redo (Ctrl+Shift+Z)':'Redo (Ctrl+Y)';
    for(const letter of ['A','B'])snapshotHint(letter);
    shownCombo=combo;
  }
  function keydown(e){
    if(!state || !cur || capturingHotkey || e.defaultPrevented || e.isComposing)return;
    const key=e.key.toLowerCase(), host=window.chrome?.webview;
    if(e.ctrlKey || e.altKey || e.metaKey){
      const mods=(e.ctrlKey?'ctrl+':'')+(e.altKey?'alt+':'')+(e.shiftKey?'shift+':'')+(e.metaKey?'win+':'');
      const physical=/^(Key[A-Z]|Digit[0-9])$/.test(e.code)?e.code.slice(-1).toLowerCase():key;
      if(reserved(mods+key)||reserved(mods+physical)){
        e.preventDefault();e.stopImmediatePropagation();return;
      }
    }
    if(e.altKey || e.metaKey)return;
    if($('.modal') || actionBusy)return;
    if(e.ctrlKey && host && (e.shiftKey?key==='m':['1','2','3'].includes(key))){
      e.preventDefault();
      if(!e.repeat)host.postMessage('nav-'+({'1':'overview','2':'studio','3':'lab',m:'mini'})[key]);
      return;
    }
    if(e.shiftKey)return;
    if(e.ctrlKey && key==='g'){
      if(e.target.closest?.('input:not([type=range]),textarea,select,[contenteditable]'))return;
      e.preventDefault();
      if(!e.repeat){
        if(!['home','mic'].includes(page))go('mic');
        Studio.exact('gain');
      }
      return;
    }
    if(!e.ctrlKey && e.key==='F1'){
      e.preventDefault();
      if(!e.repeat)jump('keys');
    }else if(!e.ctrlKey && page==='help' && key==='/' && !e.target.closest?.('input,textarea,select,[contenteditable]')){
      e.preventDefault();$('#helpSearch').select();
    }
  }
  async function reviewBackup(file) {
    if (!file || !state || actionBusy || $('.modal'))return;
    let data, plan;
    await action(async()=>{
      if (file.size>4*1024*1024)throw Error('Choose a Mic Control backup under 4 MB.');
      try { data=JSON.parse(await file.text()); }
      catch { throw Error('This file isn’t readable. Choose a Mic Control JSON backup.'); }
      await flushPreview();
      plan=await api('/api/restore/inspect',{data,expectedSettings:state.current,expectedDeviceId:state.deviceId});
    });
    if (!plan || !Array.isArray(plan.additions) || !Array.isArray(plan.replacements))return;
    const {mix,additions,replacements,capacity,identical,skipped}=plan;
    const option=(id,label,hint,attrs='')=>`<label class="restoreOption"><input type="checkbox" id="${id}" ${attrs}><span><b>${esc(label)}</b><small>${esc(hint)}</small></span></label>`;
    const names=list=>`<details><summary>Show names</summary><ul>${list.map(n=>'<li>'+esc(n)+'</li>').join('')}</ul></details>`;
    const route={in1:'Input 1',in2:'Input 2',stereo:'Stereo',mix:'Both inputs',guitar:'Guitar'}[mix?.route]||'Current input';
    const amount=(count,label)=>label+' '+count+' preset'+(count===1?'':'s');
    const notes=[];
    if (mix && !mix.changed)notes.push('This mix already matches your controls.');
    if (identical)notes.push(identical+' identical '+(identical===1?'preset stays':'presets stay')+' as saved.');
    if (skipped)notes.push(skipped+' invalid or built-in '+(skipped===1?'entry skipped.':'entries skipped.'));
    const panel=Studio.sheet('Review backup',`
      <p class="backupSource">${esc(file.name)}</p>
      ${mix?.changed?option('restoreMix','Preview the mix',fmtDb(mix.gain)+' · '+route+' · Effects '+(mix.enabled?'on':'off')+
        '. '+(state.dirty?'Replaces your current preview. Undo brings it back. ':'')+'Apply to keep it. Mute stays as set.','checked'):''}
      ${additions.length?option('restoreNew',amount(additions.length,'Add'),capacity?'New presets save immediately.':'Preset library full. Make space before importing.',
        capacity?'checked':'disabled')+names(additions):''}
      ${replacements.length?option('restoreReplace',amount(replacements.length,'Replace'),
        'Overwrites saved presets with matching names immediately. Revert only affects the mix.')+names(replacements):''}
      ${notes.length?'<p class="backupNotes">'+notes.join(' ')+'</p>':''}
      <div class="sheetActions"><button class="btn" data-cancel autofocus>Cancel</button>
        <button class="btn white" id="restoreConfirm">Restore selected</button></div>`,'backupSheet');
    if(!panel)return;
    const {el,close}=panel;
    const selected=id=>!!$('#'+id,el)?.checked;
    const confirm=$('#restoreConfirm',el);
    const update=()=>{
      confirm.disabled=!['restoreMix','restoreNew','restoreReplace'].some(selected);
      confirm.textContent=selected('restoreReplace')?'Restore and replace':selected('restoreNew')?'Restore selected':'Preview mix';
      if (confirm.disabled)confirm.textContent='Restore selected';
      confirm.classList.toggle('overwriting',selected('restoreReplace'));
    };
    el.onchange=update;
    update();
    confirm.onclick=async()=>{
      if (confirm.disabled || actionBusy)return;
      const previewSound=selected('restoreMix'),addPresets=selected('restoreNew'),replacePresets=selected('restoreReplace');
      close();
      await action(async()=>{
        const before=JSON.stringify(cur);
        const s=await api('/api/restore',{data,previewSound,addPresets,replacePresets,expectedRevision:plan.revision,
          expectedDeviceId:state.deviceId,expectedSettings:state.current});
        takeState(s);
        if (before!==JSON.stringify(cur)){
          undoStack.push(before);if(undoStack.length>100)undoStack.shift();
          redoStack.length=0;renderStatus();
        }
        if(previewSound)go('mic');
        const message=s.restored?amount(s.restored,'Saved')+'. ':'';
        toast(message+(previewSound?(s.dirty?'Previewing the mix. Apply to keep it.':'Back to your applied mix.'):''),6000);
      });
    };
  }
  function init(){
    const nav=$('#settingsNav'), help=$('#guidePage');
    nav.onclick=e=>{
      const dest=e.target.closest('[data-jump]')?.dataset.jump;
      if(dest)jump(dest);
    };
    const search=$('#helpSearch');
    topics=$$('#guideTopics details').map(el=>({el,haystack:fold(el.textContent+' '+(el.dataset.search||''))}));
    search.oninput=filter;
    search.onkeydown=e=>{
      if(e.isComposing)return;
      if(e.key==='Escape' && search.value){e.preventDefault();resetSearch();return;}
      if(!['ArrowDown','Enter'].includes(e.key))return;
      const first=topics.find(item=>!item.el.hidden)?.el;
      if(!first)return;
      e.preventDefault();
      if(e.key==='Enter')first.open=true;
      mark(first,$('summary',first));
    };
    $('#helpClear').onclick=()=>{resetSearch();search.focus();};
    help.onclick=e=>{
      const b=e.target.closest('[data-guide]');
      if(!b || actionBusy || $('.modal'))return;
      const dest=b.dataset.guide;
      if(dest==='route')jump(state.live?.active?'cable':'mic');
      else if(dest==='level'||dest==='check'||dest==='lab'){
        go('mic');
        const btn=$('#'+({level:'autoLevelBtn',check:'voiceCheckBtn',lab:'voiceLabBtn'})[dest]);
        if(btn.disabled){jump('mic');toast('Check your connection and mute status first.');return;}
        btn.click();
      }else if(dest==='home')go('home');
      else if(dest==='delay')Studio.delayDetails();
      else if(dest==='find')$('#findAction').click();
      else if(Object.hasOwn(targets,dest) && dest!=='mic')effect(dest);
      else jump(dest);
    };
    document.addEventListener('keydown',keydown,true);
    if(window.chrome?.webview)for(const item of $$('[data-native-key]'))item.hidden=false;
    filter();
  }
  return {init,sync,jump,effect,reviewBackup,reserved,shortcutHints,snapshotHint};
})();
