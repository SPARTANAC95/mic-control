// The studio surface shares the app's preview, undo and mute paths. It never opens a second audio device.
const Studio = (() => {
  const colors = ['#71e4ba','#7bbeff','#b8a4ff','#ff95a7','#ffc478'];
  const labels = ['Bass','Low mids','Presence','Sibilance','Air'];
  const sections = {eqPanel:'EQ', inputPanel:'Input', cleanupPanel:'Cleanup', dynamicsPanel:'Dynamics', tonePanel:'Tone', effectsPanel:'Effects'};
  const fragments = new Map();
  const memory = new Map();
  const fields = new Map();
  const names = {
    gain:'Input gain',enabled:'All effects',route:'Input routing',lowcut:'Low cut',hicut:'High cut',
    denoise:'Noise suppression',gate:'Noise gate',warmth:'Warmth',deesser:'De-esser',comp:'Compressor',
    limiter:'Limiter',rack:'Effects',guitar:'Guitar',strength:'Strength',model:'Model',attack:'Attack'
  };
  function fieldLabel(path, label) {
    if (path==='gain') return names.gain;
    const keys=path.split('.');
    const last=keys.pop(), first=keys.map(k=>BANDS[k]?.label || names[k] || k);
    if (last!=='on') first.push(label || names[last] || last);
    return first.join(' · ');
  }
  function sheet(title, contents, className) {
    if (!cur || actionBusy || $('.modal')) return;
    const el=document.createElement('dialog'), previous=document.activeElement;
    el.className='modal studioSheet '+className;
    el.setAttribute('aria-labelledby','sheetTitle');
    el.innerHTML=`<h2 id="sheetTitle">${esc(title)}</h2>${contents}`;
    document.body.append(el);
    const close=()=>{
      el.close(); el.remove(); $('.app').inert=false;
      if(previous?.isConnected)previous.focus({preventScroll:true});
    };
    el.oncancel=e=>{e.preventDefault();close();};
    el.onclick=e=>{
      if (e.target.closest('[data-cancel]')) return close();
      if (e.target!==el) return;
      const r=el.getBoundingClientRect();
      if (e.clientX<r.left || e.clientX>r.right || e.clientY<r.top || e.clientY>r.bottom) close();
    };
    $('.app').inert=true;
    el.showModal();
    return {el,close};
  }
  // Only real settings paths use direct entry. Plugin tables may be non-linear
  // and monitor levels are saved separately, so keep those on their own path.
  function bindNumber(el,spec) {
    if (!spec.path || spec.table || spec.quiet) return;
    fields.set(spec.path,spec);
    if(el.matches('[role=slider]')) {
      el.title='Drag to adjust. Click the value or press Enter to type. Double-click the ring to reset.';
      el.setAttribute('aria-keyshortcuts','Enter');
      return;
    }
    const label=fieldLabel(spec.path,spec.label);
    const open=()=>exact(spec.path);
    el.classList.add('exactValue');
    el.title='Type a value for '+label;
    el.setAttribute('role','button');
    el.setAttribute('aria-haspopup','dialog');
    el.setAttribute('aria-label','Set '+label);
    el.tabIndex=0;
    el.addEventListener('click',open);
    el.addEventListener('keydown',e=>{
      if((e.key==='Enter'||e.key===' ') && !e.repeat){e.preventDefault();open();}
    });
  }
  function exact(path) {
    const spec=fields.get(path);
    if(!spec || !cur || !state) return;
    const {min,max,fmt}=spec;
    const unit=fmt===fmtHz?'Hz':fmt===fmtMs?'ms':fmt===fmtDb||path==='gate.range'?'dB':'';
    const nudgeStep=spec.step ?? (unit==='ms' ? 0.1 : 1);
    const isInput=path==='gain'||path==='guitar.gain';
    const step=isInput?0.01:nudgeStep;
    const start=getPath(cur,path), saved=getPath(state.applied,path);
    const suffix=unit?' '+unit:'';
    const detail=unit==='Hz' && max>=1000?' You can also type '+(start/1000)+' kHz.':
      path==='gate.range'?' Enter a positive reduction. At 60 dB the gate mutes.':'';
    const panel=sheet(fieldLabel(path,spec.label),`
      <form id="valueForm" novalidate>
        <p id="valueHelp">${min} to ${max}${suffix}${isInput?' · Up to two decimals. Arrows adjust by 0.5 dB.':' in steps of '+step+suffix+'.'}${detail}</p>
        <div class="exactField">
          <button type="button" data-step="-1" aria-label="Decrease value">−</button>
          <label><input id="exactInput" inputmode="decimal" autocomplete="off" spellcheck="false" autofocus
            aria-labelledby="sheetTitle" aria-describedby="valueHelp valueError"><span>${unit}</span></label>
          <button type="button" data-step="1" aria-label="Increase value">+</button>
        </div>
        <p id="valueError" role="alert" hidden></p>
        <div class="valueOptions"><button type="button" id="useSaved" title="Copy the applied value into the field">Saved · ${esc(fmt(saved))}</button>
          ${spec.def===undefined || spec.def===saved?'':`<button type="button" id="useDefault">Default · ${esc(fmt(spec.def))}</button>`}</div>
        <div class="sheetActions"><button class="btn" type="button" data-cancel>Cancel</button>
          <button class="btn white" type="submit">${state.live?.protected?'Set draft':'Preview'}</button></div>
      </form>`,'numberSheet');
    if(!panel)return;
    const {el,close}=panel, input=$('#exactInput',el), error=$('#valueError',el);
    const feedback=text=>{
      error.textContent=text;
      error.hidden=!text;
      input.setAttribute('aria-invalid',String(!!text));
    };
    const fill=v=>{input.value=String(+v.toFixed(5));feedback('');input.focus();input.select();};
    fill(start);
    const parse=()=>{
      const text=input.value.trim().replace('−','-').replace(',','.');
      const match=/^([+-]?(?:\d+\.?\d*|\.\d+))\s*(kHz|k|Hz|dB|ms)?$/i.exec(text);
      if(!match)return NaN;
      const suffix=match[2]?.toLowerCase();
      if(unit==='Hz' && (suffix==='k'||suffix==='khz'))return Number(match[1])*1000;
      return suffix && suffix!==unit.toLowerCase()? NaN : Number(match[1]);
    };
    const nudge=dir=>{
      const v=parse();
      fill(clamp((Number.isFinite(v)?v:start)+dir*nudgeStep,min,max));
    };
    for(const button of $$('[data-step]',el))button.onclick=()=>nudge(+button.dataset.step);
    $('#useSaved',el).onclick=()=>fill(saved);
    const reset=$('#useDefault',el);
    if(reset)reset.onclick=()=>fill(spec.def);
    input.oninput=()=>feedback('');
    input.onkeydown=e=>{
      if(e.isComposing || e.ctrlKey || e.metaKey || e.altKey)return;
      if(e.key==='ArrowUp'||e.key==='ArrowDown'){e.preventDefault();nudge(e.key==='ArrowUp'?1:-1);}
    };
    $('#valueForm',el).onsubmit=e=>{
      e.preventDefault();
      const value=parse();
      const fail=text=>{feedback(text);input.focus();input.select();};
      if(!Number.isFinite(value)||value<min||value>max)return fail(`Enter a value from ${min} to ${max}${suffix}.`);
      const snapped=+(min+Math.round((value-min)/step)*step).toFixed(5);
      if(Math.abs(value-snapped)>1e-7 && value!==saved && value!==start)
        return fail(`Use steps of ${step}${suffix}. The nearest value is ${snapped}${suffix}.`);
      close();
      const next=value===saved||value===start?value:snapped;
      if(next===getPath(cur,path))return;
      setPath(cur,path,next);
      changed();
    };
  }
  function nudgeGain(direction) {
    if(!cur || actionBusy || $('.modal'))return;
    const spec=fields.get('gain');
    const next=clamp(+(cur.gain+direction*spec.step).toFixed(3),spec.min,spec.max);
    if(next===cur.gain)return;
    cur.gain=next; changed(spec);
    if(!['home','mic'].includes(page))toast('Input gain '+fmtDb(next)+' · Apply to save',1500);
  }
  // Only build the comparison on demand. Hardware switches and routing
  // owned by the guitar switch are independent of the Studio undo history.
  function review() {
    if(!state || !(state.dirty || previewFailure))return;
    const rows=[];
    const options={route:ROUTES,'denoise.model':NOISE_MODELS,'denoise.strength':NOISE_STRENGTHS};
    const describe=(value,path,spec)=>{
      if(spec)return spec.fmt(value);
      if(path==='gate.attack')return fmtMs(value);
      if(typeof value==='boolean')return value?'On':'Off';
      if(Array.isArray(value))return value.map(slot=>(catalog[slot.plugin]?.name||slot.plugin)+(slot.on?'':' (off)')).join(' → ')||'No effects';
      if(typeof value==='string')return options[path]?.find(item=>item.value===value)?.label || value;
      return String(value);
    };
    const walk=(saved,next,path)=>{
      if(saved===next || ['mute','guitar.mute','version','guitar.on'].includes(path))return;
      if(path==='route' && [saved,next].includes('guitar'))return;
      if(next && typeof next==='object' && !Array.isArray(next)) {
        for(const key of Object.keys(next))walk(saved[key],next[key],path?path+'.'+key:key);
        return;
      }
      if(Array.isArray(next) && soundKey(saved)===soundKey(next))return;
      const spec=fields.get(path), before=describe(saved,path,spec), after=describe(next,path,spec);
      rows.push({path,saved,label:fieldLabel(path,spec?.label),before,
        after:Array.isArray(next)&&before===after?after+' · Settings changed':after});
    };
    walk(state.applied,cur,'');
    const note=previewConflict?'Saved shows the latest saved mix. Return to Studio to use the latest mix or preview your edits.':
      previewFailure?'The engine could not confirm this preview.':
      state.live?.protected?'Protected mode holds these edits until you apply them.':
      bypass?'A/B is playing the original signal. Applying restores processing.':
      'Apply saves these edits. Restore one setting to keep the others.';
    const panel=sheet('Review changes',`<p>${note}</p>
      ${rows.length?`<div class="reviewList"><table><thead><tr><th>Setting</th><th>Saved</th><th>Edited</th><th></th></tr></thead>
      <tbody>${rows.map((row,i)=>`<tr><th scope="row">${esc(row.label)}</th><td>${esc(row.before)}</td><td>${esc(row.after)}</td>
        <td><button class="btn" data-restore="${i}" aria-label="Restore ${esc(row.label)}" title="Restore ${esc(row.label)}">Restore</button></td></tr>`).join('')}</tbody>
      </table></div>`:'<p>No settings differ from the saved mix.</p>'}
      <div class="sheetActions"><button data-cancel class="btn" autofocus>Back to editing</button>
      <button id="reviewApply" class="btn white" ${state.dirty&&!previewConflict?'':'disabled'}>Apply changes</button></div>`,'reviewSheet');
    if(!panel)return;
    const {el,close}=panel;
    for(const button of $$('[data-restore]',el))button.onclick=()=>{
      const row=rows[+button.dataset.restore];
      close();
      setPath(cur,row.path,clone(row.saved));
      changed();
      toast('Restored '+row.label+'.');
    };
    $('#reviewApply',el).onclick=()=>{close();apply();};
  }
  function openBand(key) {
    if(key==='lowcut' || key==='hicut') {
      jump('cleanupPanel');
      $('#'+key+'Ctl input').focus();
    } else if(Object.hasOwn(BANDS,key)) {
      jump('eqPanel');
      selectBand(key);
      $('.band-cell[data-key="'+key+'"] input').focus({preventScroll:true});
    }
  }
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
      bindNumber(value,{path:key+'.gain',label:'Gain',fmt:fmtDb,min:b.gain[0],max:b.gain[1],step:.5,def:0});
      bindNumber(freq,{path:key+'.freq',label:'Frequency',fmt:fmtHz,min:b.freq[0],max:b.freq[1]});
      for(const el of [value,freq])el.addEventListener('focus',()=>selectBand(key));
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
        } else if(e.key==='Enter'){e.preventDefault();exact(key+'.gain');}
      });
      slider.onfocus = () => selectBand(key);
      slider.onpointerdown = () => { newGesture(); selectBand(key); };
      slider.oninput = () => { cur[key].gain = +slider.value; changed(slider); };
      slider.ondblclick = () => { cur[key].gain=0; changed(); };
      addSync(update);
    });
  }
  function refresh() {
    if (!cur) return;
    for (const button of gainButtons) syncProp(button,'disabled',+button.dataset.boost<0?cur.gain<=-12:cur.gain>=24);
    const dev = currentDevice();
    const description = dev ? `${dev.adapter.replace(' USB Audio','')}  ·  ${dev.name}` : 'Choose input';
    const link = $('#deviceQuick span');
    if (link.textContent !== description) link.textContent = description;
    const label=dev?.channels===1 ? 'Mono input' : cur.route==='guitar' ? 'Mic on 1  /  Guitar on 2' : 'Input routing';
    $('#routeSeg').hidden=cur.route==='guitar';
    const heading=$('.routing-copy b');
    if (heading.textContent!==label) heading.textContent=label;
    syncProp($('#inputPanel'), 'title', '');
    syncProp($('#routeSeg'), 'title', $('#routeHint').textContent);
    syncProp($('#autoLevelBtn'), 'title', $('#levelInfo').textContent);
    tuner?.setGuitar?.(cur.route === 'guitar', cur.guitar.mute);
    const key = memory.size ? toneKey(cur) : '';
    const match = [preferredSnapshot, 'A', 'B'].find(id => memory.get(id)?.key === key);
    for (const letter of ['A','B']) {
      const group = $('#snap' + letter), saved = memory.get(letter), btn = $('.recall', group);
      const label = (saved ? 'Recall' : 'Capture') + ' snapshot ' + letter;
      const sig = label + (letter === match);
      if (group.dataset.sig === sig) continue;
      group.dataset.sig = sig;
      btn.setAttribute('aria-label', label);
      Guide.snapshotHint(letter);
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
    // Freeze what the user sees. A pending edit will be flushed before opening
    // the mic, while a protected draft is never part of the audible signal.
    const audible=(s,current=s.current)=>s.live?.protected?s.applied:current;
    const mix=audible(state,cur), held=state.live?.protected && state.dirty;
    const profile=$('#micBuiltins [aria-pressed=true], #micCustom [aria-pressed=true]')?.textContent;
    const dry=bypass || !mix.enabled || !micConnected() || state.live?.active;
    const path=state.live?.active?'Raw Windows mic · before Rust Live':!micConnected()?'Processing unavailable':
      mix.mute?'Mic muted':dry?'Processing off':held?'Saved sound':profile||'Custom sound';
    find('.check-device').textContent=[dev?.adapter,dev?.name,path,held?'Draft not applied':'',
      !dry && !level?fmtDb(mix.gain)+' gain':''].filter(Boolean).join('  ·  ');
    if (level && !dry) {
      const info=find('.check-level');
      info.hidden=false;
      const near=mix.gate.on && level.speech+mix.gain<mix.gate.thresh+4;
      const line=`Last Auto level · ${level.when.slice(0,10)}\nVoice ${fmtDb(level.speech)}FS before effects. Suggested ${fmtDb(level.gain)}. Current gain ${fmtDb(mix.gain)}.`;
      info.textContent=line+(near?'\nIf your distance and interface gain are unchanged, the gate may cut quiet words. Test with Noise gate off.':'');
      info.classList.toggle('caution',near);
    }
    let closed=false, session=null, audio=null, playId=0;
    const clips=new Map(), report=find('.check-results');
    let generation=0;
    const signature=(s,sound=audible(s),bypassed=s.bypass)=>{
      const d=s.devices?.find(device=>device.id===s.deviceId);
      return soundKey([s.deviceId,d?.rate,d?.channels,s.switchId,!!bypassed,!!s.monitor?.on,
        !!s.live?.active,!!s.live?.protected,!!s.apo?.detached,!!s.apo?.smartGate,!!s.apo?.error,
        !!s.apo?.hooked,!!s.apo?.micConnected,!!s.apo?.restartNeeded,sound]);
    };
    const expected=signature(state,mix,bypass);
    const matches=s=>!s.monitor?.on && !s.levelMeasuring && !s.voiceMeasuring && signature(s)===expected;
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
    function discard(keepGuard=false) {
      ++generation;
      report.hidden=true;
      const graph=find('canvas');
      graph.getContext('2d').clearRect(0,0,graph.width,graph.height);
      stopAudio();
      for (const url of clips.values()) URL.revokeObjectURL(url);
      clips.clear();
      if (!keepGuard) retainAudio('check',false);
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
      // A rejected or cancelled retry must not destroy a good comparison.
      if (run.id==null && clips.size===2) {
        for (const b of playback) b.disabled=false;
      } else discard();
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
      stopAudio();
      for (const b of playback) b.disabled=true;
      const run=session={keep:!!(stream?.active || micOpening),recorders:[]};
      retainAudio('check',true);
      button.textContent='Cancel'; say('Opening the selected microphone…');
      try {
        await flushPreview();
        if (session!==run) return;
        if (cur.mute && micConnected()) throw Error('Your mic is muted. Unmute it when ready.');
        const before=await api('/api/state');
        if (session!==run) return;
        if (!dev || !matches(before))
          throw Error('Mic settings changed. Close Voice check and reopen it.');
        const opening=ensureMic();
        run.request=micRequest;
        const ok=await opening;
        if (session!==run) return;
        if (!ok) throw Error('Check microphone access and the selected input.');
        run.lost=cancelRecording=()=>abort(run,'Microphone disconnected. Please try again.');
        // A permission prompt or device startup can outlive a settings change.
        const ready=await api('/api/state',undefined,2000);
        if (session!==run) return;
        if (!matches(ready)) throw Error('Mic settings changed. Close Voice check and reopen it.');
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
              const latest=await api('/api/state',undefined,2000);
              if (session!==run) return;
              if (!matches(latest))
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
        discard(true);
        run.id=generation;
        run.started=performance.now();
        button.classList.add('red');button.textContent='Stop recording';
        say('Speak normally, then try a quiet phrase.');
        run.tick=setInterval(()=>{progress.style.width=Math.min(100,(performance.now()-run.started)/60)+'%';},60);
        run.timer=setTimeout(()=>end(run),6000);
      } catch(e) { abort(run,e.message); }
    }
    const destination=m=>{
      const out=chosenOutput(m);
      return soundKey([m.output,out?.id,out?.name,relayOutput(out)]);
    };
    async function listen(b) {
      const playing=b.getAttribute('aria-pressed')==='true';
      stopAudio();
      if (playing) { say('Stopped.'); return; }
      if (state.monitor.on) return say('Turn Monitor off before playback.');
      const id=playId, sink=destination(state.monitor), a=audio=new Audio();
      b.setAttribute('aria-pressed','true');
      const done=text=>{ if (id===playId) {stopAudio();say(text);} };
      try {
        await routePlayer(a);
        if (id!==playId || closed) return;
        // The modal defers the usual Studio refresh. Verify the chosen output
        // after asynchronous sink selection, before giving the player a take.
        const fresh=await api('/api/state',undefined,2000).catch(()=>null);
        if (id!==playId || closed) return;
        if (!fresh) throw Error('Could not verify the output. Reconnect and try again.');
        if (fresh.monitor.on || state.monitor.on) throw Error('Turn Monitor off before playback.');
        if (sink!==destination(state.monitor) || sink!==destination(fresh.monitor))
          throw Error('Output changed. Check Settings before playing your recording.');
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
    function hidden() {
      if(!document.hidden)return;
      if(session)abort(session,'Recording cancelled when the window was hidden.');
      if(audio){stopAudio();say('Playback stopped. Your comparison is still available.');}
    }
    button.onclick=record;
    for (const b of playback) b.onclick=()=>listen(b);
    find('[data-vc=close]').onclick=close;
    modal.onclick=e=>{ if (e.target===modal && !session && !clips.size) close(); };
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


  async function delayDetails() {
    if(!cur || actionBusy || $('.modal'))return;
    if(state.live?.active)return LiveEngine.open();
    const panel=sheet('Processing delay',
      '<div id="delayRows" aria-live="polite"><p>Checking this mix…</p></div>'+
      '<div class="sheetActions"><button class="btn" data-cancel autofocus>Close</button></div>','delaySheet');
    if(!panel)return;
    const {el,close}=panel, body=$('#delayRows',el);
    try {
      if(previewConflict)throw Error(previewFailure);
      if(previewFailure)throw Error('Retry the preview or revert your edits to check the active sound.');
      if(previewTimer||previewPending)await flushPreview();
      if(!el.isConnected)return;
      const data=await api('/api/processing-delay',undefined,3500);
      if(!el.isConnected)return;
      if(data.mode==='cable'){close();return LiveEngine.open();}
      if(data.mode!=='direct'){
        const note={offline:'Connect your microphone in Settings to check which effects are active.',
          bypass:'Effects are bypassed. They are adding no processing delay.',
          unknown:'Waiting for Windows to report the input sample rate.'};
        body.textContent=note[data.mode]||'Timing unavailable.';
        return;
      }
      const sections={denoise:'cleanupPanel',comp:'dynamicsPanel',limiter:'dynamicsPanel',deesser:'dynamicsPanel',rack:'effectsPanel'};
      const labels={denoise:data.smart?'Smart Gate + noise suppression':'Noise suppression',
        comp:'Compressor',limiter:'Limiter',deesser:'De-esser',rack:'Effects rack'};
      const ms=frames=>+(frames*1000/data.rate).toFixed(2)+' ms';
      const path=(source,name,other=false)=>{
        const rows=source.stages.map(({control,plugin,frames})=>{
          const label=labels[control], detail=catalog[plugin]?.name||plugin;
          const target=other && control==='rack'?'gRack':sections[control];
          return '<button class="delayRow" data-delay-go="'+target+'" data-effect="'+control+'" title="Go to '+esc(label)+'">'+
            '<span><b>'+esc(label)+'</b><small>'+esc(detail)+'</small></span>'+
            '<span><b>'+ms(frames)+'</b><small>'+frames+' samples</small></span>'+
            '<i style="width:'+100*frames/source.frames+'%"></i></button>';
        }).join('');
        return '<h3>'+name+'<span>'+ms(source.frames)+'</span></h3>'+
          (rows||'<p>No active effects report buffering on this path.</p>');
      };
      body.innerHTML='<p>'+(data.preview?'Preview':'Saved mix')+' · '+data.rate/1000+' kHz · Windows microphone</p>'+
        path(data.voice,'Voice')+(data.guitar?path(data.guitar,'Guitar',true):'')+
        '<p class="delayNote">Estimated plugin buffering only. Your device, headphones and calling app can add time.'+
        (data.guitar?' Voice and guitar run in parallel.':'')+'</p>';
      body.onclick=e=>{
        const id=e.target.closest('[data-delay-go]')?.dataset.delayGo;
        if(!id)return;
        close();
        if(id==='effectsPanel')return jump(id);
        if(id!=='gRack')return Guide.effect(e.target.closest('[data-delay-go]').dataset.effect);
        if(!Desk.valid('guitar'))return toast('Guitar input is off.');
        go('guitar');
        const rack=$('#gRack');
        rack.tabIndex=-1;rack.focus({preventScroll:true});rack.scrollIntoView({block:'center'});
      };
    } catch(error) { if(el.isConnected)body.textContent=error.message; }
  }

  // Build the search index only on demand. Keep exact words and aliases
  // ahead of misspellings, including when a custom preset has a similar name.
  const foldSearch = s => s.toLowerCase().normalize('NFKD').replace(/\p{M}/gu,'')
    .replace(/đ/g,'d').replace(/[^\p{L}\p{N}]+/gu,' ').trim();
  function nearWord(q,w) {
    if(q.length<4 || Math.abs(q.length-w.length)>1)return false;
    let i=0;
    while(i<q.length && q[i]===w[i])i++;
    if(q.length!==w.length)return q.length>w.length ? q.slice(i+1)===w.slice(i) : q.slice(i)===w.slice(i+1);
    return q.slice(i+1)===w.slice(i+1) ||
      (q[i]===w[i+1] && q[i+1]===w[i] && q.slice(i+2)===w.slice(i+2));
  }
  function abbreviation(q,w) {
    if(q.length<4 || q[0]!==w[0] || q.length>=w.length || w.length>q.length*2)return false;
    let i=0;
    for(const letter of w)if(letter===q[i] && ++i===q.length)return true;
    return false;
  }
  function commandScore(row,query,parts) {
    if(!query)return 0;
    if(query===row.title || query===row.tight)return 1000;
    let score=row.title.startsWith(query)?50:0;
    for(const part of parts) {
      if(row.words.includes(part))score+=90;
      else if(row.words.some(w=>w.startsWith(part)))score+=72;
      else if(row.tags.includes(part))score+=60;
      else if(row.tags.some(w=>w.startsWith(part)))score+=45;
      else if(part.length>1 && row.tight.includes(part))score+=36;
      else if(row.words.some(w=>w[0]===part[0] && nearWord(part,w)))score+=26;
      else if(row.words.some(w=>nearWord(part,w)))score+=18;
      else if(row.words.some(w=>abbreviation(part,w)))score+=10;
      else return -1;
    }
    return score;
  }
  function palette(presetsFirst=false) {
    if (!state || !cur || actionBusy || $('.modal')) return;
    $('#pageList:popover-open')?.hidePopover();
    const el=document.createElement('div'), previousFocus=document.activeElement;
    el.className='modal action-finder';
    el.innerHTML='<div class="modal-panel" role="dialog" aria-label="Find controls" aria-modal="true">'+
      '<div class="search-row">'+svg('M14 8.5a5.5 5.5 0 1 1-11 0 5.5 5.5 0 0 1 11 0zm-1 4 5 5',21)+
      '<input aria-label="Search controls" aria-description="Use the arrow keys to choose a result, Enter to open it and Escape to close." '+
      'maxlength="160" autocomplete="off" spellcheck="false" role="combobox" aria-autocomplete="list" aria-controls="results" aria-expanded="true">'+
      '<button type="button" tabindex="-1" aria-label="Close finder" title="Close finder (Esc)">Esc</button></div>'+
      '<div id="results" role="listbox" aria-label="Results"></div>'+
      '<div class="deskCommandFoot"><span role="status" aria-atomic="true"></span>'+
      '<span>Navigate</span><kbd>↑</kbd><kbd>↓</kbd><span class="finderVerb">Open</span><kbd>↵</kbd></div></div>';
    const input=$('input',el), list=$('#results',el), count=$('[role=status]',el), verb=$('.finderVerb',el);
    function close() {
      document.removeEventListener('keydown',keydown,true);
      el.remove();$('.app').inert=actionBusy || !!$('.modal');
      if(previousFocus?.isConnected)previousFocus.focus?.({preventScroll:true});
    }
    function reveal(selector,hint) {
      let control=$(selector);
      if(hint && (!control || control.disabled || !control.getClientRects().length)) {
        control=$(hint);control.tabIndex=-1;
      }
      if(control){control.focus({preventScroll:true});control.scrollIntoView({block:'center'});}
    }
    const commands=[];
    function add(name,kind,action,aliases='',icon=name,extra={}) {
      const title=foldSearch(name);
      commands.push({name,kind,action,title,tight:title.replaceAll(' ',''),words:title.split(' '),
        tags:foldSearch(kind+' '+aliases).split(' '),icon,...extra});
    }
    if(state.dirty || previewFailure)add('Review changes','Compare with saved sound',review,'draft restore edits','Dynamics');
    const gainShortcut=Guide.reserved('ctrl+g')?null:'Ctrl G';
    add('Input gain',fmtDb(cur.gain),()=>{go('mic');exact('gain');},'microphone mic boost volume louder preamp sensitivity ctrl g','Input',{key:gainShortcut});
    add('Auto level','Microphone',()=>{go('mic');autoLevel();},'automatic calibrate too quiet soft speech level check low volume mic voice');
    add('Voice check','Local and Opus',()=>{go('mic');voiceCheck();},'record test call discord microphone');
    add('Voice Lab','Compare presets',()=>{go('mic');VoiceLab.open();},'calibration recording playback blind test');
    add('Voice level history','Microphone',()=>VoiceHistory.open(),'levels trends chart');
    add('Processing delay','Latency by effect',delayDetails,'lag time buffer samples','Rust Live');
    const effects=[
      ['Noise suppression','denoise','df3 deepfilter deepfilternet3 rnnoise denoise fans background reduction static keyboard typing remove noise'],
      ['Noise gate','gate','threshold silence room reduction smart gate mic voice cutting cuts out ends words off'],
      ['Low cut','lowcut','rumble high pass'],
      ['Hiss cut','hicut','low pass high cut'],
      ['Compressor','comp','compression ratio threshold dynamics'],
      ['Limiter','limiter','clipping clips ceiling peak dynamics too loud distorted harsh'],
      ['De-esser','deesser','sibilance sharp s sounds dynamics'],
      ['Warmth','warmth','tone saturation drive']
    ];
    for(const [label,key,alias] of effects)add(label,'Microphone',()=>Guide.effect(key),alias);
    for(const [id,name] of Object.entries(sections))
      add(name,'Microphone',()=>jump(id),id==='eqPanel'?'equalizer equaliser frequency response':id==='effectsPanel'?'rack vst plugins':'');
    add('Input routing','Microphone',()=>{
      jump('inputPanel');reveal('#routeSeg [aria-pressed=true]','.routing-copy b');
    },'stereo mono channel mix input 1 2','Input');
    Object.keys(BANDS).forEach((key,i)=>add(labels[i],'EQ band',()=>{
      openBand(key);
      $('.band-cell[data-key="'+key+'"]').scrollIntoView({block:'nearest'});
    },'equalizer '+key));
    for(const [label,key,alias] of [
      ['Input device','mic','microphone source choose input'],
      ['Headphones','headphones','monitor volume output listening speakers echo hear myself twice'],
      ['Mute from anywhere','shortcuts','global shortcut hotkey mic microphone unmute'],
      ['Start with Windows','app','startup launch login autostart tray'],
      ['Backup and restore','backup','back up recover daily copy file'],
      ['Repair and diagnostics','repair','troubleshoot connection reconnect fix mic not working offline broken'],
      ['Optional tools','tools','features enable'],
      ['Rust Live','cable','virtual cable output audio engine discord'],
      ['Plugins','plugins','vst installed effects status']
    ])add(label,'Settings',()=>Guide.jump(key),alias);
    add('Keyboard shortcuts','Help',()=>Guide.jump('keys'),'hotkeys keys reference');
    add('Protected mode','Hold edits until Apply',()=>{
      Guide.jump('cable');reveal('#liveProtect','#liveProtectHelp');
    },'protection safe draft');
    if(Desk.valid('guitar'))add('Tune guitar','Guitar',()=>{
      if(Desk.valid('guitar')){go('guitar');reveal('.gt-start');}
    },'tuner pitch');
    for(const [id,name] of Object.entries(TITLES))if(Desk.valid(id))add(name,'Page',()=>go(id),id==='home'?'library favorites saved presets':'');
    for(const kind of page==='guitar'?['guitar','mic']:['mic','guitar']){
      if(!Desk.valid(kind))continue;
      const pre=kind==='mic'?'#mic':'#g';
      for(const b of $$(pre+'Builtins .pitem, '+pre+'Custom .pitem')){
        const custom=!!b.closest('.preset-item');
        add(b.textContent,(kind==='mic'?'Mic':'Guitar')+' preset',()=>{
          if(!Desk.valid(kind)||!b.isConnected)return toast('This preset is no longer available.');
          go(kind);b.click();
        },'presets '+(custom?'saved custom':'builtin factory'),null,{preset:b,custom});
      }
    }
    if(Desk.valid('sound'))for(const m of state.sound.modes)
      add(m.name,'Sound mode',()=>{
        if(Desk.valid('sound')){go('sound');$('#modeGrid [data-mode="'+CSS.escape(m.id)+'"]')?.click();}
      },'output volume');
    let rows=[], index=-1;
    // Keep a single option per result throughout this search session. Moving
    // a selection never rebuilds the list or visits unrelated options.
    function option(row,i) {
      if(!row.node) {
        const b=row.node=document.createElement('button');
        b.className='command';b.type='button';b.tabIndex=-1;
        b.setAttribute('role','option');b.setAttribute('aria-selected','false');
        const active=row.preset?.getAttribute('aria-pressed')==='true';
        const badge=row.preset?.querySelector('.deskBadge');
        if(badge)b.append(badge.cloneNode(true));else b.innerHTML=Desk.commandIcon(row.icon,row.kind);
        const title=document.createElement('span');
        title.textContent=row.name;b.append(title);
        if(active || row.custom) {
          const tag=document.createElement('em');tag.textContent=active?'Selected':'Saved';b.append(tag);
        }
        const kind=document.createElement('small');
        kind.textContent=row.kind;b.append(kind);
        if(row.key){const key=document.createElement('kbd');key.textContent=row.key;b.append(key);}
      }
      if(row.node.id!=='cmd'+i){row.node.id='cmd'+i;row.node.dataset.index=i;}
      return row.node;
    }
    function select(next, scroll=true) {
      if(next===index)return;
      if(index>=0)rows[index].node.setAttribute('aria-selected','false');
      index=next;
      const row=rows[index];
      if(!row){input.removeAttribute('aria-activedescendant');verb.textContent='Open';return;}
      row.node.setAttribute('aria-selected','true');
      input.setAttribute('aria-activedescendant',row.node.id);
      verb.textContent=row.preset?(state.live?.protected?'Set draft':'Preview'):row.kind==='Sound mode'?'Apply':'Open';
      if(scroll)row.node.scrollIntoView({block:'nearest'});
    }
    function search() {
      const typed=input.value.trim(), query=foldSearch(typed), parts=query?query.split(' '):[];
      if(list.scrollTop)list.scrollTop=0;
      const ranked=[];
      for(const row of commands) {
        let score=typed&&!query ? (row.name.includes(typed)?1:-1) : commandScore(row,query,parts);
        if(score<0)continue;
        if(presetsFirst && row.preset)score+=25;
        row.score=score;ranked.push(row);
      }
      ranked.sort((a,b)=>b.score-a.score);
      if(rows.length===ranked.length && ranked.every((item,i)=>rows[i]===item))return select(rows.length?0:-1,false);
      select(-1,false);rows=ranked;
      if(rows.length){
        list.replaceChildren(...rows.map(option));select(0,false);
      } else list.innerHTML='<p class="empty" role="presentation">No matches. Try gain, noise or headphones.</p>';
      el.classList.toggle('noResults',!rows.length);
      count.textContent=rows.length+' '+(rows.length===1?'result':'results');
    }
    function mode(presets) {
      presetsFirst=presets;
      input.placeholder=presets?'Find a preset or control…':'Find a control, preset or setting…';
      search();input.focus();
    }
    function run() {
      const item=rows[index];
      if(!item)return;
      close();item.action();
    }
    function keydown(e) {
      e.stopPropagation();
      if(e.isComposing || e.keyCode===229)return;
      const key=e.key;
      if(key==='Escape'){e.preventDefault();close();return;}
      if(key==='Enter'){e.preventDefault();if(!e.repeat)run();return;}
      if(e.ctrlKey!==e.metaKey && !e.altKey && !e.shiftKey) {
        if(key==='Home'||key==='End'){
          e.preventDefault();if(rows.length)select(key==='Home'?0:rows.length-1);return;
        }
        if(['k','p'].includes(key.toLowerCase())){
          e.preventDefault();if(!e.repeat){mode(key.toLowerCase()==='p');input.select();}return;
        }
      }
      if(e.ctrlKey || e.metaKey || e.altKey)return;
      if(key==='Tab' || key==='ArrowUp' || key==='ArrowDown'){
        e.preventDefault();
        const back=key==='ArrowUp'||(key==='Tab'&&e.shiftKey);
        if(rows.length)select((index+(back?-1:1)+rows.length)%rows.length);
      } else if(key==='PageUp'||key==='PageDown'){
        e.preventDefault();
        if(!rows.length)return;
        const stride=Math.max(1,Math.floor(list.clientHeight/rows[index].node.offsetHeight)-1);
        select(clamp(index+(key==='PageUp'?-stride:stride),0,rows.length-1));
      }
    }
    list.onpointermove=e=>{
      const b=e.target.closest('[data-index]');
      if(b && e.pointerType==='mouse' && (e.movementX||e.movementY))select(+b.dataset.index,false);
    };
    el.onmousedown=e=>{if(e.target!==input && e.target!==list)e.preventDefault();};
    list.onclick=e=>{const b=e.target.closest('[data-index]');if(b){select(+b.dataset.index,false);run();}};
    el.onclick=e=>{if(e.target===el)close();else if(el.isConnected && e.target!==input)input.focus();};
    $('.search-row button',el).onclick=close;
    document.body.appendChild(el);$('.app').inert=true;
    document.addEventListener('keydown',keydown,true);
    input.oninput=search;mode(presetsFirst);
  }
  let gainButtons=[];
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
    $('#deviceQuick').onclick = () => $('#deskDevice').click();
    $('#findAction').onclick = () => palette();
    $('#reviewChanges').onclick=review;
    $('#latChip').onclick=delayDetails;
    $('#deskGain').onclick=()=>exact('gain');
    gainButtons=$$('[data-boost]');
    for(const button of gainButtons)button.onclick=()=>nudgeGain(+button.dataset.boost);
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
      if (capturingHotkey || actionBusy || !state || $('.modal') || e.defaultPrevented || e.isComposing) return;
      const editing=e.target.closest?.('input,textarea,select,[contenteditable],[role=slider]');
      if(e.ctrlKey && !e.altKey && !e.metaKey && !e.shiftKey && !editing && ['ArrowUp','ArrowDown'].includes(e.key) &&
          (page==='home' || page==='mic')) {
        e.preventDefault();nudgeGain(e.key==='ArrowUp'?1:-1);return;
      }
      if(e.repeat)return;
      if (e.key==='Escape' && expanded) { expand(false); return; }
      if (e.ctrlKey!==e.metaKey && !e.altKey && !e.shiftKey && ['k','p'].includes(e.key.toLowerCase()) &&
          !e.target.closest?.('input:not([type=range]),textarea,select,[contenteditable]')) {
        e.preventDefault(); palette(e.key.toLowerCase()==='p'); return;
      }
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
  return {init,showPage,jump,openBand,sheet,delayDetails,exact,bindNumber,revealPreset,refresh,voicePresets,buildBands,selectBand,colors,resetTuner,stopTuner,get selected(){return selected;}};
})();
