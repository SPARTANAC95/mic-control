// Runs on the audio thread. There are no output channels and no PCM leaves this graph.
// Windows are defined by input sample count, independent of the browser's rendering rate.
class MicWindowProcessor extends AudioWorkletProcessor {
  constructor() {
    super();
    this.size = Math.max(1, Math.round(sampleRate / 50));
    this.clear();
    this.result = new Float64Array(8);
    this.closed = false;
    this.port.onmessage = () => { this.closed = true; };
  }

  clear() {
    this.count = this.channels = this.clips = 0;
    this.leftPeak = this.rightPeak = this.leftSum = this.rightSum = 0;
  }

  process(inputs) {
    if (this.closed) return false;
    const left = inputs[0]?.[0];
    // A transient input gap must not retire the processor or join two partial
    // windows across a disconnect. The port close message ends this tap.
    if (!left?.length) {
      this.clear();
      return true;
    }
    const right = inputs[0][1] || left;
    const channels = Math.min(inputs[0].length, 2);
    // A stream can renegotiate mono/stereo without an empty render quantum.
    // Never attribute a partial window's peaks to the new channel layout.
    if (this.channels && this.channels !== channels) this.clear();
    let offset = 0;
    while (offset < left.length) {
      // At 48 kHz one report covers 960 samples, which straddles two render quanta.
      const stop = Math.min(left.length, offset + this.size - this.count);
      this.count += stop - offset;
      this.channels = channels;
      for (; offset < stop; offset++) {
        const l = Number.isFinite(left[offset]) ? Math.abs(left[offset]) : 0;
        const r = Number.isFinite(right[offset]) ? Math.abs(right[offset]) : 0;
        this.leftSum += l * l;
        this.rightSum += r * r;
        if (l > this.leftPeak) this.leftPeak = l;
        if (r > this.rightPeak) this.rightPeak = r;
        if (l >= 1 || r >= 1) this.clips++;
      }
      if (this.count === this.size) {
        const report = this.result;
        report[0] = this.leftPeak;
        report[1] = this.rightPeak;
        report[2] = this.leftSum / this.size;
        report[3] = this.rightSum / this.size;
        report[4] = this.clips;
        report[5] = this.channels;
        report[6] = (currentFrame + offset) / sampleRate;
        report[7] = this.size;
        this.port.postMessage(report); // structured clone, backing storage stays here
        this.clear();
      }
    }
    return true;
  }
}

registerProcessor('mic-window-meter', MicWindowProcessor);
