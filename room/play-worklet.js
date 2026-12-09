// Lotus's voice: the Mac sends up to a second ahead (board.LEAD) in bursts, so this keeps a queue and plays it in real
// time. "flush" (Lotus was talked over) empties it at once. Chunks come at their own rate (16 kHz PCM, or 48 kHz from
// an Opus decoder) and are resampled linearly to the context's. Tells the page when it starts and stops playing, which
// is the ring's "speaking" and the half-duplex gate; and how much it has played in all, every TELL s and as it stops, so
// Lotus knows it was heard (board.Speaker). An output the browser has suspended runs none of this, so it counts nothing.
const PREBUFFER = 0.06;   // s queued before a reply starts playing, against network jitter
const MAX = 12;           // s; more than this queued is dropped from the front (a stalled output). Over what Lotus sends before it gives
                          // up on a silent page (board.SILENT_S + LEAD): with 8, sound back just before lost the reply's first second
const TELL = 0.25;        // s of voice played between two messages saying how much

class Play extends AudioWorkletProcessor {
  constructor() {
    super();
    this.buf = new Float32Array(Math.ceil(MAX * sampleRate)); this.r = 0; this.w = 0;
    this.playing = false; this.played = this.told = 0;   // samples that went to the speaker; at the last message
    // It counts: room.js tells Lotus nothing until it has heard this. Every count says `playing` too, for an older room.js
    // from the browser's cache, which reads only that: without it, each count would end its half-duplex gate mid-reply.
    this.port.postMessage({played: 0, playing: false});
    this.rate = 0; this.t = 0; this.prev = 0;   // the resampler's place between chunks
    this.port.onmessage = (e) => {
      const m = e.data;
      if (m.flush) { this.r = this.w = 0; this.t = this.prev = 0; this.tell(false); return; }
      if (m.samples) this.push(new Float32Array(m.samples), m.rate);
    };
  }
  get queued() { return (this.w - this.r + this.buf.length) % this.buf.length; }
  // Linear interpolation that carries across chunks: positions are counted from the previous chunk's last sample
  // (index 0), so the stretch between two chunks is interpolated like any other.
  push(x, rate) {
    if (rate !== this.rate) { this.rate = rate; this.t = 0; this.prev = 0; }
    const step = rate / sampleRate, at = (i) => (i === 0 ? this.prev : x[i - 1]);
    let t = this.t;
    for (; t < x.length; t += step) {
      const k = Math.floor(t), f = t - k;
      this.buf[this.w] = at(k) + (at(k + 1) - at(k)) * f; this.w = (this.w + 1) % this.buf.length;
      if (this.w === this.r) this.r = (this.r + 1) % this.buf.length;   // full: drop the oldest
    }
    this.t = t - x.length; this.prev = x[x.length - 1];
  }
  tell(p) {
    if (this.played > this.told && (!p || this.played - this.told >= TELL * sampleRate)) {
      this.told = this.played; this.port.postMessage({played: Math.round(this.played / sampleRate * 1000), playing: p});
    }
    if (p !== this.playing) { this.playing = p; this.port.postMessage({playing: p}); }
  }
  process(_, outputs) {
    const out = outputs[0][0];
    if (!this.playing && this.queued < PREBUFFER * sampleRate) { out.fill(0); return true; }
    let i = 0;
    for (; i < out.length && this.r !== this.w; i++) { out[i] = this.buf[this.r]; this.r = (this.r + 1) % this.buf.length; }
    out.fill(0, i); this.played += i;
    for (let c = 1; c < outputs[0].length; c++) outputs[0][c].set(out);
    this.tell(this.r !== this.w || i === out.length);
    return true;
  }
}
registerProcessor("play", Play);
