/**
 * PCM capture worklet (FR-45): downsamples the mic from the context rate
 * (typically 48 kHz) to 16 kHz mono PCM16 and posts fixed 20 ms frames
 * (320 samples / 640 bytes) to the main thread.
 *
 * Runs off the main thread; the ~400 ms ring prebuffer that protects the
 * first syllable (PD-17) lives in app.js on top of these frames.
 */
const TARGET_RATE = 16000;
const FRAME_SAMPLES = 320; // 20 ms @ 16 kHz

class PCMCaptureProcessor extends AudioWorkletProcessor {
  constructor() {
    super();
    this.ratio = sampleRate / TARGET_RATE; // e.g. 3.0 for 48 kHz
    this.readPos = 0;                      // fractional read pointer into the residual buffer
    this.residual = new Float32Array(0);
    this.frame = new Int16Array(FRAME_SAMPLES);
    this.frameFill = 0;
  }

  process(inputs) {
    const channel = inputs[0] && inputs[0][0];
    if (!channel || channel.length === 0) return true;

    // Append the new samples to the residual buffer.
    const merged = new Float32Array(this.residual.length + channel.length);
    merged.set(this.residual, 0);
    merged.set(channel, this.residual.length);

    // Linear-interpolation downsample from `sampleRate` to 16 kHz.
    let pos = this.readPos;
    while (pos + 1 < merged.length) {
      const i = Math.floor(pos);
      const frac = pos - i;
      const sample = merged[i] * (1 - frac) + merged[i + 1] * frac;
      const clamped = Math.max(-1, Math.min(1, sample));
      this.frame[this.frameFill++] = clamped < 0 ? clamped * 0x8000 : clamped * 0x7fff;
      if (this.frameFill === FRAME_SAMPLES) {
        // Transfer a copy so the local frame buffer can be reused.
        const out = this.frame.slice().buffer;
        this.port.postMessage(out, [out]);
        this.frameFill = 0;
      }
      pos += this.ratio;
    }

    // Keep the unconsumed tail for the next callback.
    const consumed = Math.floor(pos);
    this.residual = merged.slice(consumed);
    this.readPos = pos - consumed;
    return true;
  }
}

registerProcessor("pcm-capture", PCMCaptureProcessor);
