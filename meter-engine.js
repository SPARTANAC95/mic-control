// Signal measurement only. This tap never connects to the speakers or changes the source's other outputs.
(() => {
  'use strict';
  const modules = new WeakMap();
  const amplitudeDb = x => x > 1e-6 ? 20 * Math.log10(x) : -120;
  const powerDb = x => x > 1e-12 ? 10 * Math.log10(x) : -120;

  function load(ctx) {
    if (!modules.has(ctx)) {
      const pending = ctx.audioWorklet.addModule('/meter-worklet.js');
      modules.set(ctx, pending);
      pending.catch(() => modules.delete(ctx)); // a later meter start can retry after a network error
    }
    return modules.get(ctx);
  }

  function detach(source, tap) {
    if (!tap) return;
    try { source.disconnect(tap); } catch {} // the stream may have already ended
    tap.disconnect();
  }

  // Compatibility path for blocked worklet modules. Look at the newly arrived samples of
  // each analyser. A short main-thread stall fits in the history without double counting.
  function fallback(ctx, source, emit) {
    const track = source.mediaStream?.getAudioTracks()[0];
    const mono = (track?.getSettings?.().channelCount ?? source.buffer?.numberOfChannels) === 1;
    const split = ctx.createChannelSplitter(2);
    const left = ctx.createAnalyser();
    const right = mono ? left : ctx.createAnalyser();
    const size = Math.round(ctx.sampleRate / 50);
    const length = Math.min(32768, 2 ** Math.ceil(Math.log2(4 * size)));
    left.fftSize = right.fftSize = length;
    const a = new Float32Array(length), b = mono ? a : new Float32Array(length);
    split.connect(left, 0);
    if (!mono) split.connect(right, 1);
    source.connect(split);
    let read = Math.round(ctx.currentTime * ctx.sampleRate);
    const timer = setInterval(() => {
      if (ctx.state !== 'running') return;
      const end = Math.round(ctx.currentTime * ctx.sampleRate);
      read = Math.max(read, end - length);
      if (end - read < size) return;
      left.getFloatTimeDomainData(a);
      if (!mono) right.getFloatTimeDomainData(b);
      while (end - read >= size) {
        const start = length - (end - read);
        let lp = 0, rp = 0, ls = 0, rs = 0, clips = 0;
        for (let i = start; i < start + size; i++) {
          const l = Number.isFinite(a[i]) ? Math.abs(a[i]) : 0;
          const r = Number.isFinite(b[i]) ? Math.abs(b[i]) : 0;
          lp = Math.max(lp, l); rp = Math.max(rp, r);
          ls += l * l; rs += r * r;
          if (l >= 1 || r >= 1) clips++;
        }
        read += size;
        emit(lp, rp, ls / size, rs / size, clips, mono ? 1 : 2, read / ctx.sampleRate, size);
      }
    }, 20);
    return () => {
      clearInterval(timer);
      detach(source, split);
    };
  }

  // A frame describes 20 ms on the AudioContext clock. L/R and aggregated pk, rms and
  // peakHold are dBFS. Auto level uses the linear peak and louder channel's mean-square p.
  function connect(ctx, source, onFrame) {
    if (!ctx || source?.context !== ctx || typeof onFrame !== 'function') throw TypeError('Invalid meter source.');
    let latest = null, mode = 'starting', clipCount = 0, node, stopFallback, timer, resolveReady;
    let resetAt = 0;
    const ready = new Promise(resolve => { resolveReady = resolve; });
    const held = [];
    function emit(lp, rp, ls, rs, clips, channels, time, samples) {
      // A delayed worklet message or an overlapping analyser window can contain
      // a transient from before Clear Peak. Accept only fully fresh windows.
      if (mode === 'closed' || Math.round(time * ctx.sampleRate) - samples < resetAt) return;
      const L = {pk: amplitudeDb(lp), rms: powerDb(ls)};
      const R = {pk: amplitudeDb(rp), rms: powerDb(rs)};
      const pk = Math.max(L.pk, R.pk);
      // Decreasing queue for the exact maximum over the last 1.5 seconds of reports.
      while (held.length && time - held[0].time >= 1.5 - 1e-9) held.shift();
      while (held.length && held[held.length - 1].pk <= pk) held.pop();
      held.push({time, pk});
      clipCount += clips;
      latest = {
        L, R, pk, rms: Math.max(L.rms, R.rms), peak: Math.max(lp, rp), p: Math.max(ls, rs),
        peakHold: held[0].pk, clips, clipCount, channels, time, duration: samples / ctx.sampleRate
      };
      onFrame(latest);
    }
    function reset() {
      resetAt = Math.round((ctx.currentTime || 0) * ctx.sampleRate);
      held.length = 0;
      clipCount = 0;
      latest = null;
    }
    function closeNode() {
      if (!node) return;
      node.onprocessorerror = node.port.onmessage = null;
      node.port.postMessage('close');
      node.port.close();
      detach(source, node);
      node = null;
    }
    function disconnect() {
      if (mode === 'closed') return;
      mode = 'closed';
      clearTimeout(timer);
      ctx.removeEventListener('statechange', onState);
      closeNode();
      stopFallback?.();
      reset();
      resolveReady(mode);
    }
    function onState() {
      if (ctx.state === 'closed') disconnect();
    }
    function useFallback() {
      if (mode === 'closed' || mode === 'fallback') return;
      clearTimeout(timer);
      closeNode();
      try {
        stopFallback = fallback(ctx, source, emit);
        mode = 'fallback';
        resolveReady(mode);
      } catch { disconnect(); }
    }
    ctx.addEventListener('statechange', onState);
    if (ctx.state === 'closed') disconnect();
    else if (!ctx.audioWorklet || !window.AudioWorkletNode) useFallback();
    else {
      timer = setTimeout(useFallback, 1500);
      Promise.resolve().then(() => load(ctx)).then(() => {
        if (mode !== 'starting') return;
        clearTimeout(timer);
        node = new AudioWorkletNode(ctx, 'mic-window-meter', {
          numberOfInputs: 1, numberOfOutputs: 0, channelCount: 2,
          channelCountMode: 'clamped-max', channelInterpretation: 'discrete'
        });
        node.port.onmessage = e => emit(...e.data);
        node.onprocessorerror = useFallback;
        source.connect(node);
        mode = 'worklet';
        resolveReady(mode);
      }).catch(useFallback);
    }
    return {ready, disconnect, reset, get mode() { return mode; }, get latest() { return latest; }};
  }
  window.MicMeter = Object.freeze({connect});
})();
