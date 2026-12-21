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
    ['Rust Live','engine'],['Protected mode','settings'],['Input device and headphones','settings'],['Tune guitar','guitar']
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
    $('#deskPage').textContent=TITLES[id];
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
    $('#deskRoot').onclick=$('#deskBrand').onclick=()=>go('home');
    $('#deskCommands').onclick=()=>$('#findAction').click();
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
    document.addEventListener('keydown',e=>{
      if(e.defaultPrevented || e.repeat || !state || capturingHotkey || actionBusy || $('.modal') ||
          e.target.closest('input,textarea,select,[contenteditable],[role=slider]'))return;
      if(menu.matches(':popover-open')) return;
      if(e.key==='F9' && !e.ctrlKey && !e.altKey && matchMedia('(min-width:1101px)').matches) {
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
    $('#homeLinks').innerHTML=Object.entries({eqPanel:'Equalizer',inputPanel:'Input',cleanupPanel:'Cleanup',dynamicsPanel:'Dynamics',tonePanel:'Tone',effectsPanel:'Effects'}).map(([id,title],i)=>
      `<button data-section="${id}">${sectionIcon(i)}${title}</button>`).join('');
    $('#homeLinks').onclick=e=>{ const id=e.target.closest('[data-section]')?.dataset.section; if(id) Studio.jump(id); };
    $('#deskFilters').onclick=e=>{
      if (!e.target.dataset.filter) return;
      filter=e.target.dataset.filter;
      for(const btn of $$('#deskFilters button'))btn.setAttribute('aria-pressed',String(btn===e.target));
      sync();
    };
  }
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
  function favorites(choice=selected()){
    const presets=Studio.voicePresets(state.presets);
    const all=presets.map((p,i)=>({p,i,id:JSON.stringify([!!p.builtin,p.name])}));
    const active=choice?.id;
    const key=JSON.stringify([all.map(({p,id})=>[id,p.settings.bass?.gain,p.settings.presence?.gain]),active,[...stars]]);
    if(key!==lastPins){
      lastPins=key;
      const rail=$('#railPins');
      const pins=all.filter(({id})=>stars.has(id));
      rail.hidden=!pins.length;
      rail.innerHTML=pins.length?'<div class="deskGroup">Favorites</div>'+pins.map(({p,i})=>
        `<button data-fav="${i}" title="Preview ${esc(p.name)}">${presetIcon(p,"mic",i)}<span>${esc(p.name)}</span></button>`).join(''):'';
      for(const btn of $$('[data-fav]',rail))btn.onclick=()=>preview(all[+btn.dataset.fav].p);
    }
    if(page!=='home' || key+filter===lastHome) return;
    lastHome=key+filter;
    const chosen=all.filter(({p,id})=>filter==='star'?stars.has(id):filter==='custom'?!p.builtin:true);
    if(filter==='all') chosen.sort((a,b)=>Number(stars.has(b.id))-Number(stars.has(a.id)));
    const rows=$('#deskRows');
    rows.innerHTML=chosen.map(({p,i,id})=>`<div class="deskRow" data-index="${i}">
      <button class="deskPreview" aria-label="Preview ${esc(p.name)}" aria-pressed="${id===active}">
        <span>${presetIcon(p,"mic",i)}<b>${esc(p.name)}</b>${id===active?glyph("done"):""}</span>
        <span>${p.builtin?"Factory":"Saved"}</span>
        <span>${fmtDb(p.settings.bass.gain)}</span><span>${fmtDb(p.settings.presence.gain)}</span>
      </button>
      <button class="deskStar" aria-label="Favorite ${esc(p.name)}" aria-pressed="${stars.has(id)}" title="${stars.has(id)?"Remove from favorites":"Add to favorites"}">${glyph("star")}</button></div>`).join('') ||
      `<div class="deskEmpty">${filter==="star"?"Use the star beside a preset to keep it here.":"Save your first sound in Microphone."}</div>`;
    rows.onclick=e=>{
      const row=e.target.closest('[data-index]');
      if(!row)return;
      const {id,p}=all[+row.dataset.index];
      if (e.target.closest('.deskStar')){
        setFavorite(id,!stars.has(id));
        favorites();
        ($('.deskRow[data-index="'+row.dataset.index+'"] .deskStar') || $('#deskFilters [aria-pressed=true]')).focus({preventScroll:true});
      } else preview(p);
    };
  }
  function preview(p){
    const list=p.builtin?'#micBuiltins':'#micCustom';
    const btn=$$(list+' .pitem').find(b=>b.textContent===p.name);
    if(!btn)return;
    go('mic');btn.click();Studio.jump('eqPanel');
    Studio.revealPreset();
  }
  const editTools=['saveState','latChip','undoBtn','redoBtn','abBtn','revertBtn','applyBtn'];
  function showEditTools() {
    const hide=page==='soundboard'||page==='sound'||(page==='home'&&!state?.dirty&&!bypass&&!previewFailure);
    for (const id of editTools) {
      const control=document.getElementById(id);
      if (control.hidden!==hide) control.hidden=hide;
    }
  }
  function sync(){
    if(!state || !cur) return;
    syncTools();
    if (page==='home') showEditTools();
    if (page==='mic'||page==='guitar') return;
    const choice=selected();
    favorites(choice);
    if (page!=='home') return;
    $('#deskTone').textContent=choice?.name || 'Custom sound';
    const coords=Array.from({length:151},(_,i)=>[i*2,clamp(35-responseAt(fOf(i,150))*2.25,2,68).toFixed(1)]);
    const path='M'+coords.map(pair=>pair.join(',')).join('L');
    $('#deskLine').setAttribute('d',path);
    $('#deskArea').setAttribute('d',path+'L300,70H0Z');
    const fx=['lowcut','denoise','gate','hicut','warmth','deesser','comp','limiter'];
    const active=fx.filter(k=>cur[k]?.on).length;
    $('#deskCount').textContent=active+' / '+fx.length;
    $('#deskRing').style.setProperty('--portion',(active/fx.length)*360+'deg');
    const label=state.live?.active?'Rust Live':micConnected()?'Direct mic':'Disconnected';
    const ctx=!cur.enabled||bypass?'Bypassed':cur.mute?'Muted':state.dirty?(state.live?.protected?'Draft':'Preview'):'';
    $('#deskEngine').textContent=state.live?.active?'Rust Live · '+LiveEngine.status().label:ctx?label+' · '+ctx:label;
  }
  return {init,visit,arrive,sync,valid,rename,forget,restore:name=>setFavorite(JSON.stringify([false,name]),true),presetIcon,commandIcon,sectionIcon};
})();