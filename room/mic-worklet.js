// The mic, as the board sends it: 20 ms frames of 16 kHz mono int16 (320 samples), posted to the page. The context runs
// at whatever rate the browser gave it (16 kHz asked for; iOS has given other rates), so this resamples: a box filter
// as wide as the ratio (against aliasing), then linear interpolation. Also posts each frame's RMS for the level meter.
const OUT = 16000, FRAME = 320;

class Mic extends AudioWorkletProcessor {
  constructor() {
    super();
    this.ratio = sampleRate / OUT;
    this.win = Math.max(1, Math.round(this.ratio));
    this.hist = new Float32Array(this.win);   // the box filter's last inputs
    this.hi = 0; this.sum = 0;
    this.prev = 0; this.pos = 0;              // the last filtered input, and where the next output falls (in inputs)
    this.frame = new Int16Array(FRAME); this.n = 0;
  }
  process(inputs) {
    const x = inputs[0] && inputs[0][0];
    if (!x) return true;
    for (let i = 0; i < x.length; i++) {
      this.sum += x[i] - this.hist[this.hi]; this.hist[this.hi] = x[i]; this.hi = (this.hi + 1) % this.win;
      const y = this.sum / this.win;
      // outputs that fall between the previous input and this one
      while (this.pos <= 1) {
        const v = this.prev + (y - this.prev) * this.pos;
        this.frame[this.n++] = Math.max(-32768, Math.min(32767, Math.round(v * 32767)));
        if (this.n === FRAME) {
          let e = 0; for (let k = 0; k < FRAME; k++) e += this.frame[k] * this.frame[k];
          this.port.postMessage({frame: this.frame.buffer, rms: Math.sqrt(e / FRAME) / 32768}, [this.frame.buffer]);
          this.frame = new Int16Array(FRAME); this.n = 0;
        }
        this.pos += this.ratio;
      }
      this.pos -= 1; this.prev = y;
    }
    return true;
  }
}
registerProcessor("mic", Mic);
