'use strict';
// Voice level over time: one series of raw mic levels, with the reason for a change in words above it.
// Numbers only, kept on this PC by the engine (mic_watch.History). Opened from Input gain and Settings.
const VoiceHistory = (() => {
  const NS = 'http://www.w3.org/2000/svg';
  const db = v => fmtDb(Math.round(v * 10) / 10);
  const formats = {};
  const day = (t, long) => (long ?
    (formats.long ??= new Intl.DateTimeFormat('en', {month:'short', day:'numeric', year:'numeric'})) :
    (formats.short ??= new Intl.DateTimeFormat('en', {month:'short', day:'numeric'}))).format(t * 1000);
  const clock = t => (formats.time ??= new Intl.DateTimeFormat([], {hour:'2-digit', minute:'2-digit'})).format(t * 1000);
  const origin = p => p.source === 'auto' ? 'Auto level' : 'While you talked';
  const node = (tag, attrs, parent, text) => {
    const e = document.createElementNS(NS, tag);
    for (const [k, v] of Object.entries(attrs)) e.setAttribute(k, v);
    if (text != null) e.textContent = text;
    parent?.append(e);
    return e;
  };

  function chart(box, data) {
    const pts = data.points, W = Math.max(180, box.clientWidth), H = 250;
    const pad = {l: 42, r: 62, t: 22, b: 28}, w = W - pad.l - pad.r, h = H - pad.t - pad.b;
    const levels = pts.map(p => p.speech), lo = Math.min(-60, Math.floor((Math.min(...levels) - 4) / 10) * 10);
    const hi = Math.max(-20, Math.ceil((Math.max(...levels) + 4) / 10) * 10);
    let from = pts[0].t, to = pts.at(-1).t;
    if (to - from < 86400) { const mid = (from + to) / 2; from = mid - 43200; to = mid + 43200; }  // a lone day still reads as a line
    const X = t => pad.l + (t - from) / (to - from) * w, Y = v => pad.t + (hi - v) / (hi - lo) * h;
    box.textContent = '';
    const svg = node('svg', {viewBox: `0 0 ${W} ${H}`, width: W, height: H, role: 'img', tabindex: 0,
      'aria-label': `Voice level from ${day(from, true)} to ${day(to, true)}. ${data.summary.title}. Use the left and right arrow keys to read single values.`}, box);
    for (let v = lo; v <= hi; v += 10) {
      node('line', {x1: pad.l, x2: pad.l + w, y1: Y(v), y2: Y(v), class: 'vh-grid'}, svg);
      node('text', {x: pad.l - 9, y: Y(v) + 4, 'text-anchor': 'end', class: 'vh-text'}, svg, String(v).replace('-', '−'));
    }
    const ticks = Math.max(2, Math.min(6, Math.floor(w / 95)));
    const shown = new Set();
    for (let i = 0; i < ticks; i++) {
      const t = from + (to - from) * i / (ticks - 1), label = day(t);
      if (shown.has(label)) continue;
      shown.add(label);
      node('text', {x: X(t), y: H - 7, 'text-anchor': i === 0 ? 'start' : i === ticks - 1 ? 'end' : 'middle', class: 'vh-text'}, svg, label);
    }
    const events = data.events.filter(e => e.t >= from && e.t <= to);
    let previousLabel = -Infinity;
    for (const e of events) {
      node('line', {x1: X(e.t), x2: X(e.t), y1: pad.t, y2: pad.t + h, class: 'vh-event'}, svg);
      const right = X(e.t) > pad.l + w / 2;
      const left = X(e.t) - (right ? 102 : -6);
      if (left < previousLabel + 104) continue;
      previousLabel = left;
      node('text', {x: X(e.t) + (right ? -6 : 6), y: pad.t - 7, 'text-anchor': right ? 'end' : 'start', class: 'vh-text'}, svg, 'Format changed');
    }
    if (pts.length > 1) node('path', {d: pts.map((p, i) => `${i ? 'L' : 'M'}${X(p.t).toFixed(1)} ${Y(p.speech).toFixed(1)}`).join(''), class: 'vh-line'}, svg);
    // the limit goes under the dots but over the grid, named at the end like every reference line
    node('line', {x1: pad.l, x2: pad.l + w, y1: Y(data.limit), y2: Y(data.limit), class: 'vh-limit'}, svg);
    node('text', {x: pad.l + 6, y: Y(data.limit) + 15, class: 'vh-text strong'}, svg, `Too quiet below −${Math.abs(data.limit)} dB`);
    if (pts.length <= 60) for (const p of pts) node('circle', {cx: X(p.t), cy: Y(p.speech), r: 4.5, class: 'vh-dot'}, svg);
    const last = pts.at(-1);
    if (pts.length > 60) node('circle', {cx: X(last.t), cy: Y(last.speech), r: 4.5, class: 'vh-dot'}, svg);
    node('text', {x: X(last.t) + 10, y: Y(last.speech) + 4, class: 'vh-text now'}, svg, db(last.speech));

    const cross = node('line', {y1: pad.t, y2: pad.t + h, class: 'vh-cross', visibility: 'hidden'}, svg);
    const ring = node('circle', {r: 6.5, class: 'vh-dot on', visibility: 'hidden'}, svg);
    const tip = document.createElement('div');
    tip.className = 'vh-tip'; tip.hidden = true;
    box.append(tip);
    let at = pts.length - 1;
    const hide = () => { tip.hidden = true; for (const e of [cross, ring]) e.setAttribute('visibility', 'hidden'); };
    const show = i => {
      const next = clamp(i, 0, pts.length - 1);
      if (next === at && !tip.hidden) return;
      at = next;
      const p = pts[at], x = X(p.t);
      for (const e of [cross, ring]) e.setAttribute('visibility', 'visible');
      cross.setAttribute('x1', x); cross.setAttribute('x2', x);
      ring.setAttribute('cx', x); ring.setAttribute('cy', Y(p.speech));
      tip.textContent = '';
      const line = (cls, text) => { const e = document.createElement('div'); e.className = cls; e.textContent = text; tip.append(e); };
      line('value', db(p.speech) + 'FS');
      line('', `${day(p.t, true)}, ${clock(p.t)}`);
      line('', `${origin(p)} · input gain ${db(p.gain)}`);
      if (p.room != null) line('', `Room ${db(p.room)}FS`);
      tip.hidden = false;
      const tw = tip.offsetWidth;
      tip.style.left = clamp(x + 14 + tw > W ? x - tw - 14 : x + 14, 0, Math.max(0, W - tw)) + 'px';
      tip.style.top = clamp(Y(p.speech) - tip.offsetHeight - 12, 0, H - tip.offsetHeight) + 'px';
    };
    svg.addEventListener('pointermove', e => {
      const box = svg.getBoundingClientRect();
      const x = (e.clientX - box.left) * W / box.width;
      let lo = 0, hi = pts.length - 1;
      while (lo < hi) {
        const mid = (lo + hi) >> 1;
        if (X(pts[mid].t) < x) lo = mid + 1; else hi = mid;
      }
      show(lo > 0 && x - X(pts[lo-1].t) < X(pts[lo].t) - x ? lo - 1 : lo);
    });
    svg.addEventListener('pointerleave', hide);
    svg.addEventListener('blur', hide);
    svg.addEventListener('focus', () => { if (svg.matches(':focus-visible')) show(at); });
    svg.addEventListener('keydown', e => {
      const target = {ArrowLeft: at-1, ArrowRight: at+1, Home: 0, End: pts.length-1}[e.key];
      if (Number.isFinite(target)) { e.preventDefault(); e.stopPropagation(); show(target); }
    });
  }

  function table(body, pts) {
    for (const p of [...pts].reverse()) {
      const row = document.createElement('tr');
      for (const text of [`${day(p.t, true)}, ${clock(p.t)}`, db(p.speech) + 'FS', p.room == null ? '–' : db(p.room) + 'FS', db(p.gain), origin(p)]) {
        const cell = document.createElement('td');
        cell.textContent = text;
        row.append(cell);
      }
      body.append(row);
    }
  }

  async function open() {
    if (!state || actionBusy || $('.modal')) return;
    const device = state.deviceId;
    let data;
    try { data = await api('/api/voice-history'); } catch (e) { toast(e.message); return; }
    if ($('.modal') || actionBusy || state?.deviceId !== device) return;
    // A damaged historical value must never expand a 10 dB SVG tick loop
    // beyond the audio range or make a timestamp impossible to format.
    const validTime = t => Number.isFinite(t) && Math.abs(t) < 8.63e12;
    if (!Array.isArray(data?.points) || !Array.isArray(data.events) || !data.summary ||
        !Number.isFinite(data.limit) || data.limit < -150 || data.limit > 20 ||
        data.points.some(p => !validTime(p?.t) || !Number.isFinite(p.speech) || p.speech < -150 ||
          p.speech > 20 || !Number.isFinite(p.gain) || (p.room != null && !Number.isFinite(p.room))))
      return toast('Voice history contains an invalid reading. Try a new measurement.');
    const prior = document.activeElement, m = document.createElement('div');
    m.className = 'modal voice-history';
    m.innerHTML = `<div class="modal-panel" role="dialog" aria-modal="true" aria-labelledby="vhTitle">
      <div class="check-head"><h3 id="vhTitle">Voice level history</h3><button class="btn" data-vh="close">Close</button></div>
      <p class="vh-title"></p><p class="desc vh-why"></p>
      <div class="vh-chart"></div>
      <details class="vh-data"><summary>Show as a table</summary><div class="vh-scroll"><table><thead><tr><th>When</th><th>Voice</th><th>Room</th><th>Input gain</th><th>Source</th></tr></thead><tbody></tbody></table></div></details>
      <p class="desc vh-foot">Your raw mic level before input gain and effects. History stores numbers on this PC and never records audio.</p>
      <div class="btn-row"><button class="btn white" data-vh="auto">Run Auto level</button></div></div>`;
    $('.vh-title', m).textContent = data.summary.title;
    $('.vh-why', m).textContent = data.summary.why;
    const box = $('.vh-chart', m), has = data.points.length > 0;
    box.hidden = $('.vh-data', m).hidden = !has;
    let sizes;
    const close = () => { sizes?.disconnect(); m.remove(); $('.app').inert = false; document.removeEventListener('keydown', keys); prior?.focus?.(); };
    const keys = e => {
      if (e.key === 'Escape') { e.preventDefault(); close(); }
      if (e.key === 'Tab') {
        const items = $$('button:not(:disabled), summary, svg[tabindex]', m).filter(x => x.getClientRects().length), first = items[0], last = items.at(-1);
        if (e.shiftKey && document.activeElement === first) { e.preventDefault(); last.focus(); }
        else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first.focus(); }
      }
    };
    m.addEventListener('click', e => {
      const act = e.target.closest('[data-vh]')?.dataset.vh;
      if (e.target === m || act === 'close') close();
      else if (act === 'auto') { close(); go('mic'); autoLevel(); }
    });
    document.addEventListener('keydown', keys);
    document.body.append(m);
    $('.app').inert = true;
    if (has) {
      $('.vh-data summary', m).addEventListener('click', () => table($('tbody', m), data.points), {once:true});
      let width = 0;
      sizes = new ResizeObserver(() => { if (box.clientWidth && box.clientWidth !== width) { width = box.clientWidth; chart(box, data); } });
      sizes.observe(box);
    }
    $('[data-vh=close]', m).focus();
  }
  return {open};
})();
document.addEventListener('click', e => { if (e.target.closest('[data-voice-history]')) VoiceHistory.open(); });
