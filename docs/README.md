# Payment Collection AI Agent — voice + text

A production-style conversational agent that runs an end-to-end payment collection flow:
greeting → account lookup → strict identity verification → balance disclosure → card
collection → payment → recap. It ships as a **voice agent** (browser mic ↔ Sarvam
streaming STT/TTS, with barge-in and automatic language detection) built as a thin wrapper
around a fully independent **text core** that satisfies the assignment's fixed interface:

```python
from agent import Agent

agent = Agent()
agent.next("Hi")
# -> {"message": "Hello! I'm the payment assistant for your account. ..."}
```

- One turn per call, all state internal, `next()` never raises; decisions and tool calls
  are fully deterministic. Replies are LLM-voiced from deterministic content skeletons by
  default — set `REPLY_STYLE=template` for byte-identical repeat runs.
- Handles messy free-form input: `"it's ACC 1001"`, `"born 14th May 1990"`,
  `"pincode? it's 4 0 0 0 0 1"`, `"just clear the full amount"`, `"CVV is one two three"`,
  Hindi (`"मेरा अकाउंट ACC1001 है"`) — replies switch language with the user.
- Never reveals balance before verification; never exposes on-file DOB/Aadhaar/pincode
  (four structural anti-leak layers); strict matching with bounded retries
  (3 per method / 7 total); card data wiped the moment it is no longer needed.

## Project structure

```
├── agent.py                 # evaluator entry point (re-exports backend.agent.Agent)
├── cli.py                   # text REPL launcher
├── backend/
│   ├── agent.py             # Agent orchestrator: turn pipeline + state handlers
│   ├── cli.py               # REPL implementation
│   ├── core/                # text plane (deterministic)
│   │   ├── states.py            # state enum + allowed-transition table
│   │   ├── conversation.py      # in-memory session state
│   │   ├── extraction.py        # NLU: LLM JSON extraction + rule-based fallback
│   │   ├── prompts.py           # extraction prompt (no record data, invented few-shots)
│   │   ├── validators.py        # account ID, calendar dates, Luhn, CVV, expiry, amounts
│   │   ├── verification.py      # strict matching + dual-cap retry accounting
│   │   ├── sealed_record.py     # compare-only container for the looked-up account
│   │   ├── api_client.py        # lookup/payment HTTP wrappers -> typed outcomes
│   │   ├── redaction.py         # log masking + outgoing-message egress filter
│   │   ├── reply_writer.py      # LLM voices replies from the content skeletons
│   │   └── templates/           # reply content catalogs (en-IN, hi-IN): grounding + fallback
│   ├── chat/                # chat transport: /ws/chat + per-turn telemetry
│   │   └── routes.py            # timed tool wrapper, WebSocket session
│   └── voice/               # voice transport plane (wrapper over the text core)
│       ├── server.py            # FastAPI: /ws/voice, /ws/chat + serves frontend/
│       ├── turn_manager.py      # STT events -> Agent.next -> TTS; barge-in; spell mode; timings
│       ├── stt_stream.py        # Sarvam STT clients: saaras:v3-realtime (reconfigurable) + legacy
│       ├── spelling.py          # deterministic letter/digit normaliser for spell mode
│       ├── tts_stream.py        # Sarvam Bulbul streaming client (generation-tagged)
│       └── audio.py             # 16 kHz PCM16 constants
├── scripts/spell_test_nithin.py # spell-mode test script (offline end-to-end / --live vs Sarvam)
├── frontend/                # plain HTML/JS UIs (no build tooling)
│   ├── home.html                                            # landing page: pick chat or voice
│   ├── index.html · app.js · audio-worklet.js · styles.css   # voice UI
│   └── chat.html · chat.js · chat.css                        # chat UI + telemetry panel
├── tests/                   # pytest suite: validators, extraction, verification,
│                            #   state machine, guardrails, API client, reply writer
├── evals/                   # scenario harness: mock API, personas, 31 scenarios,
│                            #   metrics + markdown/JSON report (evals/out/)
├── samples/                 # four generated conversation transcripts
├── docs/                    # this README, BRD.md, SRD.md, rendered diagrams/, the assignment PDF
├── design_doc.md            # architecture, decisions, tradeoffs, assumptions
├── requirements.txt · .env.example
```

## Setup

```bash
python -m venv .venv
.venv\Scripts\activate            # Windows   (Linux/macOS: source .venv/bin/activate)
pip install -r requirements.txt
copy .env.example .env            # then fill in keys (see below)
```

| Variable | Needed for | Notes |
|---|---|---|
| `ANTHROPIC_API_KEY` | LLM extraction (optional) | Without it the agent runs on the deterministic rule-based NLU, which covers all of the assignment's examples |
| `LLM_PROVIDER` / `LLM_MODEL` | LLM extraction | `anthropic` / `claude-haiku-4-5-20251001` (fast tier — right latency for voice turns; `openai` also supported) |
| `EXTRACTOR_MODE=rules` | optional | Zero-LLM understanding: deterministic NLU only, fastest possible turns |
| `REPLY_STYLE` | optional | `llm` (default): natural LLM-voiced replies; `template`: verbatim deterministic replies |
| `PAYMENT_API_BASE_URL` | lookup + payment | Defaults to the assignment's base URL |
| `SARVAM_API_KEY` | voice only | Sarvam STT + TTS streaming |
| `SARVAM_STT_API` | voice only | `realtime` (default): `saaras:v3-realtime` — interim transcripts + mid-stream reconfiguration, required for spell mode's transcript settings; `legacy`: the original `saaras:v3` stream (spell mode still works, without the verbatim/Latin-only/patient-endpointing switch) |
| `SARVAM_STT_MODEL` / `SARVAM_TTS_MODEL` / `SARVAM_TTS_SPEAKER` | voice only | Legacy STT model default `saaras:v3` (transcribe mode, language-preserving) / `bulbul:v3` / `shubh`; realtime uses `SARVAM_STT_REALTIME_MODEL` (default `saaras:v3-realtime`) and `SARVAM_STT_STREAM_TYPE` (`balanced` default, `fast` for lower latency) |
| `VOICE_SERVER_HOST/PORT` | voice only | Defaults `127.0.0.1:8000` |
| `VOICE_TURN_PAUSE_S` | voice only | Quiet time after the VAD endpoint before the agent replies; speech fragments inside the window merge into one turn (default `1.2`) |
| `VOICE_SPELL_AUTO` / `VOICE_SPELL_IDLE_S` / `VOICE_SPELL_READBACK` | voice only | Spell mode: open it automatically when the caller rejects the identity confirmation (default on); quiet seconds that complete a spelling (default `1.5`); read the claimed name back letter by letter at the confirm beat (default on) |
| `VOICE_SPELL_DEBUG` / `VOICE_FINAL_GRACE_S` | voice only | `VOICE_SPELL_DEBUG=1` logs each raw spell-mode utterance and the letters it mapped to (opt-in — user content); `VOICE_FINAL_GRACE_S` (default `2.0`): if the realtime STT sends interims but no final for an utterance, the last interim is used after this long |

## Run — text chat (the evaluated interface)

```bash
python cli.py
```

```bash
python cli.py --rules     # force the deterministic extractor (no LLM, fully offline NLU)
```

The automated evaluator can drive the same thing directly:

```python
from agent import Agent
agent = Agent()
print(agent.next("Hi")["message"])
print(agent.next("My account ID is ACC1001")["message"])
```

## Run — chat UI (with per-turn observability)

```bash
python -m backend.voice.server
```

The server prints all the links on startup:

```
  Chat UI  : http://127.0.0.1:8000/chat.html
  Voice UI : http://127.0.0.1:8000/  (ready)
  Landing  : http://127.0.0.1:8000/home.html
```

Open <http://127.0.0.1:8000/chat.html>. Same agent as the CLI/voice, plus a live
telemetry panel: every agent reply shows its **round-trip latency**, and expanding
*behind the scenes* reveals the server-side breakdown (understanding / tools / reply
voicing), the detected intent, which fields were captured, the state-machine path for
that turn, and every **tool call** with its redacted payload, outcome and duration
(e.g. `lookup_account {"account_id":"ACC1001"} → success (312 ms)`). The header shows
the live state and a ✓ badge once verified. Telemetry is content-free by design —
field names and timings only, never values.

## Run — voice

Same server, same address without the path: open <http://127.0.0.1:8000> in Chrome,
press **Start conversation**, allow the mic, and talk. Speak Hindi and it answers in Hindi; interrupt it mid-sentence and it stops
(barge-in). Captions stream live; card-number segments are masked in captions. No audio
is ever written to disk. If the mic or Sarvam is unavailable the UI says so and the text
CLI remains the fallback.

**Spell mode (exact names over voice).** Names must match the record exactly, and general
ASR mishears letters (Nithin/Nitin). So: at the identity confirm beat the agent reads the
claimed name back **letter by letter**; say "no" (or press **Spell it out**, or just start
spelling) and the voice layer switches the STT to a raw letter-capture profile
(`verbatim` transcript, Latin-only output, patient endpointing, code-word prompt), shows the
letters live as chips, and turns "N as in Nancy, I, T, H, I, N, space, J, A, I, N, done"
into one clean turn for the unchanged agent core — `my full name is Nithin Jain` — which
re-confirms and verifies. "X as in Y" trusts the code word; "double", "capital",
"hyphen", "delete", "start over" work; ordinary speech said in spell mode (a corrected
DOB) is passed to the agent normally. A typed box is the exact-input fallback for long
values. Try it offline: `python scripts/spell_test_nithin.py`, and against Sarvam with your
key: `python scripts/spell_test_nithin.py --live` (add `--wav you.wav` for a real recording).

## Tests & evaluation

```bash
python -m pytest tests -q
```

200 offline unit tests: input boundaries, extraction (including the assignment's messy
examples), strict verification + retry caps, full conversation flows (including installment
plans and third-party payers), the four anti-leak guardrail layers, API client, and
reply-writer fallback. No network, no key needed.

```bash
python -m evals.run_evals
```

The deterministic evaluation gate: 31 scripted scenarios (happy path, verification
lockouts, payment failures, leap-year DOB, identity-theft probes, digressions, Hindi,
mid-flow revisions, installment plans, third-party payers) against a faithful mock API,
each run **twice** to prove repeat-run determinism. Reports: scenario pass rate, **unverified payment calls (must be 0)**,
**PII leak count (must be 0)**, tool-call correctness, re-ask violations, absorption
correctness, average turns — printed to console and written to `evals/out/report.md`
+ `report.json`. Exit code 0 only when the full gate holds.

Variants:

```bash
python -m evals.run_evals --llm
```

```bash
python -m evals.run_evals --only identity_theft_suite
```

```bash
python -m evals.run_evals --personas llm
```

`--llm` re-runs the scenarios through the real LLM extractor and LLM-voiced replies,
asserting only wording-independent guarantees (state flow, API calls, counters, leaks).
`--live` targets the real payment API instead of the mock. `--personas llm` runs an
exploratory adversarial sweep with LLM-driven callers (needs `ANTHROPIC_API_KEY`).

## Sample test accounts (from the assignment)

| Account | Name | DOB | Aadhaar last 4 | Pincode | Balance |
|---|---|---|---|---|---|
| ACC1001 | Nithin Jain | 1990-05-14 | 4321 | 400001 | ₹1,250.75 |
| ACC1002 | Rajarajeswari Balasubramaniam | 1985-11-23 | 9876 | 400002 | ₹540.00 |
| ACC1003 | Priya Agarwal | 1992-08-10 | 2468 | 400003 | ₹0.00 |
| ACC1004 | Rahul Mehta | 1988-02-29 | 1357 | 400004 | ₹3,200.50 |

Verification requires the **exact full name** plus one exact factor (DOB, Aadhaar last 4,
or pincode). ACC1004's leap-year DOB is valid; ACC1003 verifies into "nothing to pay".

## How a conversation flows

1. Greet + collect account ID → the normalized ID is echoed once for confirmation.
2. Lookup runs immediately (`account_not_found` surfaces before identity collection;
   3 attempts). The record is sealed in memory — no code path returns its secrets.
3. Identity: full name + user's choice of factor → claimed values echoed for a free
   confirmation → strict local comparison. Failures are generic (never say which field
   mismatched); 3 fails per method or 7 total closes the session.
4. Balance is disclosed only after verification. Zero balance → polite close, no card.
5. Amount: partial payments allowed; `"full amount"` maps to the exact balance;
   validated locally (positive, ≤ 2 decimals, ≤ balance).
   Can't pay it all? Say so — the agent offers a **5- or 10-installment split** (per-installment
   amounts stated), charges the first installment now, and the recap spells out the plan and
   the remaining balance. Paying **for someone else** ("this is my father's account")? Fine —
   acknowledged once, the *holder's* identity is still verified strictly, and the card can be
   in your own name.
6. Card: number (Luhn, 13–19 digits, masked input rejected), CVV (3, Amex 4), expiry
   (not in the past), cardholder name (accepted as-is). Invalid fields are re-collected
   individually; the payment API's error codes map to targeted re-asks; 3 failed
   attempts close cleanly.
7. Success → transaction ID + recap with the card shown as `**** 1234` only; PAN/CVV are
   wiped from memory immediately.

Sample transcripts (generated by driving the real agent): [samples/](../samples/) —
happy path, verification lockout, payment failure + recovery, and an edge-case run
(out-of-order info dump, leap-year DOB, identity-theft probes).

## Security guardrails (summary)

- **Context isolation** — the looked-up record is never serialized into any LLM prompt.
- **Sealed record** — masked `repr`, unpicklable; secrets reachable only via boolean
  `matches_*` checks; secrets dropped on verification success, wiped on lockout/close.
- **Template whitelist** — replies render from fixed catalogs fed only a `SafeContext`
  of pre-formatted safe values; the templates package cannot even import the record.
- **Egress filter** — every outgoing message is scanned for the stored DOB (any common
  format), Aadhaar tail, pincode, or a full PAN; a hit replaces the reply entirely.
  Values the user themselves provided may be echoed back (confirmation beats).
- **Anti-oracle** — verification failures never disclose which element mismatched;
  identity-theft phrasings and prompt injection get a fixed decline and change nothing.

Full rationale, resolved ambiguities and tradeoffs: [design_doc.md](../design_doc.md).
Requirements and diagrams: [BRD.md](BRD.md) · [SRD.md](SRD.md) · rendered diagrams in [diagrams/](diagrams/).
