"""Audio format constants shared across the voice pipeline (BRD constraint:
Sarvam streaming STT accepts raw PCM at 16 kHz, so the whole capture chain is
fixed to 16 kHz mono PCM16)."""

SAMPLE_RATE = 16_000          # Hz, mono (client frames: 20 ms = 320 samples = 640 bytes;
                              # client ring prebuffer ~400 ms, see frontend/app.js)
PROTECTED_WINDOW_S = 0.25     # echo-protection after playback start (PD-19)
