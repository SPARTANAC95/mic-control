'use strict';

// Navigation is local to the window. Switching pages never opens a device,
// makes a copy of the live settings or applies a draft.
const Desk = (() => {
  const paths = {
    wave:'M3 10v4m4-9v14m5-17v20m5-16v12m4-8v4',
    plus:'M5 12h14M12 5v14', close:'m6 6 12 12M18 6 6 18',
    back:'M20 12H4m7-7-7 7 7 7', forward:'M4 12h16m-7-7 7 7-7 7', chevron:'m9 6 6 6-6 6',
    open:'m6 18 12-12M7 6h11v11', focus:'M5 4h14q2 0 2 2v12q0 2-2 2H5q-2 0-2-2V6q0-2 2-2M9 4v16',
    command:'M9 15h6V9H9Zm0-6H6a3 3 0 1 1 3-3v12a3 3 0 1 1-3-3h12a3 3 0 1 1-3 3V6a3 3 0 1 1 3 3Z',
    search:'M17 10.5a6.5 6.5 0 1 1-13 0 6.5 6.5 0 1 1 13 0Zm-2 5 6 6',
    home:'m3 10 9-7 9 7v10h-6v-7H9v7H3Z',
    mic:'M9 6a3 3 0 1 1 6 0v6a3 3 0 1 1-6 0ZM5 11v1a7 7 0 0 0 14 0v-1m-7 8v3m-4 0h8',
    guitar:'m12 10 7-7 2 2-7 7m-2-2c-3-3-5-1-5 1 0 1-4 1-4 5 0 3 2 5 5 5 4 0 4-4 5-4 2 0 4-2 1-5M8 14l2 2M16 5l1 1m1 1 1 1',
    soundboard:'M4 4h6v6H4zm10 0h6v6h-6zM4 14h6v6H4zm10 0h6v6h-6z',
    sound:'M3 11a9 9 0 0 1 18 0v7q0 2-2 2h-3v-8h5m-18 0h5v8H5q-2 0-2-2z',
    settings:'M9 4l1-2h4l1 2 2 1 2-.3 2 3-1 2v4l1 2-2 3-2-.3-2 1-1 2h-4l-1-2-2-1-2 .3-2-3 1-2v-4l-1-2 2-3 2 .3ZM15.5 12a3.5 3.5 0 1 1-7 0 3.5 3.5 0 1 1 7 0Z',
    help:'M4 5q4-2 8 0 4-2 8 0v15q-4-2-8 0-4-2-8 0Zm8 0v15',
    lab:'M8 3h8m-6 0v7L4 19q-1 2 2 2h12q3 0 2-2l-6-9V3m-6 11h8',
    engine:'M6 6h12v12H6zM9 3v3m6-3v3M9 18v3m6-3v3M3 9h3m-3 6h3m12-6h3m-3 6h3M10 10h4v4h-4z',
    check:'M3 12h4l3-8 4 16 3-8h4',
    eq:'M5 4v5m0 4v7m7-16v10m0 4v2m7-16v3m0 4v9M3 9h4v4H3zm7 5h4v4h-4zm7-7h4v4h-4z',
    star:'m12 3 2.8 5.7 6.2.9-4.5 4.4 1.1 6.2-5.6-3-5.6 3 1.1-6.2L3 9.6l6.2-.9Z',
    compare:'M12 2v20M9 5H5a2 2 0 0 0-2 2v10a2 2 0 0 0 2 2h4M15 5h4a2 2 0 0 1 2 2v10a2 2 0 0 1-2 2h-4',
    podcast:'M8 15a7 7 0 1 1 8 0M5 18A10 10 0 1 1 19 18M10 11a2 2 0 1 1 4 0 2 2 0 1 1-4 0Zm0 5h4l-1 6h-2Z',
    chat:'M4 4h16v13H9l-5 4zM8 9h8m-8 4h5',
    music:'M10 17a3 3 0 1 1-3-3h3V5l10-2v12a3 3 0 1 1-3-3h3M10 9l10-2',
    done:'m5 12 5 5 9-10'
  };
  const themes = {home:'slate',mic:'azure',guitar:'orange',soundboard:'violet',sound:'rose',settings:'slate',
    help:'slate',engine:'green',lab:'violet',check:'azure',wave:'azure',eq:'teal',podcast:'violet',chat:'orange',music:'rose'};
  const glyph = key => `<svg aria-hidden="true" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="${paths[key] || paths.wave}"/></svg>`;
  const sectionIcon = i => glyph(['eq','mic','wave','check','music','soundboard'][i]);
  const badge = (key,theme=themes[key])=>`<i aria-hidden="true" class="deskBadge ${theme}">${glyph(key)}</i>`;
  const presetIcon = (p,kind,i) => kind==='guitar' ? badge('guitar',['orange','rose','violet','azure'][i%4]) :
    !p.builtin ? badge('wave','teal') : badge(['podcast','mic','wave','chat','sound','music','eq','lab','check'][i%9],
    ['violet','azure','rose','orange','teal','green','slate','violet','azure'][i%9]);
  const commandIcons = new Map([
    ['EQ','eq'],['Input','mic'],['Cleanup','wave'],['Dynamics','check'],['Tone','music'],['Effects','soundboard'],
    ['Noise suppression','wave'],['Noise gate','engine'],['Hiss cut','eq'],['Low cut','eq'],['Compressor','check'],
    ['Limiter','check'],['De-esser','wave'],['Warmth','music'],['Voice Lab','lab'],['Voice check','check'],
    ['Rust Live','engine'],['Protected mode','settings'],['Tune guitar','guitar'],['Auto level','mic'],
    ['Headphones','sound'],['Input device','mic'],['Mute from anywhere','mic'],['Keyboard shortcuts','help'],
    ['Optional tools','soundboard'],['Plugins','eq'],['Backup and restore','settings'],['Repair and diagnostics','check'],
    ['Start with Windows','settings'],['Voice level history','wave']
  ]);
  function commandIcon(name,kind) {
    if (kind==='Page') return badge(Object.keys(TITLES).find(p=>TITLES[p]===name));
    if (kind==='Mic preset') return badge('podcast');
    if (kind==='Guitar preset') return badge('guitar');
    if (kind==='Sound mode') return badge('sound');
    return badge(commandIcons.get(name)||'eq');
  }
  let current=null, tabs=[], trail=[], cursor=-1, traversing=false, filter='all', lastHome='', lastPins='';
  const positions = new Map();
  const tones = new Map();
  function heading(id) {
    const title=id==='home'?'Sound library':tones.get(id)||TITLES[id];
    syncProp($('#title'),'textContent',title);
    syncProp($('#title'),'title',title);
  }
  function setTone(id,name) {
    tones.set(id,name||'Custom sound');
    if(id===page)heading(id);
  }
  let stars = new Set();
  const optional=['guitar','soundboard','sound'];
  const valid = key => typeof key==='string' && Object.hasOwn(TITLES,key) &&
    (!state || !optional.includes(key) || (key==='guitar' ? cur?.route==='guitar' : state.features?.[key]===true));
  let visibleTools;
  function syncTools(){
    const visible=optional.filter(valid).join('|');
    if(visible===visibleTools) return;
    visibleTools=visible;
    for(const id of optional){
      const enabled=valid(id);
      for(const el of $$(`[data-go="${id}"], [data-open="${id}"], [data-${id}-only]`)) el.hidden=!enabled;
      $(`[data-feature="${id}"]`)?.setAttribute('aria-checked', String(enabled));
    }
    $('#stGuitar').hidden=!valid('guitar');
    $('#stSound').hidden=!valid('sound');
    const board=$('[data-page=soundboard]');
    if(board.dataset.enabled!==String(valid('soundboard'))){
      board.dataset.enabled=String(valid('soundboard'));
      board.dispatchEvent(new Event('featurechange'));
    }
    // Forget disabled pages even when restored from a prior session or changed in another window.
    tabs=tabs.filter(valid);
    cursor=trail.slice(0,cursor+1).filter(valid).length-1;
    trail=trail.filter(valid);
    if(!valid(page)) go('mic');
    else renderTabs();
  }
  function renderTabs() {
    const strip=$('#deskTabs');
    const key=tabs.join('|');
    if (strip.dataset.pages!==key) {
      strip.dataset.pages=key;
      strip.innerHTML=tabs.map(id=>`<div class="deskTab" data-tab="${id}">
        <button class="deskSelect" aria-label="Show ${TITLES[id]} tab" title="${TITLES[id]}">${glyph(id)}<span>${TITLES[id]}</span></button>
        ${tabs.length>1?`<button class="deskClose" aria-label="Close ${TITLES[id]} tab">${glyph("close")}</button>`:""}</div>`).join('');
      store.set('deskTabs',tabs);
    }
    for(const tab of strip.children){
      const active=tab.dataset.tab===current;
      tab.classList.toggle('chosen',active);
      const control=$('.deskSelect',tab);
      if (active) control.setAttribute('aria-current','page'); else control.removeAttribute('aria-current');
      if (active) tab.scrollIntoView({block:'nearest',inline:'nearest'});
    }
    $('#deskBack').disabled=cursor<=0;
    $('#deskForward').disabled=cursor>=trail.length-1;
  }
  function visit(id){
    if(current) positions.set(current,$('#scroll').scrollTop);
    if(!traversing && current!==id) {
      trail.splice(cursor+1);
      trail.push(id); if(trail.length>60) trail.shift();
      cursor=trail.length-1;
    }
    current=id;
    if(!tabs.includes(id)) tabs.push(id);
    renderTabs();
  }
  function arrive(id){
    $('#scroll').scrollTo({top:positions.get(id)||0,behavior:'instant'});
    if (page!=='home' || !state) showEditTools();
    if (state) sync();
  }
  function step(direction){
    const target=cursor+direction;
    if(target<0 || target>=trail.length) return;
    cursor=target;
    traversing=true;
    try { go(trail[target]); } finally { traversing=false; }
  }
  function remove(id) {
    const at=tabs.indexOf(id);
    if(at<0 || tabs.length<2) return;
    tabs.splice(at,1);
    if(current===id) go(tabs[Math.min(at,tabs.length-1)]);
    else renderTabs();
    $('.deskTab.chosen .deskSelect')?.focus({preventScroll:true});
  }
  function toggleFocus() {
    const on=document.body.classList.toggle('deskFocus');
    $('#deskFocus').setAttribute('aria-pressed',String(on));
    $('#deskFocus').title=on?'Show sidebar (F9)':'Focus mode (F9)';
    requestAnimationFrame(()=>{ if(cur) draw(); });
  }
  function init(){
    const saved=store.get('deskTabs',['home','mic']);
    tabs=Array.isArray(saved)?[...new Set(saved.filter(valid))]:['home','mic'];
    const pinned=store.get('deskStars',[]);
    if(Array.isArray(pinned)) stars=new Set(pinned.filter(v=>typeof v==='string').slice(0,512));
    for (const item of $$('[data-glyph]')) item.innerHTML=glyph(item.dataset.glyph);
    for (const item of $$('[data-badge]')) item.outerHTML=badge(item.dataset.badge);
    for (const item of $$('.rail .nav')){
      const key=item.dataset.go;
      item.insertAdjacentHTML('afterbegin',badge(key));
      item.title=TITLES[key];
    }
    $('#deskTabs').onclick=e=>{
      const tab=e.target.closest('[data-tab]');
      if(!tab) return;
      if(e.target.closest('.deskClose')) remove(tab.dataset.tab);
      else go(tab.dataset.tab);
    };
    $('#deskTabs').onauxclick=e=>{ if(e.button===1)remove(e.target.closest('[data-tab]')?.dataset.tab); };
    $('#deskBack').onclick=()=>step(-1);
    $('#deskForward').onclick=()=>step(1);
    $('#deskFocus').onclick=toggleFocus;
    $('#deskBrand').onclick=()=>go('home');
    $('#deskSettings').onclick=()=>go('settings');
    const menu=$('#pageList');
    menu.innerHTML=Object.keys(TITLES).map(id=>`<button data-open="${id}">${badge(id)}${TITLES[id]}</button>`).join('');
    menu.addEventListener('beforetoggle', e=>{
      if(e.newState!=='open')return;
      const rect=$('#openPage').getBoundingClientRect();
      menu.style.left=Math.max(6,Math.min(rect.left,innerWidth-205))+'px';
      menu.style.top=rect.bottom+4+'px';
    });
    menu.onclick=e=>{
      const id=e.target.closest('[data-open]')?.dataset.open;
      if(!valid(id))return;
      menu.hidePopover();go(id);$('.deskTab.chosen .deskSelect')?.focus();
    };
    const input=$('#presetSearch');
    document.addEventListener('keydown',e=>{
      if(e.defaultPrevented || e.repeat || e.isComposing || !state || capturingHotkey || actionBusy || $('.modal') ||
          e.target.closest?.('input,textarea,select,[contenteditable],[role=slider]'))return;
      if(menu.matches(':popover-open')) return;
      if(page==='home' && e.key==='/' && !e.altKey && !e.ctrlKey && !e.metaKey) {
        e.preventDefault();input.focus();input.select();
        if(matchMedia('(max-height:720px), (max-width:760px)').matches)input.scrollIntoView({block:'center'});
      }
      if(e.key==='F9' && !e.ctrlKey && !e.altKey && !e.metaKey && !e.shiftKey && matchMedia('(min-width:1101px)').matches) {
        e.preventDefault();toggleFocus();
      }
      if(e.altKey && !e.ctrlKey && !e.metaKey && !e.shiftKey && ['ArrowLeft','ArrowRight'].includes(e.key)){
        e.preventDefault();step(e.key==='ArrowLeft'?-1:1);
      }
    });
    $('#deskDevice').onclick=()=>{go('settings');$('#deviceSel').scrollIntoView({block:'center'});$('#deviceSel').focus();};
    for (const btn of $$('#deskHome [data-tool]')) btn.onclick=()=>{go('mic');$('#'+btn.dataset.tool).click();};
    $('#deskSound').onclick=()=>Studio.jump('eqPanel');
    $('#deskFX').onclick=()=>Studio.jump('cleanupPanel');
    $('#deskDelay').onclick=()=>Studio.delayDetails();
    input.oninput=()=>favorites();
    input.onkeydown=e=>{
      if(e.isComposing || e.ctrlKey || e.metaKey || e.altKey)return;
      if(e.key==='Escape' && input.value) {
        e.preventDefault();input.value='';favorites();
      } else if(e.key==='Enter' || e.key==='ArrowDown') {
        e.preventDefault();
        const first=$('.deskPreview');
        if(e.key==='Enter')first?.click();else first?.focus();
      }
    };
    $('#deskRows').onkeydown=e=>{
      if(!['ArrowUp','ArrowDown','ArrowRight','Escape'].includes(e.key) || e.altKey || e.ctrlKey || e.metaKey || e.isComposing)return;
      const item=e.target.closest('.deskRow');
      if(!item)return;
      e.preventDefault();
      if(e.key==='ArrowRight'){
        if(!e.repeat)item.querySelector('.deskCompare').click();
        return;
      }
      const next=e.key==='ArrowUp'?item.previousElementSibling:item.nextElementSibling;
      if(e.key==='Escape'||(!next && e.key==='ArrowUp'))input.focus();
      else next?.querySelector(e.target.matches('.deskStar')?'.deskStar':e.target.matches('.deskCompare')?'.deskCompare':'.deskPreview')?.focus();
    };
    $('#homeLinks').innerHTML=Object.entries({eqPanel:'Equalizer',inputPanel:'Input',cleanupPanel:'Cleanup',dynamicsPanel:'Dynamics',tonePanel:'Tone',effectsPanel:'Effects'}).map(([id,title],i)=>
      `<button data-section="${id}">${sectionIcon(i)}${title}</button>`).join('');
    $('#homeLinks').onclick=e=>{ const id=e.target.closest('[data-section]')?.dataset.section; if(id) Studio.jump(id); };
    $('#deskFilters').onclick=e=>{
      if(e.target.dataset.filter)filterBy(e.target.dataset.filter);
    };
  }
  function filterBy(mode) {
    filter=mode;
    for(const btn of $$('#deskFilters button'))syncAttr(btn,'aria-pressed',mode===btn.dataset.filter);
    favorites();
  }
  const keepMicLevel=p=>p.builtin && !p.fixedLevel;
  const withMicLevel=s=>({...s,gain:cur.gain,gate:{...s.gate,thresh:cur.gate.thresh}});
  function setFavorite(id,on) {
    if(on) stars.add(id); else stars.delete(id);
    store.set('deskStars',[...stars]);
  }
  function forget(name) {
    const id=JSON.stringify([false,name]);
    if (!stars.has(id)) return false;
    setFavorite(id,false);
    return true;
  }
  function rename(from,to) {
    const key=JSON.stringify([false,from]);
    if(stars.delete(key)) {
      stars.add(JSON.stringify([false,to]));
      store.set('deskStars',[...stars]);
    }
  }
  function selected() {
    const button=$('#micCustom .pitem[aria-pressed=true],#micBuiltins .pitem[aria-pressed=true]');
    if (!button) return null;
    const name=button.textContent;
    return {id:JSON.stringify([!!button.closest('#micBuiltins'),name]), name};
  }
  // Use the same transfer function and axis as the editor. A thumbnail
  // describes the preset's EQ, independent of live mute and A/B bypass.
  const shapes=new WeakMap();
  function shape(filters, steps) {
    const end=Math.min(300,xOf(FS*.49999,300));
    let path='';
    for(let i=0;i<=steps;i++){
      const x=end*i/steps;
      const y=clamp(35-responseAt(fOf(x,300),filters)*2.25,2,68);
      path+=(i?'L':'M')+x.toFixed(1)+','+y.toFixed(1);
    }
    return {path,end};
  }
  function signature(p) {
    let entry=shapes.get(p);
    if(entry?.rate!==FS) {
      entry={rate:FS,...shape(eqFilters(p.settings),48)};
      shapes.set(p,entry);
    }
    return `<svg class="toneShape" viewBox="0 0 300 70" preserveAspectRatio="none" aria-hidden="true">
      <path d="M0 35H300" stroke="#ffffff26" vector-effect="non-scaling-stroke"/>
      <path d="${entry.path}" fill="none" stroke="currentColor" stroke-width="1.65" stroke-linecap="round" vector-effect="non-scaling-stroke"/></svg>`;
  }
  const searchable=text=>text.toLowerCase().normalize('NFD').replace(/\p{Diacritic}/gu,'');
  let lastPresets,presetContent,marked,all=[];
  function favorites(choice=selected()){
    const presets=Studio.voicePresets(state.presets);
    if(lastPresets!==presets) {
      lastPresets=presets;
      // Server snapshots can have a new array but identical presets. Preserve
      // keyboard focus and the cached curves through those refreshes.
      const content=JSON.stringify(presets);
      if(content!==presetContent){
        presetContent=content;
        lastPins=lastHome='';
        all=presets.map((p,i)=>({p,i,id:JSON.stringify([!!p.builtin,p.name]),name:searchable(p.name)}));
      }
    }
    const active=choice?.id;
    const key=JSON.stringify([...stars]);
    if(key!==lastPins){
      lastPins=key;
      const rail=$('#railPins');
      const pins=all.filter(({id})=>stars.has(id));
      rail.hidden=!pins.length;
      rail.innerHTML=pins.length?'<div class="deskGroup">Favorites</div>'+pins.map(({p,i})=>
        `<button data-fav="${i}" title="Preview ${esc(p.name)}">${presetIcon(p,"mic",i)}<span>${esc(p.name)}</span></button>`).join(''):'';
      for(const btn of $$('[data-fav]',rail))btn.onclick=()=>preview(all[+btn.dataset.fav].p);
    }
    if(page!=='home')return;
    const query=searchable($('#presetSearch').value.trim());
    const signatureKey=JSON.stringify([key,filter,query,FS]);
    if(signatureKey===lastHome){
      // Gain changes may select or deselect a preset. Keep the user's
      // current row in place, including its keyboard focus.
      if(marked!==active){
        const old=$('.deskPreview[aria-pressed=true]');
        if(old)syncAttr(old,'aria-pressed',false);
        const index=all.find(entry=>entry.id===active)?.i;
        const next=index==null?null:$('.deskRow[data-index="'+index+'"] .deskPreview');
        if(next)syncAttr(next,'aria-pressed',true);
        marked=active;
      }
      return;
    }
    lastHome=signatureKey;
    marked=active;
    const parts=query.split(/\s+/);
    const chosen=all.filter(({p,id,name})=>(filter==='star'?stars.has(id):filter==='custom'?!p.builtin:true) &&
      parts.every(word=>name.includes(word)));
    if(filter==='all') chosen.sort((a,b)=>Number(stars.has(b.id))-Number(stars.has(a.id)));
    const rows=$('#deskRows');
    syncProp($('#presetCount'),'textContent',filter==='all'&&!query?'':chosen.length+' of '+all.length);
    rows.innerHTML=chosen.map(({p,i,id})=>`<div class="deskRow" data-index="${i}">
      <button class="deskPreview" aria-label="Preview ${esc(p.name)}" aria-pressed="${id===active}" title="${esc(p.hint || p.name)}">
        <span>${presetIcon(p,"mic",i)}<b>${esc(p.name)}</b>${glyph("done")}</span>
        <span>${signature(p)}</span>
        <span>${fmtDb(p.settings.bass.gain)}</span><span>${fmtDb(p.settings.presence.gain)}</span>
      </button>
      <button class="deskCompare" aria-label="Compare ${esc(p.name)} with current settings" aria-haspopup="dialog" aria-keyshortcuts="ArrowRight" title="Compare without changing your sound (→)">${glyph("compare")}</button>
      <button class="deskStar" aria-label="Favorite ${esc(p.name)}" aria-pressed="${stars.has(id)}" title="${stars.has(id)?"Remove from favorites":"Add to favorites"}">${glyph("star")}</button></div>`).join('') ||
      `<div class="deskEmpty">${query?"No presets match your search.":filter==="star"?"Use the star beside a preset to keep it here.":"Save your first sound in Microphone."}
        <button data-reset-list>Show all presets</button></div>`;
    rows.onclick=e=>{
      if(e.target.closest('[data-reset-list]')){
        const input=$('#presetSearch');
        input.value='';filterBy('all');input.focus();return;
      }
      const row=e.target.closest('[data-index]');
      if(!row)return;
      const {id,p}=all[+row.dataset.index];
      if(e.target.closest('.deskCompare')) {
        comparePresets(chosen,chosen.findIndex(entry=>entry.id===id));
      } else if (e.target.closest('.deskStar')){
        const nearby=row.nextElementSibling || row.previousElementSibling;
        setFavorite(id,!stars.has(id));
        favorites();
        const star=item=>item && $('.deskRow[data-index="'+item.dataset.index+'"] .deskStar');
        (star(row)||star(nearby)||$('[data-reset-list]')||$('#deskFilters [aria-pressed=true]')).focus({preventScroll:!!e.detail});
      } else preview(p);
    };
  }
  // Comparing is read-only. Only the explicit preview action below can
  // enter the normal preset path (including its undo and draft handling).
  function comparePresets(choices,index) {
    const single=choices.length===1;
    const panel=Studio.sheet('Compare presets',`
      <div class="comparePicker">
        <button class="btn" data-step="-1" aria-label="Previous preset" aria-keyshortcuts="ArrowLeft" title="Previous preset (←)" ${single?'hidden':''}>${glyph('back')}</button>
        <div aria-live="polite" aria-atomic="true"><strong id="compareName"></strong><span id="compareIndex"></span></div>
        <button class="btn" data-step="1" aria-label="Next preset" aria-keyshortcuts="ArrowRight" title="Next preset (→)" ${single?'hidden':''}>${glyph('forward')}</button>
      </div>
      <div class="compareBody">
        <svg class="comparePlot" viewBox="0 0 300 70" preserveAspectRatio="none" aria-label="Equalizer response" role="img" fill="none">
          <path d="M0 8H300M0 62H300M1 0V70M100 0V70M200 0V70M299 0V70" stroke="currentColor" opacity=".09"/>
          <path d="M0 35H300" stroke="currentColor" opacity=".24"/>
          <path class="proposed" stroke="currentColor" stroke-width="2" vector-effect="non-scaling-stroke"/>
          <path class="existing" stroke="currentColor" stroke-width="2" stroke-dasharray="5 4" vector-effect="non-scaling-stroke"/>
        </svg>
        <div class="homeAxis"><span>20 Hz</span><span>200 Hz</span><span>2 kHz</span><span>20 kHz</span></div>
        <table aria-label="Preset settings">
          <thead><tr><th scope="col">Control</th><th scope="col" class="existing">Current</th><th scope="col" class="proposed">Preset</th></tr></thead>
          <tbody></tbody>
        </table>
        <p id="compareNote"></p>
      </div>
      <div class="sheetActions"><button class="btn" data-cancel>Close</button><button class="btn white" data-preview></button></div>`,'homeCompare');
    if(!panel)return;
    const {el,close}=panel;
    function draw(step=0) {
      index=(index+step+choices.length)%choices.length;
      const {p}=choices[index], s=p.settings, keep=keepMicLevel(p);
      const candidate=keep?withMicLevel(s):s;
      const off=bypass||!cur.enabled;
      const name=$('#compareName',el);
      name.textContent=name.title=p.name;
      $('#compareIndex',el).textContent=single?'':(index+1)+' of '+choices.length;
      $('.comparePlot',el).setAttribute('aria-label','Equalizer curves for '+$('#deskTone').textContent+' and '+p.name);
      $('.comparePlot .existing',el).setAttribute('d',$('#deskLine').getAttribute('d'));
      $('.comparePlot .proposed',el).setAttribute('d',shape(eqFilters(candidate),150).path);
      const fields=[
        ['Input gain',v=>fmtDb(v.gain)],
        ['Gate threshold',v=>v.gate.on?fmtDb(v.gate.thresh):'Off'],
        ['Bass',v=>fmtDb(v.bass.gain)],
        ['Presence',v=>fmtDb(v.presence.gain)],
        ['Noise filter',v=>{
          const noise=v.denoise;
          if(!noise.on)return 'Off';
          const model=NOISE_MODELS.find(m=>m.value===noise.model)?.label||'On';
          const strength=noise.model==='rnnoise'&&NOISE_STRENGTHS.find(m=>m.value===noise.strength)?.label;
          return strength?model+' · '+strength:model;
        }],
        ['Compressor',v=>v.comp.on?v.comp.ratio.toFixed(1)+':1':'Off'],
        ['Limiter',v=>v.limiter.on?fmtDb(v.limiter.ceiling):'Off']
      ];
      $('tbody',el).innerHTML=fields.map(([control,value])=>{
        const from=off?'Off':value(cur), to=value(candidate);
        return `<tr><th scope="row">${control}</th><td>${from}</td><td class="${from!==to?'changed':''}">${to}</td></tr>`;
      }).join('');
      const note=$('#compareNote',el);
      const delta=candidate.gain-(off?0:cur.gain);
      note.classList.toggle('caution',Math.abs(delta)>=6);
      note.textContent=off?'Processing resumes with '+fmtDb(candidate.gain)+' gain.':
        keep?'Keeps your input gain and gate threshold.':
        delta?'Input gain changes by '+fmtDb(delta)+'.':'Restores the preset’s input gain and gate settings.';
      $('[data-preview]',el).textContent=state.live?.protected?'Use in draft':'Preview preset';
    }
    for(const btn of $$('[data-step]',el))btn.onclick=()=>draw(+btn.dataset.step);
    el.addEventListener('keydown',e=>{
      if(single||e.altKey||e.metaKey||e.ctrlKey||!['ArrowLeft','ArrowRight'].includes(e.key))return;
      e.preventDefault();draw(e.key==='ArrowRight'?1:-1);
    });
    $('[data-preview]',el).onclick=()=>{close();preview(choices[index].p);};
    draw();
  }
  function preview(p){
    const list=p.builtin?'#micBuiltins':'#micCustom';
    const btn=$$(list+' .pitem').find(b=>b.textContent===p.name);
    if(!btn)return;
    go('mic');btn.click();Studio.jump('eqPanel');
    Studio.revealPreset();
  }
  const editTools=['reviewChanges','latChip','undoBtn','redoBtn','abBtn','revertBtn','applyBtn'];
  function showEditTools() {
    const hide=page==='soundboard'||page==='sound'||(['home','settings','help'].includes(page)&&!state?.dirty&&!bypass&&!previewFailure);
    for (const id of editTools) {
      const control=document.getElementById(id);
      if (control.hidden!==hide) control.hidden=hide;
    }
  }
  const effects={lowcut:'Low cut',denoise:'Noise suppression',gate:'Gate',hicut:'High cut',
    warmth:'Warmth',deesser:'De-esser',comp:'Compressor',limiter:'Limiter'};
  function homeProcessing() {
    const live=state.live?.active, rate=currentDevice()?.rate;
    const health=state.directHealth?.status;
    const connected=micConnected()&&!['recovering','disconnected'].includes(health);
    const label=misses?'Checking connection…':live?'Rust Live · '+LiveEngine.status().label:pendingMuteLabel||(
      !connected ? cur.mute?'Mute unconfirmed':health==='recovering'?'Reconnecting':'Mic disconnected' :
      cur.mute?'Mic muted':'Mic unmuted');
    syncProp($('#deskEngine'),'textContent',label);
    syncAttr($('#deskEngine'),'data-mode',live?'cable':!connected||pendingMuteLabel?'offline':cur.mute?'muted':'on');

    const mix=state.live?.protected?state.applied:cur;
    const enabled=Object.keys(effects).filter(k=>mix[k]?.on && (k!=='denoise'||live||rate===48000)).map(k=>effects[k]);
    if(Object.keys(BANDS).some(k=>mix[k].gain))enabled.push('Equalizer');
    for(const slot of mix.rack)if(slot.on)enabled.push(catalog[slot.plugin]?.name||'Rack effect');
    const incomplete=!live&&(!state.apo.plugins||state.apo.missingPlugins?.length||state.crashGuard?.length);
    const summary=bypass?'Bypassed':!mix.enabled?'Effects off':!live&&!connected?'Edit effects':incomplete?'Check effects':
      enabled.length?enabled.length+(enabled.length===1?' effect':' effects'):'Edit effects';
    syncProp($('#deskCount'),'textContent',summary);
    const detail=!mix.enabled||bypass?summary:enabled.join(' · ');
    syncProp($('#deskFX'),'title',detail?detail+' — Open processing controls':'Open processing controls');
    syncAttr($('#deskFX'),'aria-label',summary+'. Open processing controls');

    // While editing, the main toolbar already provides a delay breakdown.
    const delay=$('#deskDelay'), available=!!(!live&&connected&&rate&&cur.enabled&&!bypass&&!state.dirty&&!previewFailure);
    syncProp(delay,'hidden',!available);
    if(available){
      const ms=effectsDelay()+' ms';
      syncProp(delay,'textContent',ms);
      syncAttr(delay,'aria-label','Inspect processing delay, '+ms);
    }
  }
  let currentFilters;
  function sync(){
    if(!state || !cur) return;
    syncTools();
    if (['home','help','settings'].includes(page)) showEditTools();
    if (page==='mic'||page==='guitar') return;
    const choice=selected();
    favorites(choice);
    if (page!=='home') return;
    const tone=choice?.name || 'Custom sound';
    syncProp($('#deskTone'),'textContent',tone);
    syncProp($('#deskSound'),'title',tone+' — Open the microphone equalizer');
    if(currentFilters!==coefs) {
      currentFilters=coefs;
      const {path,end}=shape(coefs,150);
      syncAttr($('#deskLine'),'d',path);
      syncAttr($('#deskArea'),'d',path+'L'+end+',70H0Z');
    }
    homeProcessing();
    const held=state.live?.protected;
    syncProp($('#deskState'),'textContent',previewFailure?'Review edits':bypass?'Bypassed':state.dirty?
      (held?'Draft · not live':'Preview · unsaved'):ownsDraft?'Restoring…':'Saved sound');
    $('#deskState').classList.toggle('pending',!!(state.dirty||previewFailure||bypass||ownsDraft));
    syncProp($('#deskGain'),'textContent',fmtDb(cur.gain));
    syncAttr($('#deskGain'),'aria-label',held&&state.dirty?
      'Edit draft gain, '+fmtDb(cur.gain)+'. Saved gain '+fmtDb(state.applied.gain):'Set exact input gain, '+fmtDb(cur.gain));
    syncProp($('#presetHelp'),'textContent',held?'Select a preset to edit a draft. Apply sends it to your mic.':
      'Select a name to preview. Compare leaves your sound unchanged.');
    const auto=$('[data-tool=autoLevelBtn]');
    syncProp(auto,'disabled',$('#autoLevelBtn').disabled || !!(state.live?.active || held));
  }
  return {init,visit,arrive,sync,valid,setTone,heading,rename,forget,restore:name=>setFavorite(JSON.stringify([false,name]),true),presetIcon,commandIcon,sectionIcon,keepMicLevel,withMicLevel};
})();
