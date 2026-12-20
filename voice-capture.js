// Audio-thread capture only. No output bus and no connection to the speakers.
class VoiceCapture extends AudioWorkletProcessor {
  constructor(options) {
    super();
    // Finish the eight-second cable take on the audio thread, even when
    // the Studio window is busy painting and cannot send a finish message.
    const seconds = options?.processorOptions?.seconds === 8 ? 8 : 20;
    this.take = new Float32Array(seconds * sampleRate);
    this.written = 0;
    this.peak = 0;
    this.next = 0;
    this.skip = Infinity;
    this.port.onmessage = ({data}) => {
      if (data?.arm) {
        this.input = data.input;
        this.skip = Math.round(.65 * sampleRate);
      }
      if (data === 'finish' && this.written >= 6 * sampleRate) this.finish();
      if (data === 'cancel') this.take = null;
    };
  }
  finish() {
    if (!this.take) return;
    const part = this.written === this.take.length ? this.take : this.take.slice(0,this.written);
    this.take = null;
    this.port.postMessage({samples:part}, [part.buffer]);
  }
  process(inputs) {
    if (!this.take) return false;
    const input = inputs[0], a = input[0], b = input[1];
    if (!a || this.skip === Infinity) return true;
    let start = Math.min(a.length,this.skip);
    this.skip -= start;
    for (let i=start;i<a.length && this.written<this.take.length;i++) {
      const sample = !b || this.input===1 ? a[i] : this.input===2 ? b[i] : .5*(a[i]+b[i]);
      this.take[this.written++] = Number.isFinite(sample) ? sample : 0;
      this.peak = Math.max(this.peak,Math.abs(sample));
    }
    if (this.written >= this.take.length) { this.finish(); return false; }
    if (this.written>this.next) {
      this.port.postMessage({time:this.written/sampleRate,peak:this.peak});
      this.peak = 0;
      this.next = this.written + Math.round(sampleRate/30);
    }
    return true;
  }
}
registerProcessor('voice-capture',VoiceCapture);
