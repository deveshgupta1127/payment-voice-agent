/**
 * Voice client (FR-45, FR-46, FR-56, SRD 3.7).
 *
 *  mic -> AudioWorklet (16 kHz PCM16 frames) -> ring prebuffer (~400 ms)
 *      -> WebSocket /ws/voice -> ... -> TTS audio frames -> playback queue
 *
 * The ring prebuffer streams *first* when the session opens, so the first
 * syllable of the very first utterance survives connection races (PD-17).
 * An `interrupt` control message is authoritative: playback stops and every
 * queued chunk is flushed immediately (barge-in, PD-19).
 */
"use strict";

const RING_FRAMES = 20;          // 20 x 20 ms = 400 ms prebuffer
const PLAYBACK_RATE = 16000;

const micButton = document.getElementById("micButton");
const statusDot = document.getElementById("statusDot");
const statusLabel = document.getElementById("statusLabel");
const transcript = document.getElementById("transcript");
const liveLine = document.getElementById("liveLine");
// spell mode + typed fallback (voice-plane features, see turn_manager.py)
const spellButton = document.getElementById("spellButton");
const spellPanel = document.getElementById("spellPanel");
const spellTitle = document.getElementById("spellTitle");
const spellLetters = document.getElementById("spellLetters");
const typeForm = document.getElementById("typeForm");
const typeInput = document.getElementById("typeInput");
let spellActive = false;

let ws = null;
let audioContext = null;
let workletNode = null;
let mediaStream = null;
let live = false;

const ring = [];                 // ArrayBuffers awaiting session start
let streaming = false;           // true once the socket is open (ring flushed)

// ---- playback queue -------------------------------------------------------

let nextPlayTime = 0;
let scheduledSources = [];

function enqueuePlayback(arrayBuffer) {
  if (!audioContext) return;
  const pcm = new Int16Array(arrayBuffer);
  if (pcm.length === 0) return;
  const floats = new Float32Array(pcm.length);
  for (let i = 0; i < pcm.length; i++) floats[i] = pcm[i] / 0x8000;

  const buffer = audioContext.createBuffer(1, floats.length, PLAYBACK_RATE);
  buffer.copyToChannel(floats, 0);
  const source = audioContext.createBufferSource();
  source.buffer = buffer;
  source.connect(audioContext.destination);

  const startAt = Math.max(audioContext.currentTime + 0.02, nextPlayTime);
  source.start(startAt);
  nextPlayTime = startAt + buffer.duration;
  scheduledSources.push(source);
  source.onended = () => {
    scheduledSources = scheduledSources.filter((s) => s !== source);
  };
}

function flushPlayback() {
  for (const source of scheduledSources) {
    try { source.stop(); } catch (_) { /* already ended */ }
  }
  scheduledSources = [];
  nextPlayTime = 0;
}

// ---- UI helpers ------------------------------------------------------------

function setState(value) {
  statusDot.className = `dot ${value}`;
  statusLabel.textContent = value;
}

function addLine(speaker, text) {
  const hint = transcript.querySelector(".hint");
  if (hint) hint.remove();
  const line = document.createElement("div");
  line.className = `line ${speaker}`;
  const who = document.createElement("span");
  who.className = "who";
  who.textContent = speaker === "user" ? "you" : "Mira";
  line.appendChild(who);
  line.appendChild(document.createTextNode(text));
  transcript.appendChild(line);
  transcript.scrollTop = transcript.scrollHeight;
}

function showPartial(text) {
  liveLine.hidden = !text;
  liveLine.textContent = text ? `… ${text}` : "";
}

/**
 * Spell-mode panel: {type:"spell", active, field, words:[["N","I",...],...]}.
 * Letters render as chips so the caller can verify visually — captions are
 * the exact channel; B/D/P are as confusable in the read-back as in the input.
 */
function renderSpell(message) {
  spellActive = Boolean(message.active);
  spellPanel.hidden = !spellActive;
  spellButton.classList.toggle("active", spellActive);
  spellButton.textContent = spellActive ? "Stop spelling" : "Spell it out";
  if (!spellActive) { spellLetters.replaceChildren(); return; }
  spellTitle.textContent = message.field === "digits" ? "Digits, one at a time…" : "Spelling, letter by letter…";
  const words = Array.isArray(message.words) ? message.words : [];
  const frag = document.createDocumentFragment();
  if (words.length === 0) {
    const empty = document.createElement("span");
    empty.className = "spell-empty";
    empty.textContent = "listening for the first letter…";
    frag.appendChild(empty);
  }
  for (const word of words) {
    const w = document.createElement("span");
    w.className = "spell-word";
    for (const ch of word) {
      const chip = document.createElement("span");
      chip.className = "spell-chip" + (/^[-'.•]$/.test(ch) ? " punct" : "");
      chip.textContent = ch;
      w.appendChild(chip);
    }
    frag.appendChild(w);
  }
  spellLetters.replaceChildren(frag);
}

function sendControl(payload) {
  if (ws && ws.readyState === WebSocket.OPEN) ws.send(JSON.stringify(payload));
}

// ---- session lifecycle -----------------------------------------------------

async function start() {
  micButton.disabled = true;
  setState("connecting");
  try {
    mediaStream = await navigator.mediaDevices.getUserMedia({
      audio: {
        channelCount: 1,
        echoCancellation: true,   // keeps the agent's own voice out of the mic (PD-19)
        noiseSuppression: true,
        autoGainControl: true,
      },
    });
    audioContext = new AudioContext();
    await audioContext.audioWorklet.addModule("audio-worklet.js");
    workletNode = new AudioWorkletNode(audioContext, "pcm-capture");
    audioContext.createMediaStreamSource(mediaStream).connect(workletNode);
    workletNode.port.onmessage = (event) => handleFrame(event.data);
  } catch (err) {
    setState("error");
    statusLabel.textContent = "microphone unavailable — use the text CLI";
    micButton.disabled = false;
    return;
  }

  const scheme = location.protocol === "https:" ? "wss" : "ws";
  ws = new WebSocket(`${scheme}://${location.host}/ws/voice`);
  ws.binaryType = "arraybuffer";

  ws.onopen = () => {
    ws.send(JSON.stringify({ type: "start" }));
    // PD-17: flush the ring prebuffer first, then stream continuously.
    for (const frame of ring) ws.send(frame);
    ring.length = 0;
    streaming = true;
    live = true;
    micButton.textContent = "Stop";
    micButton.classList.add("live");
    micButton.disabled = false;
    spellButton.hidden = false;
    typeForm.hidden = false;
    setState("listening");
  };

  ws.onmessage = (event) => {
    if (typeof event.data === "string") {
      handleControl(JSON.parse(event.data));
    } else {
      enqueuePlayback(event.data);
    }
  };

  ws.onclose = () => stop(false);
  ws.onerror = () => setState("error");
}

function handleFrame(arrayBuffer) {
  if (streaming && ws && ws.readyState === WebSocket.OPEN) {
    ws.send(arrayBuffer);
  } else {
    ring.push(arrayBuffer);
    if (ring.length > RING_FRAMES) ring.shift();
  }
}

function handleControl(message) {
  switch (message.type) {
    case "interrupt":            // authoritative over any buffered audio (SRD 3.7)
      flushPlayback();
      break;
    case "captions":
      if (message.partial) showPartial(message.partial);
      if (message.final) {
        showPartial("");
        addLine(message.speaker === "agent" ? "agent" : "user", message.final);
      }
      break;
    case "state":
      setState(spellActive && message.value === "listening" ? "spelling" : message.value);
      break;
    case "spell":
      renderSpell(message);
      if (spellActive && statusDot.className.indexOf("listening") !== -1) setState("spelling");
      if (!spellActive && statusDot.className.indexOf("spelling") !== -1) setState("listening");
      break;
    case "closed":
      if (message.reason === "completed") {
        // Natural end: payment flow finished and the agent said its goodbye.
        setState("done");
        statusLabel.textContent = "conversation complete — thank you!";
        stop(false, { drain: true }); // let the goodbye audio finish playing
      } else if (message.reason === "closed_failed") {
        setState("done");
        statusLabel.textContent = "session ended (security limit reached)";
        stop(false, { drain: true });
      } else if (message.reason === "missing_sarvam_key") {
        setState("error");
        statusLabel.textContent = "server has no SARVAM_API_KEY — voice disabled (text CLI still works)";
        stop(false);
      } else {
        setState("error");
        statusLabel.textContent = `session closed: ${message.reason}`;
        stop(false);
      }
      break;
    default:
      break;
  }
}

function stop(sendStop = true, opts = {}) {
  if (!live && !ws) return;
  const drain = Boolean(opts.drain); // finish playing buffered agent audio (goodbye)
  live = false;
  streaming = false;
  try {
    if (sendStop && ws && ws.readyState === WebSocket.OPEN) {
      ws.send(JSON.stringify({ type: "stop" }));
    }
    if (ws) ws.close();
  } catch (_) { /* closing anyway */ }
  ws = null;
  if (!drain) flushPlayback();
  if (workletNode) { workletNode.disconnect(); workletNode = null; }
  if (mediaStream) { mediaStream.getTracks().forEach((t) => t.stop()); mediaStream = null; }
  if (audioContext) {
    const ctx = audioContext;
    audioContext = null;
    if (drain) {
      const waitMs = Math.max(0, (nextPlayTime - ctx.currentTime) * 1000) + 400;
      setTimeout(() => { try { ctx.close(); } catch (_) { /* already closed */ } }, waitMs);
    } else {
      ctx.close();
    }
  }
  micButton.textContent = "Start conversation";
  micButton.classList.remove("live");
  micButton.disabled = false;
  spellButton.hidden = true;
  typeForm.hidden = true;
  renderSpell({ active: false });
  const keep = statusDot.className.indexOf("error") !== -1 || statusDot.className.indexOf("done") !== -1;
  if (!keep) setState("idle");
}

micButton.addEventListener("click", () => (live ? stop() : start()));

// Spell mode toggle: the server decides what is being spelled from the agent's
// state (name vs digits) and reconfigures STT for raw letter capture.
spellButton.addEventListener("click", () => { if (live) sendControl({ type: "spell" }); });

// Typed fallback: exact input, bypasses STT entirely (the efficient system
// knows when voice is the wrong tool — e.g. a 29-letter surname).
typeForm.addEventListener("submit", (event) => {
  event.preventDefault();
  const text = typeInput.value.trim();
  if (!text || !live) return;
  sendControl({ type: "text", text });
  typeInput.value = "";
});
