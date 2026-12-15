// A passive analyser on the existing meter stream. Only the parent may request a mic.
(() => {
  'use strict';
  const TUNINGS = {
    'Standard': [40,45,50,55,59,64],
    'Drop D': [38,45,50,55,59,64],
    'Half step down': [39,44,49,54,58,63],
    'D standard': [38,43,48,53,57,62],
    'Drop C': [36,43,48,53,57,62],
    'Open G': [38,43,50,55,59,62],
    'DADGAD': [38,45,50,55,57,62]
  };
  const SHARPS = 'C C♯ D D♯ E F F♯ G G♯ A A♯ B'.split(' ');
  const FLATS = 'C D♭ D E♭ E F G♭ G A♭ A B♭ B'.split(' ');
  const text = (el, value) => { if (el.textContent !== value) el.textContent = value; };

  function mount(element, { onStart, onStop }) {
    element.classList.add('guitar-tuner');
    const presets = Object.keys(TUNINGS).map(t => '<option>' + t + '</option>').join('');
    const pitches = Array.from({length:51}, (_, i) => i + 415).map(hz =>
      '<option value="' + hz + '">' + hz + ' Hz</option>').join('');
    const ticks = Array.from({length:41}, (_, i) =>
      '<i class="' + (i === 20 ? 'zero' : i % 5 === 0 ? 'major' : 'minor') + '"></i>').join('');
    element.innerHTML = '<div class="gt-frame">' +
      '<div class="gt-top"><h2><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" ' +
      'stroke-width="1.8" stroke-linecap="round" aria-hidden="true"><path d="M7 3v8a5 5 0 0 0 10 0V3M12 16v5M10.5 21h3"/></svg>' +
      'Tuner</h2><div class="gt-settings"><select aria-label="Guitar tuning">' + presets +
      '</select><label>A4<select aria-label="Reference frequency">' + pitches + '</select></label></div>' +
      '<button class="gt-start" type="button" aria-pressed="false">Start tuner</button></div>' +
      '<div class="gt-panel"><div class="gt-readout"><strong class="gt-note"></strong><small class="gt-hz"></small></div>' +
      '<div class="gt-scale" aria-hidden="true"><div class="gt-rule">' + ticks +
      '<b class="gt-needle" hidden></b></div><div class="gt-labels"><span>−50</span><span>−25</span>' +
      '<span>0</span><span>+25</span><span>+50</span></div></div>' +
      '<div class="gt-readout"><strong class="gt-cents"></strong><small class="gt-action"></small></div></div>' +
      '<div class="gt-strings" role="group" aria-label="Target string, low to high">' +
      '<button type="button" aria-label="Automatic chromatic tuning">Auto</button>' +
      '<button type="button"><b></b><small></small></button>'.repeat(6) + '</div>' +
      '<p class="gt-hint"></p><span class="gt-status" role="status" aria-live="polite" aria-atomic="true"></span></div>';

    const find = selector => element.querySelector(selector);
    const [tuning, reference] = element.querySelectorAll('select');
    const buttons = Array.from(element.querySelectorAll('.gt-strings button'));
    const start = find('.gt-start'), needle = find('.gt-needle'), note = find('.gt-note');
    const frequency = find('.gt-hz'), cents = find('.gt-cents'), action = find('.gt-action');
    const status = find('.gt-status'), hint = find('.gt-hint');
    const key = 'mc2.tuner';
    reference.value = '440';
    try {
      const saved = JSON.parse(localStorage.getItem(key));
      if (Object.hasOwn(TUNINGS, saved?.tuning)) tuning.value = saved.tuning;
      if (Number.isInteger(saved?.reference) && saved.reference >= 415 && saved.reference <= 465)
        reference.value = String(saved.reference);
    } catch {}

    let target = 0, lastButton = 0, current = 0, lastHeard = 0, samples = [];
    let active = false, pending = false, visible = true, sequence = 0;
    let ctx, source, analyser, worker, timer = 0;
    const strings = () => TUNINGS[tuning.value];
    const name = midi => (tuning.value === 'Half step down' ? FLATS : SHARPS)[midi % 12] + (Math.floor(midi / 12) - 1);
    const pitch = midi => Number(reference.value) * 2 ** ((midi - 69) / 12);
    const format = hz => hz.toFixed(1) + ' Hz';

    function setGuitar(on, muted) {
      const advice = on === false ? 'Enable Guitar to mix in Input 2.' :
        muted ? 'Unmute Guitar to hear Input 2.' : 'Pluck one string on Input 2.';
      text(hint, advice + ' The tuner hears the processed mix, so keep your voice quiet.');
    }

    function display(hz) {
      current = hz;
      const midi = hz ? 69 + 12 * Math.log2(hz / Number(reference.value)) : null;
      const expected = target ? strings()[target - 1] : midi === null ? null : Math.round(midi);
      const heard = midi === null ? null : Math.round(midi);
      // A manual target stays selected. Never paint a different string as
      // selected when the user plucks the wrong one.
      const match = heard === null || (target && heard !== expected) ? 0 : strings().indexOf(heard) + 1;
      if (match !== lastButton) {
        buttons[lastButton]?.classList.remove('gt-detected');
        if (match) buttons[match].classList.add('gt-detected');
        lastButton = match;
      }
      const label = expected === null ? '' : name(expected);
      text(note, label || '—');
      const mismatch = hz && target && heard !== expected;
      text(frequency, hz ? (mismatch ? name(heard) + ' · ' : '') + format(hz) : target ? format(pitch(expected)) : 'Pitch');
      needle.hidden = !hz;
      if (!hz) {
        element.dataset.tone = 'idle';
        text(cents, '— ¢');
        const state = !active ? 'Off' : pending ? 'Starting…' : 'Listening';
        text(action, state);
        text(status, state + (target ? ', target ' + label : ''));
        return;
      }
      const delta = Math.round(100 * (midi - expected));
      const tuned = Math.abs(delta) <= 3;
      const tone = tuned ? 'tuned' : Math.abs(delta) > 50 ? 'far' : 'near';
      if (element.dataset.tone !== tone) element.dataset.tone = tone;
      const direction = tuned ? 'In tune' : Math.abs(delta) > 220 ? 'Check string' :
        delta > 0 ? 'Tune down' : 'Tune up';
      const amount = (delta > 0 ? '+' : delta < 0 ? '−' : '') + Math.abs(delta);
      text(cents, amount + ' ¢');
      text(action, direction);
      needle.style.left = Math.max(0, Math.min(100, 50 + delta)) + '%';
      // Don't announce every frame as a held note fluctuates.
      text(status, (mismatch ? 'Heard ' + name(heard) + ', target ' : '') + label + ', ' + direction);
    }

    function selectTarget(index) {
      target = index;
      buttons.forEach((button, i) => button.setAttribute('aria-pressed', String(i === target)));
      display(current);
    }

    function renderStrings() {
      strings().forEach((midi, i) => {
        const button = buttons[i + 1], label = name(midi), hz = format(pitch(midi));
        text(button.querySelector('b'), label);
        text(button.querySelector('small'), hz);
        button.title = 'String ' + (6 - i) + ', ' + label + ' at ' + hz;
        button.setAttribute('aria-label', button.title);
      });
      selectTarget(target);
    }

    function save() {
      try { localStorage.setItem(key, JSON.stringify({ tuning: tuning.value, reference: Number(reference.value) })); } catch {}
      renderStrings();
    }
    tuning.onchange = reference.onchange = save;
    buttons.forEach((button, i) => { button.onclick = () => selectTarget(i === target ? 0 : i); });

    function estimate(hz) {
      const now = performance.now();
      if (samples.length && now - lastHeard > 190) {
        samples = [];
        if (current) display(0);
      }
      if (!Number.isFinite(hz) || hz < 50 || hz > 1400) return;
      lastHeard = now;
      // Median rejects single-frame octave jumps without lag during a sustained bend.
      samples.push(hz);
      if (samples.length > 3) samples.shift();
      if (samples.length < 2) return;
      const sorted = [...samples].sort((a,b) => a - b);
      // A median alone can "lock" on three unrelated notes. Require two
      // readings within 30 cents, even once the rolling window is full.
      if (sorted.some((v, i) => i && Math.log2(v / sorted[i-1]) < .025)) {
        display(samples.length === 2 ? hz : sorted[1]);
      } else if (current) display(0);
    }

    function suspend() {
      clearTimeout(timer);
      if (worker) { worker.terminate(); worker = null; }
      if (analyser) {
        try { source.disconnect(analyser); } catch {}
        analyser.disconnect(); analyser = null;
      }
      samples = [];
      display(0);
    }

    function updateButton() {
      start.setAttribute('aria-pressed', String(active));
      text(start, pending ? 'Cancel' : active ? 'Stop tuner' : 'Start tuner');
    }

    function stop(notify = false) {
      const wasActive = active;
      sequence++;
      active = pending = false;
      suspend();
      source = ctx = null;
      updateButton();
      if (notify && wasActive) onStop?.();
    }

    function fail() {
      stop(true);
      text(action, 'Unavailable');
      text(status, 'Could not start the tuner. Check the microphone and try again.');
    }

    function resume() {
      if (!active || !visible || !source || worker || document.hidden) return;
      try {
        const tap = analyser = ctx.createAnalyser();
        // At least three periods at 50 Hz, including room for overlap.
        tap.fftSize = Math.min(32768, 2 ** Math.ceil(Math.log2(ctx.sampleRate * .075)));
        source.connect(tap);
        const detector = worker = new Worker('/tuner-worker.js');
        let last = 0;
        const sample = buffer => {
          if (worker !== detector) return;
          if (ctx.state === 'closed' || source.mediaStream?.active === false) return fail();
          // A suspended device leaves the analyser holding its last block.
          // Don't keep showing a green "in tune" reading for frozen audio.
          if (ctx.state !== 'running') {
            estimate(0);
            timer = setTimeout(() => sample(buffer), 100);
            return;
          }
          try {
            last = performance.now();
            tap.getFloatTimeDomainData(new Float32Array(buffer));
            detector.postMessage({buffer, rate: ctx.sampleRate}, [buffer]);
          } catch { fail(); }
        };
        detector.onmessage = ({data}) => {
          if (worker !== detector) return;
          estimate(performance.now() - last > 190 || ctx.state !== 'running' ? 0 : data.hz);
          // At most one buffer in flight. A busy PC never queues stale pitch work.
          timer = setTimeout(() => sample(data.buffer), Math.max(0, 50 - (performance.now() - last)));
        };
        detector.onmessageerror = detector.onerror = () => { if (worker === detector) fail(); };
        sample(new ArrayBuffer(tap.fftSize * 4));
      } catch { fail(); }
    }

    function setSource(context, node) {
      if (!active || !context || !node || context !== node.context) return false;
      if (source !== node) {
        suspend();
        ctx = context; source = node;
      }
      resume();
      return active;
    }

    start.onclick = async () => {
      if (active) { stop(true); return; }
      if (!visible || document.hidden) return;
      const run = ++sequence;
      active = pending = true;
      updateButton(); display(0);
      try {
        const ok = await onStart((context, node) => sequence === run && setSource(context, node));
        if (sequence !== run) return;
        if (ok === false || !source) { fail(); return; }
        pending = false;
        updateButton(); display(current);
      } catch { if (sequence === run) fail(); }
    };

    function setVisible(value) {
      visible = !!value;
      if (!visible && active) stop(true);
    }

    document.addEventListener('visibilitychange', () => {
      if (!active) return;
      if (document.hidden) suspend();
      else resume();
    });
    window.addEventListener('pagehide', () => stop(true));
    setGuitar(); renderStrings();
    return {setSource, setVisible, setGuitar, stop, get active() { return active; }};
  }
  window.GuitarTuner = Object.freeze({mount});
})();
