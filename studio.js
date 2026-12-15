// The studio surface shares the app's preview, undo and mute paths. It never opens a second audio device.
const Studio = (() => {
  const colors = ['#60d9c7','#6db5ff','#b29aff','#f2a0c3','#f4c67a'];
  const labels = ['Bass','Low mids','Presence','Sibilance','Air'];
  const sections = {eqPanel:'EQ', inputPanel:'Input', cleanupPanel:'Cleanup', dynamicsPanel:'Dynamics', tonePanel:'Tone', effectsPanel:'Effects'};
  const fragments = new Map();
  const memory = new Map();
  let tuner, ownsMeter = false, route, selected = 'bass', expanded = false, observer;
  const svg = (path,size = 16) => `<svg width="${size}" height="${size}" viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"><path d="${path}"/></svg>`;
  function placeLibrary() {
    const wide = matchMedia('(min-width:1101px)').matches;
    for (const [name, {el, parent}] of fragments) {
      const dest = wide ? $('#railLibrary') : parent;
      if (el.parentElement !== dest) dest.prepend(el);
      el.hidden = wide && page !== name;
    }
    $('#railLibrary').hidden = !wide || !fragments.has(page);
  }
  function showPage(name) {
    placeLibrary();
    tuner?.setVisible(name === 'guitar' && !document.hidden);
    if (name !== 'mic' && expanded) expand(false);
    $('#deviceQuick').hidden = !['mic','guitar'].includes(name);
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
    if (write || !memory.has(letter)) {
      memory.set(letter, {sound:clone(cur),key:toneKey(cur)});
      refresh();
      toast(`Snapshot ${letter} captured for this session.`);
      return;
    }
    const kept = memory.get(letter).sound;
    cur = {...clone(kept), route:cur.route, mute:cur.mute, guitar:cur.guitar, enabled:cur.enabled};
    changed();
    toast(`Previewing ${letter}. Apply to keep this sound.`);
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
      el.insertAdjacentHTML('afterbegin',`<defs><linearGradient id="${id}Bevel" x2="0" y2="1"><stop stop-color="#353b49"/><stop offset="1" stop-color="#171a23"/></linearGradient></defs>
        <circle cx="110" cy="110" r="75" fill="url(#${id}Bevel)" stroke="#0b0c10" stroke-width="3"/>${marks}`);
    }
  }
  function refresh() {
    if (!cur) return;
    const dev = currentDevice();
    const description = dev ? `${dev.adapter.replace(' USB Audio','')}  ·  ${dev.name}` : 'Choose input';
    const link = $('#deviceQuick span');
    if (link.textContent !== description) link.textContent = description;
    if (route !== cur.route) {
      route = cur.route;
      $('#routeSeg').hidden = route === 'guitar';
      $('.routing-copy b').textContent = route === 'guitar' ? 'Mic on 1  /  Guitar on 2' : 'Input routing';
    }
    $('#inputPanel').title = '';
    $('#routeSeg').title = $('#routeHint').textContent;
    $('#autoLevelBtn').title = $('#levelInfo').textContent;
    tuner?.setGuitar?.(cur.route === 'guitar', cur.guitar.mute);
    const key = memory.size ? toneKey(cur) : '';
    for (const letter of ['A','B']) {
      const group = $('#snap' + letter), saved = memory.get(letter), btn = $('.recall', group);
      const label = (saved ? 'Recall' : 'Capture') + ' snapshot ' + letter;
      const sig = label + (saved?.key === key);
      if (group.dataset.sig === sig) continue;
      group.dataset.sig = sig;
      btn.title = label + ' (Alt+' + letter + ')';
      btn.setAttribute('aria-label', label);
      btn.setAttribute('aria-pressed', String(saved?.key === key));
      btn.innerHTML = (saved ? '' : svg('M4 10h12M10 4v12',13)) + letter;
      $('.replace', group).hidden = !saved;
    }
    updateHint();
  }
  function palette() {
    if (!state || actionBusy || $('.modal')) return;
    const el = document.createElement('div');
    el.className = 'modal action-finder';
    el.innerHTML = `<div class="modal-panel" role="dialog" aria-label="Find controls" aria-modal="true">
      <div class="search-row">${svg('M14 8.5a5.5 5.5 0 1 1-11 0 5.5 5.5 0 0 1 11 0zm-1 4 5 5',21)}
      <input aria-label="Search controls" placeholder="Find a preset, setting or page…" autocomplete="off" role="combobox" aria-controls="results" aria-expanded="true"><kbd>Esc</kbd></div>
      <div id="results" role="listbox" aria-label="Results"></div></div>`;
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
      ['Auto level','Microphone', () => {go('mic'); autoLevel();}],
      ['Input device and headphones','Settings', () => {go('settings'); $('#deviceSel').focus();}],
      ['Tune guitar', 'Guitar', () => go('guitar')],
      ...Object.entries(TITLES).map(([id,name]) => [name, 'Page', () => go(id)]),
      ...['mic','guitar'].flatMap(kind => {
        const pre = kind === 'mic' ? '#mic' : '#g';
        return $$(pre+'Builtins .pitem, '+pre+'Custom .pitem').map(b => [b.textContent, (kind==='mic'?'Mic':'Guitar')+' preset', () => {go(kind); b.click();}]);
      }),
      ...state.sound.modes.map(m => [m.name, 'Sound mode', () => {go('sound'); $('#modeGrid [data-mode="'+CSS.escape(m.id)+'"]')?.click();}])
    ];
    function select(idx) {
      index = idx;
      $$('.command',el).forEach((item,i) => item.setAttribute('aria-selected',String(i===idx)));
      if (rows.length) {
        input.setAttribute('aria-activedescendant','cmd'+idx);
        list.children[idx]?.scrollIntoView({block:'nearest'});
      } else input.removeAttribute('aria-activedescendant');
    }
    function run() {
      if (!rows[index]) return;
      const work=rows[index][2]; close(); work();
    }
    const search = () => {
      const parts = input.value.toLowerCase().trim().split(/\s+/);
      rows = commands.filter(([name,kind])=>parts.every(word => (name+' '+kind).toLowerCase().includes(word)));
      list.innerHTML = rows.map(([name,kind],i)=>`<button id="cmd${i}" tabindex="-1" data-index="${i}" role="option" class="command"><span>${esc(name)}</span><small>${esc(kind)}</small></button>`).join('') || '<p class="empty">No matches. Try a preset or effect name.</p>';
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
    nav.innerHTML = Object.entries(sections).map(([id,title])=>`<button data-target="${id}">${title}</button>`).join('');
    nav.onclick = e => { if (e.target.dataset.target) jump(e.target.dataset.target); };
    $('#deviceQuick').onclick = () => go('settings');
    $('#findAction').onclick = palette;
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
      if ((e.ctrlKey || e.metaKey) && !e.altKey && e.key.toLowerCase()==='k') { e.preventDefault(); palette(); return; }
      if (page==='mic' && e.altKey && !e.ctrlKey && !e.metaKey && ['KeyA','KeyB'].includes(e.code) && !e.target.closest('input, textarea, select, [contenteditable]')) {
        e.preventDefault(); snapshot(e.code.slice(-1),e.shiftKey);
      }
    });
    if (window.GuitarTuner) tuner = GuitarTuner.mount($('#guitarTuner'), {
      async onStart() {
        if (recorder || !player.paused || $('#stTest').disabled) { toast('Finish your mic test first.'); return false; }
        ownsMeter = !stream?.active && !micOpening;
        if (!await ensureMic() || page!=='guitar' || document.hidden) return false;
        return tuner.setSource(ctx,source);
      },
      onStop() {
        const stop = ownsMeter;
        ownsMeter = false;
        if (stop && !recorder && !$('.modal')) releaseMic();
      }
    });
    document.addEventListener('visibilitychange', () => {
      tuner?.setVisible(page==='guitar' && !document.hidden);
      if (!document.hidden && state) { ping(); draw(); }
    });
  }
  function resetTuner() { if (tuner?.active) tuner.stop(); ownsMeter=false; }
  return {init,showPage,refresh,buildBands,selectBand,colors,decorateDials,resetTuner,get selected(){return selected;}};
})();
