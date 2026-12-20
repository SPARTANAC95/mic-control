// Local measurements only. No capture, playback, persistence or changes to settings.
// The first three seconds are room tone. All levels refer to the original samples.
(() => {
  'use strict';
  const FPS = 50, ROOM = 3 * FPS;
  const clamp = (v, lo, hi) => Math.max(lo, Math.min(v, hi));
  const db = p => p > 1e-12 ? 10 * Math.log10(p) : -120;
  const amp = d => 10 ** (d / 20);
  const average = values => values.reduce((sum, v) => sum + v, 0) / Math.max(1, values.length);
  const sorted = values => values.sort((a, b) => a - b);
  const at = (values, fraction) => values[Math.floor(fraction * values.length)] ?? -120;
  const rms = frames => db(average(frames.map(f => f.p)));
  const peak = frames => db(Math.max(0, ...frames.map(f => f.pk)) ** 2);
  const band = frames => db(average(frames.map(f => f.high))) - rms(frames);

  // 20 ms power windows match the meter. Use sample boundaries rather than a
  // rounded stride so even 22.05 kHz recordings keep the same room boundary.
  function measure(samples, rate, seconds = 20) {
    if (!Number.isInteger(rate) || rate < 8000 || rate > 192000 ||
        !ArrayBuffer.isView(samples) || !samples.length) return null;
    const length = Math.min(samples.length, seconds * rate);
    const frames = [];
    // A second-order Butterworth high-pass estimates bright consonant energy.
    // Disable this feature on recordings with too little bandwidth.
    const k = rate >= 16000 ? Math.tan(Math.PI * 4800 / rate) : 0;
    const b = k ? 1 / (1 + Math.SQRT2 * k + k * k) : 0;
    const a1 = 2 * (k * k - 1) * b, a2 = (1 - Math.SQRT2 * k + k * k) * b;
    let x1 = 0, x2 = 0, y1 = 0, y2 = 0;
    for (let i = 0, start = 0; start < length; i++) {
      const end = Math.min(length, Math.round((i + 1) * rate / FPS));
      let pk = 0, sum = 0, power = 0, high = 0, clips = 0, flat = 0, repeated = 0;
      for (let j = start; j < end; j++) {
        const x = samples[j];
        if (!Number.isFinite(x) || Math.abs(x) > 1e38) return null;
        // Repeated identical samples near a peak can survive after a clipped
        // signal is attenuated. Ignore isolated or short quantized maxima.
        repeated = x === x1 && x !== 0 ? repeated + 1 : 0;
        if (repeated >= Math.max(4, rate * .00018)) flat = Math.max(flat, Math.abs(x));
        const y = b * (x - 2 * x1 + x2) - a1 * y1 - a2 * y2;
        x2 = x1; x1 = x; y2 = y1; y1 = y;
        const mag = Math.abs(x);
        pk = Math.max(pk, mag);
        if (mag >= .99996) clips++;
        sum += x;
        power += x * x;
        high += y * y;
      }
      const n = end - start;
      frames.push({i, pk, clips, flat, n, p: power / n, level: db(power / n), high: high / n, dc: sum / n});
      start = end;
    }
    return frames;
  }

  function identify(frames) {
    const room = frames.slice(0, ROOM), talk = frames.slice(ROOM);
    const quiet = sorted(room.map(f => f.level));
    const noise = rms(room), noiseTop = at(quiet, .95), median = at(quiet, .5);
    const unstable = noiseTop - at(quiet, .1) > 18 || noise - median > 8;
    const levels = sorted(talk.map(f => f.level));
    // Isolated desk hits still constrain headroom but should not erase softer
    // speech. An interrupted room measurement is unsuitable for setting a gate.
    const top = Math.min(levels.at(-1) ?? -120, at(levels, .99) + 8);
    const floor = unstable ? Math.min(noiseTop, median + 5) : noiseTop;
    const cutoff = Math.max(floor + 8, top - 30, -80);
    const active = talk.filter(f => f.level > cutoff && f.n >= frames[0].n - 1);
    const speech = rms(active);
    return {talk, active, noise, noiseTop, unstable, speech, snr: speech - noise};
  }

  function analyze(samples, settings = {}, rate = 48000) {
    const frames = measure(samples, rate);
    const recommendations = [], warnings = [];
    const result = {valid: false, reason: '', speech: -120, noise: -120, peak: -120, snr: 0,
      gain: 0, gate: -60, noiseTop: -120, voicedSeconds: 0, peakAfterGain: -120, clipCount: 0,
      duration: frames ? Math.min(20, samples.length / rate) : 0, recommendations, warnings};
    const fail = reason => { result.reason = reason; return result; };
    if (!frames) return fail('No usable audio. Check the recording and try again.');
    if (frames.length < ROOM + 60) return fail('Record three seconds of room sound, then speak for several seconds.');
    const {talk, active, noise, noiseTop, unstable, speech, snr} = identify(frames);
    const pk = peak(talk), clipCount = talk.reduce((n, f) => n + f.clips, 0);
    Object.assign(result, {speech, noise, peak: pk, snr, noiseTop, clipCount, voicedSeconds: active.length / FPS});
    // Reject scattered clicks, DC and continuous broadband noise. This is an
    // energy test, not a speech recognizer. Other sustained sounds can pass.
    let run = 0, longest = 0, last = -2;
    for (const f of active) {
      run = f.i === last + 1 ? run + 1 : 1;
      longest = Math.max(longest, run);
      last = f.i;
    }
    if (active.length < 60 || longest < 5 || speech < -70)
      return fail('Too little clear voice. Stay quiet for three seconds, then speak normally closer to the mic.');
    if (db(average(active.map(f => f.dc)) ** 2) > speech - 3)
      return fail('A constant signal dominates the input. Check the selected microphone and record again.');
    const levels = sorted(active.map(f => f.level));
    if (band(active) > -2.5 && at(levels, .9) - at(levels, .1) < 2)
      return fail('The signal sounds like steady high-frequency noise. Check the input and record your voice again.');

    const s = settings || {};
    const current = Number.isFinite(s.gain) ? s.gain : 0;
    const target = Number.isFinite(s.levelTarget) ? clamp(s.levelTarget, -35, -12) : -22;
    const requested = Math.round(2 * (target - speech)) / 2;
    const headroom = Math.floor(2 * (-3 - pk)) / 2;
    const gain = clamp(Math.min(requested, headroom), -12, 24);
    // Gate follows input boost. Keep it below both typical and softer phrases.
    const cap = Math.min(speech - 14, at(levels, .15) - 5);
    const gate = clamp(Math.round(Math.min(noiseTop + 6, cap) + gain), -80, -10);
    Object.assign(result, {valid: true, gain, gate, peakAfterGain: pk + gain});
    const suggest = (path, value, title, reason, selected = false) =>
      recommendations.push({path, value, title, reason, selected});

    if (clipCount)
      warnings.push('The raw input reached full scale. Lower the interface gain and record again. Software gain cannot restore clipped peaks.');
    else if (pk >= -.5)
      warnings.push('The raw input nearly reached full scale. Leave more headroom at the mic for louder words.');
    if (requested < -12 || headroom < -12)
      warnings.push('The mic is hotter than the available gain reduction. Turn down the interface before trying again.');
    else if (requested > 24 && headroom >= 24)
      warnings.push('Even maximum boost leaves this voice quiet. Check mic distance and interface gain.');
    else if (requested > headroom && !clipCount)
      warnings.push('A loud peak limits the boost. If you bumped the mic, try another take.');

    const silentRoom = noise < -90 || noiseTop < -85;
    const clear = !unstable && !silentRoom;
    if (unstable)
      warnings.push('Room level changed during the first three seconds. Repeat in steady background sound before setting a gate.');
    else if (silentRoom)
      warnings.push('The room sample is nearly silent. Check for a gate or suppression upstream before using the noise reading.');
    else if (snr < 22)
      warnings.push('The room is close to your speaking level. Move closer to the mic before increasing suppression.');

    if (gain !== current)
      suggest('gain', gain, 'Mic boost', 'Voice measured ' + speech.toFixed(1) + ' dBFS. Estimated input peak after boost is ' +
        result.peakAfterGain.toFixed(1) + ' dBFS.', !clipCount && !unstable && (snr >= 16 || gain < current));
    const gateOn = !!s.gate?.on;
    const gateSafe = clear && snr >= 18 && gate - gain >= noiseTop + 2 && gate - gain <= cap + .5;
    // Smart gate treats the setting as a ceiling, adjusting by up to 12 dB.
    // The raw take cannot tell us when it actually opened. Use the measured
    // processed-audio check instead of prescribing a fixed ReaGate threshold.
    const fixedGate = !s.smartGate;
    if (fixedGate && gateSafe && gate !== s.gate?.thresh)
      suggest('gate.thresh', gate, gateOn ? 'Gate threshold' : 'Enable gate at this threshold',
        (gateOn ? '' : 'Optional. Checking this turns on the gate. ') + 'Allow softer words through while staying above room noise.',
        gateOn && !clipCount);
    else if (fixedGate && !gateSafe && gateOn && clear)
      warnings.push('Quiet words overlap room noise. A higher gate threshold may cut off word endings.');
    if (fixedGate && gateOn) {
      // ReaGate runs with RMS size zero. A syllable can have a quiet average
      // yet reliably open this peak detector. Check the peaks before warning.
      const peaks = clear && snr >= 18
        ? sorted(talk.filter(f => f.level > Math.max(noiseTop + 8, speech - 32))
          .map(f => db(f.pk * f.pk)))
        : [];
      const safeOpening = peaks.length >= 60 ? at(peaks, .15) - 3 : cap + 3;
      if (s.gate.thresh - current > safeOpening)
        warnings.push('The current gate may cut off quiet syllables. Listen to the ends of words.');
    }

    if (s.denoise?.on) {
      warnings.push('If Discord also removes noise, try one suppressor at a time. Stacking them can make speech sound robotic.');
      const strength = s.denoise.model==='df3' ? null : s.denoise.strength;
      if (clear && ((strength === 'strong' && (snr >= 26 || gateOn)) || (strength === 'medium' && snr >= 38))) {
        suggest('denoise.strength', snr >= 35 ? 'light' : 'medium', 'Ease noise suppression',
          'Compare consonants and breaths with lighter suppression at the same playback level.');
      }
    }
    if (clear && s.denoise?.on && s.denoise.strength === 'light' && snr >= 35)
      suggest('denoise.on', false, 'Try suppression off',
        'Your voice is well above the room noise. Listen for clearer consonants and a more natural tail.');
    if (clear && s.denoise && !s.denoise.on && snr >= 13 && snr < 19)
      suggest('denoise.on', true, s.denoise.model==='df3' ? 'Try DeepFilterNet3' : 'Try light noise suppression',
        'The room is audible between words. Compare with suppression before enabling a second filter in Discord.');
    if (s.route === 'guitar' && !s.guitar?.mute)
      warnings.push('Guitar is mixed with the voice. Mute Guitar for a voice-only measurement.');

    // Require repeated, prominent high-frequency frames. A single click and
    // low-level hiss should not lead to a change in vocal tone.
    const bright = active.filter(f => f.level > speech - 12 && f.high > .45 * f.p);
    if (bright.length >= Math.max(6, .015 * active.length)) {
      warnings.push('Strong high frequencies in this take. Listen for sharp S sounds before changing the de-esser.');
      if (s.sibilance?.gain >= 1)
        suggest('sibilance.gain', 0, 'Reduce the high-frequency boost', 'Compare the sharpest consonants with this EQ boost removed.');
    }
    return result;
  }

  // Imported clips without room tone still support comparisons. Find the
  // louder passages without inferring a noise floor from the first words.
  function passages(raw, hasRoom) {
    if (hasRoom && raw.length > ROOM) return identify(raw).active;
    const levels = sorted(raw.map(f => f.level));
    const threshold = Math.max(at(levels, .95) - 25, -85);
    return raw.filter(f => f.level > threshold);
  }

  // Both versions are offline renders of the same input. Use the saved timeline,
  // including its pauses, so a missing phrase cannot move the playback cues.
  function reviewSaved(saved, candidate, rate = 48000, hasRoom = true) {
    const base = measure(saved, rate, 22);
    if (!base || saved.length !== candidate?.length || saved.length > rate * 22)
      throw Error('Expected two complete renders of the same take.');
    const identical = saved.every((v, i) => v === candidate[i]);
    const other = identical ? base : measure(candidate, rate, 22);
    if (!other) throw Error('Invalid comparison audio.');
    const skip = hasRoom ? ROOM : 0, end = saved.length / rate;
    const levels = sorted(base.slice(skip).map(f => f.level));
    const noise = hasRoom ? at(sorted(base.slice(0, skip).map(f => f.level)), .9) : -120;
    const floor = Math.max(-65, noise + 8, at(levels, .95) - 32);
    const active = base.slice(skip).filter(f => f.level > floor);
    const report = {identical, gain: null, quiet: null, loud: null, dips: []};
    if (active.length < 20) return report;

    // Find sustained contrasts, not a breath or a single clipped consonant.
    const span = clamp(Math.floor((base.length - skip) * .3), 50, 90), windows = [];
    for (let i = skip; i + span <= base.length; i += 5) {
      const voiced = base.slice(i, i + span).filter(f => f.level > floor);
      if (voiced.length >= .6 * span) {
        const dbs = sorted(voiced.map(f => f.level));
        windows.push({i, level: .5 * at(dbs, .75) + .3 * at(dbs, .9) + .2 * average(dbs)});
      }
    }
    // Prefer nearby pauses as boundaries, with a little room on either side.
    function section(i, pad, left, right) {
      let start = Math.max(left, i - pad), stop = Math.min(right, i + span + pad);
      for (let j = start; j >= Math.max(left, start - 25); j--) {
        if (base[j].level <= floor) { start = j; break; }
      }
      for (let j = stop; j < Math.min(right, stop + 25); j++) {
        if (base[j].level <= floor) { stop = j; break; }
      }
      return {start: start / FPS, end: Math.min(end, stop / FPS)};
    }
    if (windows.length) {
      const quiet = windows.reduce((a, b) => a.level <= b.level ? a : b);
      const others = windows.filter(w => Math.abs(w.i - quiet.i) >= span);
      if (others.length) {
        const loud = others.reduce((a, b) => a.level >= b.level ? a : b);
        if (loud.level - quiet.level >= 4) {
          const left = Math.min(loud.i, quiet.i) + span, right = Math.max(loud.i, quiet.i);
          const mid = Math.floor((left + right) / 2);
          let split = mid;
          // Split adjacent sections at a pause if possible, not mid-word.
          for (let j = Math.max(left, mid - 20); j < Math.min(right, mid + 20); j++) {
            if (base[j].level <= floor && base[j].level < base[split].level) split = j;
          }
          const clip = w => w.i < split ? section(w.i, 48, skip, split)
            : section(w.i, 48, split, base.length);
          report.quiet = clip(quiet);
          report.loud = clip(loud);
        }
      }
    }

    // Estimate the level shift on stronger frames. Muted frames must not skew
    // that estimate, and a uniform change in gain must not look like a dropout.
    const median = at(sorted(active.map(f => f.level)), .5);
    const offsets = active.filter(f => f.level >= median && other[f.i].level > -100)
      .map(f => other[f.i].level - f.level);
    if (offsets.length >= 6) report.gain = at(sorted(offsets), .5);
    if (identical) return report;
    let run = [];
    function finish() {
      if (run.length >= 6) {
        const first = run[0].i / FPS, last = (run.at(-1).i + 1) / FPS;
        report.dips.push({
          first, last, loss: at(sorted(run.map(f => f.loss)), .5),
          start: Math.max(skip / FPS, first - .8), end: Math.min(end, last + .8)
        });
      }
      run = [];
    }
    for (const f of active) {
      const loss = f.level - other[f.i].level + (report.gain ?? 0);
      if (loss < 12) continue;
      // Require 120 ms of evidence, bridging at most one 20 ms frame.
      if (run.length && f.i - run.at(-1).i > 2) finish();
      run.push({i: f.i, loss});
    }
    finish();
    return report;
  }

  // Compensate for small processing delays by matching the speech envelope.
  // Fit only when alignment actually improves, so a steady tone stays put.
  function align(raw, other, hasRoom) {
    let best = Infinity, offset = 0;
    const skip = hasRoom ? ROOM : 0;
    const start = skip + 12, end = Math.min(raw.length, other.length) - 12;
    if (end - start < 30) return 0;
    const ceiling = at(sorted(raw.slice(skip).map(f => f.level)), .95);
    const otherCeiling = at(sorted(other.slice(skip).map(f => f.level)), .95);
    for (let j = 0; j <= 24; j++) {
      const lag = j % 2 ? -(j + 1) / 2 : j / 2;
      let cost = 0;
      for (let i = start; i < end; i++) {
        const a = Math.max(-32, raw[i].level - ceiling);
        const b = Math.max(-32, other[i + lag].level - otherCeiling);
        cost += Math.abs(a - b);
      }
      if (cost < best * .99) { best = cost; offset = lag; }
    }
    return offset;
  }

  // Loud passages can push quieter words outside the loudness mask. Compare
  // those separately against the typical gain, ignoring pauses and transients.
  function quietDrops(raw, output, lag, input, before, after) {
    const {noiseTop, unstable, talk} = identify(raw);
    if (unstable || noiseTop < -85) return [];
    const floor = Math.max(noiseTop + 8, input - 32, -75);
    const gain = at(sorted(before.map((f, i) => after[i].level - f.level)), .5);
    const times = [];
    let start = -1, last = -1, count = 0;
    for (const f of talk) {
      const y = output[f.i + lag];
      if (!y || f.level < floor || f.level > input - 5 || y.level - f.level > gain - 16) continue;
      // Require 120 ms of evidence. Bridge one 20 ms dip between voiced frames.
      if (last < 0 || f.i - last > 2) { start = f.i; count = 0; }
      last = f.i;
      if (++count === 6 && (!times.length || start - times.at(-1) > FPS / 2)) times.push(start);
      if (times.length === 2) break;
    }
    return times.map(i => (i / FPS).toFixed(1) + ' s');
  }

  function analyzeProcessed(samples, processed, settings = {}, rate = 48000, hasRoom = true) {
    const raw = measure(samples, rate), output = measure(processed, rate);
    if (!raw || !output || (hasRoom && (raw.length <= ROOM || output.length <= ROOM)))
      return ['Not enough audio to compare processing.'];
    const active = passages(raw, hasRoom);
    if (active.length < 60) return ['Too little clear speech to compare processing.'];
    const lag = align(raw, output, hasRoom);
    const before = active.filter(f => output[f.i + lag]);
    const after = before.map(f => output[f.i + lag]);
    if (after.length < .85 * active.length) return ['The processed take ends early. Compare the same recording from start to finish.'];
    const input = rms(before), result = rms(after);
    if (result <= -95) return ['The processed voice is nearly silent. Check mute, gate and suppression settings.'];
    const warnings = [];
    const flattened = (frames, level) => frames.filter(f => f.level >= level - 12 && f.flat > .98 * f.pk).length;
    if (output.some(f => f.clips))
      warnings.push('Processed audio reached full scale. Reduce output gain or limiter drive to avoid clipping.');
    else if (flattened(after, result) - flattened(before, input) >= Math.max(6, .04 * after.length))
      warnings.push('Repeated flat peaks suggest clipping earlier in the processing chain. Lower the input boost and check again.');
    // Compare level differences, not absolute levels. A pure gain change
    // leaves crest factor, dynamics, band ratios and relative loudness intact.
    const beforeLevels = sorted(before.map(f => f.level)), afterLevels = sorted(after.map(f => f.level));
    const spread = values => at(values, .9) - at(values, .1);
    const dynamicLoss = spread(beforeLevels) - spread(afterLevels);
    const crestLoss = (peak(before) - input) - (peak(after) - result);
    if ((dynamicLoss >= 4 && spread(afterLevels) <= .65 * spread(beforeLevels)) ||
        (crestLoss >= 5 && peak(after) - result < 10))
      warnings.push('Processing flattens the louder words. Compare with less compression or limiter drive.');

    const lost = before.filter((f, i) => f.level >= input - 15 &&
      after[i].level - result < f.level - input - 18);
    const times = hasRoom ? quietDrops(raw, output, lag, input, before, after) : [];
    if (times.length)
      warnings.push('Quiet audio drops sharply near ' + times.join(' and ') +
        '. Compare Original and Current for missing syllables.');
    else if (lost.length >= Math.max(6, .04 * before.length))
      warnings.push(settings?.denoise?.on || settings?.gate?.on
        ? 'Parts of speech drop sharply in level. Ease the gate or suppression and listen for missing syllables.'
        : 'Parts of speech drop sharply in level. Check for missing syllables in the processed take.');
    const rise = band(after) - band(before);
    if (rise > 5 && band(after) > -17)
      warnings.push('Processing emphasizes high frequencies. Check sharp consonants before boosting presence or air.');
    return warnings;
  }

  // Return linear playback multipliers, never edits. Measure every version on
  // the same active words and reduce the common target to preserve headroom.
  function comparisonGains(versions, rate = 48000, hasRoom = true) {
    if (!Array.isArray(versions) || !versions.length) return [];
    // A saved reference may be 22 s long. Tail peaks also constrain both trims.
    const sets = versions.map(v => measure(v, rate, 22));
    const raw = sets[0];
    const active = raw ? passages(raw, hasRoom) : [];
    let target = -22;
    const metrics = sets.map(frames => {
      if (!frames) return null;
      const lag = raw && active.length && frames !== raw ? align(raw, frames, hasRoom) : 0;
      const words = active.length ? active.map(f => frames[f.i + lag]).filter(Boolean) : frames;
      const level = rms(words), pk = peak(frames);
      const limit = Math.min(12, -1 - pk);
      if (level > -95 && words.length >= .85 * active.length) {
        target = Math.min(target, level + limit);
        return {level, limit};
      }
      return {limit: Math.min(0, limit)};
    });
    return metrics.map(m => !m ? 1 : amp(m.level === undefined ? m.limit : Math.min(m.limit, target - m.level)));
  }

  globalThis.VoiceAnalysis = Object.freeze({analyze, analyzeProcessed, comparisonGains, reviewSaved});
})();
