// Monophonic pitch detector. The worker has no device access and only receives
// overlapping blocks from the existing meter tap. Buffers are recycled on each reply.
'use strict';
const LOW = 50, HIGH = 1400;
let signal = new Float32Array(0), similarity = new Float64Array(0);

function vertex(i) {
  const a = similarity[i - 1], b = similarity[i], c = similarity[i + 1];
  const curvature = a + c - 2 * b;
  return curvature < 0 ? (a - c) / (2 * curvature) : 0;
}

// Mains hum can bias a low string by several cents. Subtract a copy delayed
// by one mains cycle, then recheck only the region around the detected pitch.
// Keep the correction only if the note survives and the fit error halves.
function rejectHum(n, rate, period, power, score) {
  const center = Math.round(period), radius = Math.ceil(period * .012);
  const first = center - radius - 1, last = Math.min(center + radius + 1, Math.ceil(rate / LOW) + 1);
  let result = period, threshold = 1 - .5 * (1 - score);
  for (const mains of [50, 60]) {
    const delay = Math.round(rate / mains);
    let top = -1, at = 0;
    for (let lag = first; lag <= last; lag++) {
      let energy = 0, diff = 0;
      for (let i = 0; i < n - delay - lag; i++) {
        const a = signal[i] - signal[i + delay];
        const b = signal[i + lag] - signal[i + lag + delay];
        energy += a * a + b * b;
        diff += (a - b) * (a - b);
      }
      if (energy < .2 * power) { at = 0; break; }
      similarity[lag] = 1 - diff / energy;
      if (similarity[lag] > top) { top = similarity[lag]; at = lag; }
    }
    if (top > threshold && at > first && at < last) {
      result = at + vertex(at);
      threshold = top;
    }
  }
  return result;
}

function detectPitch(samples, sampleRate) {
  if (!Number.isFinite(sampleRate) || sampleRate < 2 * HIGH || !samples?.length) return 0;
  // Decimate to at least 16 kHz when possible. The two-stage moving average reduces aliasing.
  const stride = Math.max(1, Math.floor(sampleRate / 16000));
  const rate = sampleRate / stride;
  const n = Math.floor(samples.length / stride) - 1;
  // Include the shorter periods when finding the first strong peak. Otherwise
  // an out-of-range tone (e.g. 1600 Hz) can masquerade as an in-range octave.
  const lo = 2;
  const hi = Math.ceil(rate / LOW);
  if (n < hi * 3) return 0;
  if (n > signal.length) signal = new Float32Array(n);
  if (hi + 2 > similarity.length) similarity = new Float64Array(hi + 2);
  let mean = 0, last = 0, j = 0;
  for (let i = -1; i < n; i++) {
    let block = 0;
    for (let k = 0; k < stride; k++) block += samples[j++];
    if (i >= 0) {
      const v = (block + last) / (2 * stride);
      signal[i] = v;
      mean += v;
    }
    last = block;
  }
  mean /= n;
  let power = 0;
  for (let i = 0; i < n; i++) {
    const v = signal[i] - mean;
    signal[i] = v;
    power += v * v;
  }
  if (!(power > n * 2e-7) || !Number.isFinite(power)) return 0;

  // Normalized square difference (McLeod). Running left/right energies
  // keep each lag to a single dot product over the overlapping samples.
  let energy = 2 * power;
  for (let lag = 1; lag <= hi + 1; lag++) {
    const a = signal[n - lag], b = signal[lag - 1];
    energy -= a * a + b * b;
    let cross = 0;
    for (let i = 0; i < n - lag; i++) cross += signal[i] * signal[i + lag];
    similarity[lag] = energy > 0 ? 2 * cross / energy : 0;
  }
  const peak = i => similarity[i] >= similarity[i - 1] && similarity[i] > similarity[i + 1];
  const height = i => similarity[i] + .25 * (similarity[i+1] - similarity[i-1]) * vertex(i);
  let best = 0;
  for (let i = lo; i <= hi; i++) if (peak(i)) best = Math.max(best, height(i));
  if (best < .77) return 0;  // no stable periodic component
  // Select the earliest strong peak to avoid reporting an octave too low.
  // Compare interpolated peak heights so fractional periods aren't penalized.
  let lag = lo;
  while (lag <= hi && (!peak(lag) || height(lag) < best * .968)) lag++;
  if (lag > hi) return 0;
  const period = lag + vertex(lag);
  let refined = period;
  // A longer baseline reduces rounding bias at the upper frets.
  for (let m = 2; m <= 6; m++) {
    const i = Math.round(period * m);
    if (i > hi) break;
    if (peak(i) && height(i) >= best * .94) refined = (i + vertex(i)) / m;
  }
  if (refined > rate / 125 && best < .99998) refined = rejectHum(n, rate, refined, power, best);
  const hz = rate / refined;
  return hz >= LOW && hz <= HIGH ? hz : 0;
}

if (typeof module !== 'undefined') module.exports = {detectPitch};
else self.onmessage = ({data: {buffer, rate}}) => {
  const hz = detectPitch(new Float32Array(buffer), rate);
  self.postMessage({buffer, hz}, [buffer]);
};
