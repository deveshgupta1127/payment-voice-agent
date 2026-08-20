/**
 * Chat client: conversation thread on the left, per-turn latency analysis on
 * the right (state path, intent, captured fields, tool calls) fed by the
 * server's content-free telemetry.
 */
"use strict";

const thread = document.getElementById("thread");
const telemetry = document.getElementById("telemetry");
const input = document.getElementById("input");
const sendBtn = document.getElementById("send");
const stateChip = document.getElementById("stateChip");
const verifiedChip = document.getElementById("verifiedChip");
const newSessionBtn = document.getElementById("newSession");

let ws = null;
let sentAt = 0;       // performance.now() when the user hit enter
let waiting = false;
let typingEl = null;
let turnNumber = 0;

function connect() {
  const scheme = location.protocol === "https:" ? "wss" : "ws";
  ws = new WebSocket(`${scheme}://${location.host}/ws/chat`);

  ws.onopen = () => {
    stateChip.textContent = "GREETING";
    stateChip.className = "chip state-live";
    input.disabled = false;
    sendBtn.disabled = false;
    input.focus();
  };

  ws.onmessage = (event) => {
    const message = JSON.parse(event.data);
    if (message.type !== "reply") return;
    const roundTripMs = performance.now() - sentAt;
    removeTyping();
    turnNumber += 1;
    addAgentBubble(message.text, roundTripMs, turnNumber);
    addTurnCard(turnNumber, roundTripMs, message.meta || {});
    updateChips(message.meta || {});
    waiting = false;
    sendBtn.disabled = false;
    input.focus();
  };

  ws.onclose = () => {
    stateChip.textContent = "disconnected";
    stateChip.className = "chip";
    input.disabled = true;
    sendBtn.disabled = true;
  };
}

function updateChips(meta) {
  if (meta.state) {
    stateChip.textContent = meta.state;
    stateChip.className = "chip " + (meta.state.startsWith("CLOSED") ? "state-closed" : "state-live");
  }
  verifiedChip.hidden = !meta.verified;
}

// ---- left pane: conversation -----------------------------------------------

function addUserBubble(text) {
  clearHint(thread);
  const bubble = document.createElement("div");
  bubble.className = "bubble user";
  bubble.innerHTML = `<span class="who">you</span>`;
  const body = document.createElement("div");
  body.className = "body";
  body.textContent = text;
  bubble.appendChild(body);
  thread.appendChild(bubble);
  scrollDown(thread);
}

function addAgentBubble(text, roundTripMs, turn) {
  const bubble = document.createElement("div");
  bubble.className = "bubble agent";
  bubble.innerHTML = `<span class="who">Mira</span>`;
  const body = document.createElement("div");
  body.className = "body";
  body.textContent = text;
  bubble.appendChild(body);

  // latency chip links to the matching analysis card on the right
  const chip = document.createElement("button");
  chip.className = "latency-chip";
  chip.textContent = `⏱ ${(roundTripMs / 1000).toFixed(2)} s · turn ${turn} ▸`;
  chip.addEventListener("click", () => focusTurnCard(turn));
  bubble.appendChild(chip);

  thread.appendChild(bubble);
  scrollDown(thread);
}

// ---- right pane: turn analysis ------------------------------------------------

function addTurnCard(turn, roundTripMs, meta) {
  clearHint(telemetry);
  const card = document.createElement("div");
  card.className = "turn-card";
  card.id = `turn-${turn}`;

  const title = document.createElement("div");
  title.className = "turn-title";
  title.innerHTML = `<span>Turn ${turn}</span>`;
  const lat = document.createElement("span");
  lat.className = "lat";
  lat.textContent = `${(roundTripMs / 1000).toFixed(2)} s`;
  title.appendChild(lat);
  card.appendChild(title);

  const grid = document.createElement("div");
  grid.className = "meta-table";
  const row = (k, v, cls = "v") => {
    const kEl = document.createElement("span");
    kEl.className = "k";
    kEl.textContent = k;
    const vEl = document.createElement("span");
    vEl.className = cls;
    vEl.textContent = v;
    grid.append(kEl, vEl);
  };

  row("round-trip", `${roundTripMs.toFixed(0)} ms (enter → reply rendered)`);
  if (meta.server_ms != null) {
    const network = Math.max(0, roundTripMs - meta.server_ms);
    row("server turn", `${meta.server_ms} ms (network+queue ≈ ${network.toFixed(0)} ms)`);
  }
  if (meta.extract_ms) row("· understanding", `${meta.extract_ms} ms (${meta.extractor || "?"})`);
  const toolsMs = (meta.tools || []).reduce((a, t) => a + (t.ms || 0), 0);
  if (toolsMs) row("· tools", `${toolsMs.toFixed(0)} ms`);
  if (meta.reply_voice_ms) row("· reply voicing", `${meta.reply_voice_ms} ms (${meta.reply_mode})`);

  if (meta.intent) row("intent", meta.intent);
  if ((meta.captured || []).length) row("captured", meta.captured.join(", "));
  if ((meta.states || []).length > 1) {
    row("state path", meta.states.join(" → "));
  } else if (meta.state) {
    row("state", `${meta.state} (unchanged)`);
  }

  const tools = meta.tools || [];
  if (tools.length === 0) {
    row("tools used", "none — local turn");
  } else {
    for (const t of tools) {
      row(`tool: ${t.tool}`, `${JSON.stringify(t.payload)} → ${t.outcome} (${t.ms} ms)`, "tool");
    }
  }
  if (meta.egress_ok === false) row("egress filter", "BLOCKED a reply candidate", "warn");

  card.appendChild(grid);
  telemetry.appendChild(card);
  scrollDown(telemetry);
}

function focusTurnCard(turn) {
  const card = document.getElementById(`turn-${turn}`);
  if (!card) return;
  card.scrollIntoView({ behavior: "smooth", block: "center" });
  card.classList.add("flash");
  setTimeout(() => card.classList.remove("flash"), 1200);
}

// ---- shared helpers -------------------------------------------------------------

function showTyping() {
  typingEl = document.createElement("div");
  typingEl.className = "typing";
  typingEl.textContent = "Mira is thinking…";
  thread.appendChild(typingEl);
  scrollDown(thread);
}

function removeTyping() {
  if (typingEl) { typingEl.remove(); typingEl = null; }
}

function clearHint(container) {
  const hint = container.querySelector(".hint");
  if (hint) hint.remove();
}

function scrollDown(el) {
  el.scrollTop = el.scrollHeight;
}

function send() {
  const text = input.value.trim();
  if (!text || waiting || !ws || ws.readyState !== WebSocket.OPEN) return;
  addUserBubble(text);
  input.value = "";
  waiting = true;
  sendBtn.disabled = true;
  sentAt = performance.now();
  ws.send(JSON.stringify({ type: "user", text }));
  showTyping();
}

sendBtn.addEventListener("click", send);
input.addEventListener("keydown", (e) => { if (e.key === "Enter") send(); });
newSessionBtn.addEventListener("click", () => location.reload());

connect();
