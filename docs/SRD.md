# Software Requirements Document (SRD)
## Payment Collection AI Agent

| Field | Value |
|---|---|
| Project | Production-Ready Payment Collection AI Agent |
| Version | 3.0 (as-built: two-tier data model, LLM-voiced replies, conversational policies, chat UI with telemetry) |
| Status | Final — matches the implemented system |
| Parent Document | BRD v3.0 (business requirements BR-01 to BR-32, policy decisions PD-1 to PD-31) |

---

## 1. Introduction

### 1.1 Purpose
This document specifies the functional and non-functional software requirements, external interfaces, technology stack (with alternatives considered), and data specifications for the Payment Collection AI Agent, delivered as a voice agent with a preserved text core.

### 1.2 System Overview
The system has one agent core and two transport planes over it (`backend/` holds all Python; `frontend/` holds both browser UIs; a root-level `agent.py` shim preserves the evaluator's import contract).

**Voice transport plane (`backend/voice`).** A browser front end captures microphone audio continuously at 16 kHz mono PCM16 through an AudioWorklet with a ring prebuffer, and streams it over a full-duplex WebSocket to the server, which batches frames to ~100 ms and relays them to Sarvam's streaming STT socket (`saaras:v3`, `mode=transcribe` so transcripts stay in the spoken language, `vad_signals` enabled, automatic language detection via `language_code=unknown`). VAD events drive turn-taking: `START_SPEECH` during agent playback triggers barge-in (stop playback, flush the queue, cancel in-flight synthesis, drop stale chunks by generation tag); `END_SPEECH` plus the utterance-final transcript feed an utterance-merge window (`VOICE_TURN_PAUSE_S`, default 1.2 s) so fragments spoken across thinking pauses reach the agent as one message. The reply text is streamed to Sarvam's `bulbul:v3` TTS WebSocket (`speech_sample_rate: 16000`), whose audio chunks are forwarded to the browser for first-chunk playback; when the agent reaches a terminal state and the goodbye audio finishes, the session closes itself politely.

**Chat transport plane (`backend/chat`).** A browser chat UI over `/ws/chat`, one Agent per socket. Each turn returns the reply plus a content-free telemetry block (stage timings, intent, captured field names, state path, timed tool calls with redacted payloads) rendered in the UI's per-turn analysis panel (PD-27).

**Agent core plane (`backend/agent.py` + `backend/core`).** The assignment-mandated text interface, one turn per call:

```
message -> extraction (LLM prompted-JSON and/or rule engine) -> deterministic validation
        -> intent-gated absorption into two-tier session memory -> global intercepts
        -> state machine transition -> optional API call
        -> content skeleton (localized templates via SafeContext)
        -> LLM reply voicing (skeleton fallback) -> egress filter -> reply
```

The LLM appears at exactly two seams — understanding input and voicing output — and never in control flow, verification decisions, validation, or API payload construction. All security-relevant and correctness-relevant logic is deterministic Python. The core runs standalone as a chatbot (CLI or automated evaluator) with zero changes; both transport planes are strictly wrappers around `Agent.next()`.

The agent presents a configurable persona (`AGENT_NAME`, default **Mira**) used in greetings and self-introductions in both languages; identity questions ("who are you?", "आप कौन हैं?") are always answered with it and never spend the digression budget (PD-31).

### 1.3 Data Flow

How data moves through one turn, and — crucially — which data can reach which component. Solid arrows are data movement; dotted arrows are the *only* channels through which record secrets travel (boolean comparisons and detection variants), and nothing else has a path to them.

![Figure 1.3 — Data flow: which data can reach which component](diagrams/SRD-1.png)

*Figure 1.3 — Data flow: which data can reach which component. Rendered from the mermaid source below; the source remains the editable master.*

```mermaid
flowchart TB
    U([User message]) --> EX
    U --> RULES

    subgraph NLU[1. Understanding - LLM territory, sees ONLY the message and state name]
        EX[LLM extraction - prompted JSON, 8s budget] --> MERGE[merge and intent gate]
        RULES[Rule engine - deterministic NLU] --> MERGE
        MERGE --> CAND[/typed candidate - intent and fields/]
    end

    CAND --> VAL[2. Validators - Luhn, calendar dates, CVV and expiry, amount bounds, ID and PIN and Aadhaar shape]
    VAL --> ABS[3. Absorb, the single writer - identity fields always, money and card only on info-providing turns]

    subgraph MEM[Session memory - in-process only, dies with the Agent]
        T1[(Tier 1 user-given - claimed name, DOB, Aadhaar, pincode, amount, card fields, flags. Always echoable)]
        T2[(Tier 2 API-received - SealedAccountRecord. Compare-only, masked repr, unpicklable)]
        CTR[(Counters and budgets - 3 per method, 7 total, lookups 3, declines 3, transport 3, corrections 3, asides 2)]
        ST[(state and trace)]
    end

    ABS --> T1
    ABS --> CTR
    SM[4. State machine - transition table, intercepts, retry caps] <--> ST
    T1 --> SM
    CTR <--> SM
    SM -. matches name, dob, aadhaar, pincode as boolean only .-> T2

    SM -->|account id after confirm| API1[/POST lookup-account/]
    API1 -->|raw JSON sealed at the client boundary| T2
    SM -->|validated payload only when verified| API2[/POST process-payment/]
    API2 -->|typed outcome| SM

    SM -->|template key and SafeContext with whitelisted slots only| SK[5. Content skeleton - en-IN and hi-IN catalogs]
    SK -->|skeleton text| RW[6. Reply writer - LLM voicing, fact-verbatim, skeleton fallback]
    RW --> EG[7. Egress filter - allow Tier 1 echoes, block Tier 2 variants, mask PANs]
    T1 -. claimed values allowance .-> EG
    T2 -. detection variants only .-> EG
    EG --> R([Reply])

    T2 -.->|on verification success - drop secrets, keep balance, declassify name| T1
```

Key properties visible in the diagram: (a) neither LLM box has any incoming edge from memory — the extraction call sees the message and the state name, the reply writer sees only the already-safe skeleton; (b) Tier 2 has exactly two outgoing edge types, both non-value (booleans to the state machine, detection variants to the filter); (c) money can move only along the one edge that leaves the state machine after verification; (d) every reply crosses the egress filter, including LLM-voiced wording.

### 1.4 Agent Turn Flow

The decision sequence inside `Agent.next()` for one message. Diamond nodes are deterministic code decisions; the LLM never appears in a diamond.

![Figure 1.4 — Agent turn flow: the decision sequence inside one Agent.next() call](diagrams/SRD-2.png)

*Figure 1.4 — Agent turn flow: the decision sequence inside one Agent.next() call. Rendered from the mermaid source below; the source remains the editable master.*

```mermaid
flowchart TD
    IN([next user_input]) --> LANG[detect or apply language]
    LANG --> TERM{terminal state?}
    TERM -->|yes| CLOSEDMSG[polite closed message and summary]
    TERM -->|no| EXTRACT[extract - LLM and rules give intent and candidates]
    EXTRACT --> SENS{sensitive ask or injection?}
    SENS -->|yes and unverified| DECL[fixed refusal - no absorb, no state, no attempts]
    SENS -->|yes and verified| VINFO[name and balance only, factors still refused]
    SENS -->|no| ABSORB[validate and absorb - identity always, money and card if giving info, on-behalf and affordability flags]
    ABSORB --> STOP{stop or pending stop?}
    STOP -->|confirm-once flow| STOPX[close with summary or resume]
    STOP -->|no| ROUTE{current state}

    ROUTE -->|GREETING or COLLECT_ID| IDS[normalize ID and echo for yes or no]
    ROUTE -->|CONFIRM_ID| CONF{affirm?}
    CONF -->|yes| LOOK[lookup tool, seal record, arm filter]
    CONF -->|no or correction| IDS
    LOOK -->|404 three times| CF1[[CLOSED_FAILED]]
    LOOK -->|200| IDENT[COLLECT_IDENTITY - name and one factor, on-behalf ack once, menu if needed]
    ROUTE -->|COLLECT_IDENTITY or CONFIRM_DETAILS| IDENT
    IDENT --> ECHO[echo claimed name and factor for yes or no, corrections free, soft guard at 3]
    ECHO -->|affirm| VERIFY{strict local compare - name exact AND one factor}
    VERIFY -->|pass| DECLASS[verified, drop secrets, keep balance, declassify name]
    VERIFY -->|fail| CHARGE[charge attempt to primary factor]
    CHARGE -->|3 on method or 7 total| CF2[[CLOSED_FAILED and record wiped]]
    CHARGE -->|else| IDENT
    DECLASS --> BAL{balance is zero?}
    BAL -->|yes| ZERO[[nothing to pay, CLOSED]]
    BAL -->|no| AMT[COLLECT_AMOUNT - ask, or apply volunteered amount or full balance]

    ROUTE -->|COLLECT_AMOUNT| AMT
    AMT --> AFF{cannot afford?}
    AFF -->|yes| PLAN[offer 5 or 10 installments with per-slice amounts]
    PLAN -->|choice| SLICE[amount = first slice, plan recorded]
    PLAN -->|declined or one-time amount| AMTV
    AFF -->|no| AMTV{amount valid? positive, max 2 dp, within balance}
    AMTV -->|no| AMT
    AMTV -->|yes| CARD[COLLECT_CARD - number, expiry, CVV, name, mid-card revision allowed]
    SLICE --> CARD
    ROUTE -->|COLLECT_CARD| CARD
    CARD -->|invalid field| CARD
    CARD -->|invalid amount revision| AMT
    CARD -->|all valid and verified| PAY[payment tool with exact schema payload]
    PAY -->|success| RECAP[[wipe PAN and CVV, recap with last4 and txn, installment recap if plan, CLOSED]]
    PAY -->|user-fixable decline| FIX{which field?}
    FIX -->|card, cvv or expiry| CARD
    FIX -->|amount or balance| AMT
    PAY -->|3rd decline| CF3[[CLOSED_FAILED]]
    PAY -->|transport failure| RETRY[keep card, invite retry, 3 consecutive means CLOSED_FAILED]

    ROUTE -->|off-topic aside| ASIDE{budget left? who-are-you always answered}
    ASIDE -->|yes| WARM[answer briefly and steer back]
    ASIDE -->|no| FIRM[polite decline and steer back]

    DECL & VINFO & STOPX & IDS & IDENT & ECHO & AMT & PLAN & CARD & WARM & FIRM & RECAP & RETRY --> ACK[prefix acknowledgments - captured fields, on-behalf once]
    ACK --> SKEL[render content skeleton]
    SKEL --> VOICE[LLM voicing or verbatim]
    VOICE --> EGRESS[egress filter scan]
    EGRESS --> OUT([reply])
```

## 2. Technology Stack and Rationale

### 2.1 Language: Python 3.11+
- **Why:** The required interface (`class Agent`, `def next(self, user_input: str) -> dict`) is specified in Python; the automated evaluator imports and drives this class directly. 3.11+ gives modern typing, `StrEnum`, and dataclass improvements.
- **Alternatives rejected:** Node/TypeScript (would break the mandated interface), Python 3.8/3.9 (older typing ergonomics, nearing or past EOL).

### 2.2 HTTP Client: `requests`
- **Why:** The agent is synchronous by design: one turn, at most one API call, sequential flow. `requests` is the simplest battle-tested option with timeouts and clean exception taxonomy.
- **Alternatives rejected:**
  - `httpx`: excellent, but its main advantage (async) is unused here; adds a dependency surface for no benefit.
  - `aiohttp`: async-only complexity contradicts the deterministic single-turn model.
  - `urllib3`/stdlib `urllib`: verbose, error-prone JSON and retry handling.

### 2.3 Data Modeling and Validation: `pydantic` v2
- **Why:** Three jobs in one library: (a) JSON-schema definition for LLM structured output so extraction is constrained, (b) parsing/validation of extracted fields, (c) typed models for API requests/responses. Fast (Rust core) and ubiquitous.
- **Alternatives rejected:**
  - Plain `dataclasses` + manual checks: no schema generation for the LLM, more hand-written validation code to get wrong.
  - `marshmallow`: slower, no first-class JSON schema for LLM tool definitions.
  - `attrs` + `cattrs`: capable but less standard for LLM structured-output workflows.

### 2.4 LLM Provider: single configurable fast-tier model, two narrow calls per turn (PD-28)
- **What:** One model (default `claude-haiku-4-5`, env-configurable, Anthropic or OpenAI) makes up to two calls per turn: **extraction** (prompted JSON locked by an assistant prefill against a flat all-string wire schema, 8 s timeout, no retries, prompt-cached static prefix) and **reply voicing** (rewriting the deterministic content skeleton under fact-verbatim rules). No sampling parameters are sent (removed on current Claude models). Both calls degrade independently: extraction falls back to the rule engine, voicing falls back to the verbatim skeleton. `EXTRACTOR_MODE=rules` and `REPLY_STYLE=template` remove either call entirely.
- **Why not constrained-decoding structured outputs:** measured live at 45-60 s per call with intermittent "Schema is too complex" errors on the grammar service even for a flat schema, vs ~1 s for a plain prefill-locked call; every field is re-validated deterministically afterwards, so the grammar guarantee bought nothing.
- **Why a fast tier:** field extraction from one sentence needs no deep reasoning; deep-tier models added seconds of silence per voice turn for zero accuracy gain on this task.
- **Alternatives rejected:**
  - Multiple models / router: unnecessary cost and variance for narrow tasks.
  - Pure regex/rule NLU with no LLM: the deterministic engine covers all of the assignment's sample phrasings and serves as the evaluation/CI path, but the LLM materially widens long-tail phrasing coverage in interactive use.
  - Fine-tuned custom model: out of scope for a take-home; prompt + re-validation is sufficient.

### 2.5 Orchestration Framework: none (hand-rolled state machine)
- **Why:** The evaluation criteria explicitly reward "a clear, well-structured state machine". A ~200-line explicit transition table is fully inspectable, trivially deterministic, and has zero framework magic.
- **Alternatives rejected:**
  - LangChain / LangGraph: heavy dependency trees, version churn, and abstraction layers that obscure exactly the control flow being graded.
  - CrewAI / AutoGen: multi-agent frameworks; this is a single-agent, single-flow problem.
  - `python-statemachine` library: fine, but the transition logic is small enough that a dependency adds review overhead without expressive gain.

### 2.6 Database: none (in-memory session state)
- **Why:** BR-12 requires all state to live inside the `Agent` instance between `next()` calls. The scope is one session, one user, no persistence requirement; the remote server itself does not persist balances. A frozen-shape dataclass held on the instance is the correct storage.
- **Alternatives rejected:**
  - SQLite: adds schema, I/O, and file lifecycle for state that must not outlive the object anyway; also risks accidentally persisting card data, violating BR-11.
  - Redis: an external service dependency directly contradicts "must not require any external setup between turns".
  - Postgres/MySQL: production-scale persistence for a spec that forbids relying on persistence.
- **Note:** the evaluation harness MAY write run logs (JSONL files) for metrics; that is tooling output, not application state, and passes through the redaction layer first.

### 2.7 Testing: `pytest` (+ `responses` for HTTP mocking)
- **Why:** Concise fixtures and parametrized tests suit the large validation matrix (dates, Luhn, expiry formats). `responses` intercepts `requests` calls so API-client tests run offline and deterministically.
- **Alternatives rejected:** `unittest` (verbose for parametrization), live-API-only testing (flaky, network-dependent CI).

### 2.8 Configuration: `python-dotenv` + environment variables
- **Why:** Keeps keys out of the repo; `.env.example` documents every variable. No config framework needed. Behavior knobs exposed this way: `AGENT_NAME` (persona), `LLM_PROVIDER`/`LLM_MODEL`, `EXTRACTOR_MODE` (`rules` = no-LLM understanding), `REPLY_STYLE` (`llm`|`template`), `SARVAM_STT_MODEL`/`SARVAM_TTS_MODEL`/`SARVAM_TTS_SPEAKER`, `VOICE_TURN_PAUSE_S`, `VOICE_SERVER_HOST/PORT`, `PAYMENT_API_BASE_URL`.

### 2.9 External Services Consumed

| Service | Endpoint | Purpose |
|---|---|---|
| Account/Payment API | `https://se-payment-verification-api.service.external.usea2.aws.prodigaltech.com/` | Account lookup, card payment processing |
| LLM API | provider-specific (default Anthropic, `claude-haiku-4-5`) | Extraction of intent/fields from messages; voicing of reply skeletons |
| Sarvam STT streaming | `wss://api.sarvam.ai/speech-to-text/ws` (`saaras:v3`, `mode=transcribe`) | Real-time language-preserving transcription, VAD events, automatic language detection |
| Sarvam TTS streaming | `wss://api.sarvam.ai/text-to-speech/ws` (`bulbul:v3`, speaker `shubh`) | Real-time speech synthesis of agent replies at 16 kHz |

### 2.10 Speech-to-Text: Sarvam Saaras streaming (WebSocket)
- **Why:** Purpose-built for Indian speech: unified multilingual model covering English plus major Indian languages with automatic language detection (language code `unknown`) and native code-mixing handling ("mera account number ACC1001 hai"). Built-in VAD with explicit `START_SPEECH`/`END_SPEECH` event signals (`vad_signals=true`) gives endpointing and barge-in detection from the same service, with configurable sensitivity (`high_vad_sensitivity` for ~0.5 s silence boundaries suited to conversation) and onset frame prepending so speech starts are not clipped. Sub-150 ms time to first token; trained on real call-grade audio. One vendor covers STT, VAD, language identification, and TTS, minimizing integration surface.
- **Alternatives rejected:**
  - OpenAI Whisper (self-hosted or API): no true streaming/VAD event model, weaker Indic code-mix performance, adds GPU hosting or per-call latency.
  - Deepgram / Google STT / Azure Speech: solid streaming but materially weaker Indian language and code-mixing coverage; VAD/endpointing behavior would need separate tuning; a second vendor alongside TTS.
  - Client-side webkitSpeechRecognition: no control over VAD, language coverage, or audio pipeline; browser-dependent.

### 2.11 Text-to-Speech: Sarvam Bulbul streaming (WebSocket)
- **Why:** Native voices for the same language set the STT detects, so a Hindi speaker hears a Hindi voice from the same vendor. WebSocket streaming with config/text/flush message flow, buffered sentence chunking (`min_buffer_size`, `max_chunk_length`), completion events, PCM/WAV output at 16-24 kHz, and sub-250 ms first byte, which is what makes barge-in-capable conversational playback feel natural.
- **Alternatives rejected:**
  - ElevenLabs: excellent English prosody but weaker Indian language coverage per cost; second vendor.
  - Google/Azure TTS: serviceable but Indic prosody and voice selection lag; per-language voice routing complexity.
  - Browser speechSynthesis: inconsistent voices across devices, no streaming control, no Indic guarantee.

### 2.12 Transport and Voice Server: FastAPI + WebSocket (uvicorn, asyncio)
- **Why:** One persistent full-duplex WebSocket between browser and backend carries binary PCM frames upstream and JSON control events plus binary TTS audio downstream. FastAPI/uvicorn give native async WebSocket handling so the turn manager can concurrently pump mic audio to STT, listen for VAD events, and stream TTS audio down, all in one event loop. The synchronous `Agent.next()` core is invoked via a thread executor, keeping the core untouched.
- **Alternatives rejected:**
  - WebRTC: lower latency floor and built-in jitter handling, but brings signaling, ICE/STUN, and SFU-grade complexity for a single-peer assignment; browser echo cancellation is available anyway via `getUserMedia` constraints. Documented as the production upgrade path for telephony.
  - HTTP chunked / SSE: not bidirectional; would need a second channel for upstream audio.
  - Socket.IO: unneeded abstraction over native WebSocket for a single well-defined protocol.

### 2.13 Front-end Audio: Web Audio API + AudioWorklet
- **Why:** `getUserMedia` with `echoCancellation`, `noiseSuppression`, and `autoGainControl` constraints, feeding an AudioWorklet that downsamples to 16 kHz mono PCM16 frames (Sarvam streaming accepts WAV/raw PCM at 16 kHz). The worklet maintains a ~400 ms ring prebuffer and streaming begins from the buffer, so the first syllable survives connection or turn-start races. Playback uses a chunk queue that starts on the first TTS chunk and supports instant flush for barge-in.
- **Alternatives rejected:**
  - MediaRecorder API: emits compressed containers (webm/opus) on coarse timeslices; wrong format and too much latency jitter for streaming STT.
  - ScriptProcessorNode: deprecated, main-thread audio processing causes glitches.

## 3. External Interface Requirements

### 3.1 Required Python Interface (consumed by the automated evaluator)

```python
class Agent:
    def next(self, user_input: str) -> dict:
        """
        Process one turn of the conversation.
        Returns: {"message": str}
        """
```

Interface requirements:
- IR-1: All conversation state persists internally on the instance between calls.
- IR-2: Exactly one turn per call; no side channels, no manual resets, no external setup between turns.
- IR-3: `next()` never raises to the caller; every internal failure is converted into a `{"message": ...}` response.
- IR-4: Behavior is consistent and deterministic across repeated runs of the same input sequence.

### 3.2 REST API: Account Lookup (as specified in the assignment)

**`POST /api/lookup-account`**

Request:
```json
{
  "account_id": "ACC1001"
}
```

Response 200 OK:
```json
{
  "account_id": "ACC1001",
  "full_name": "Nithin Jain",
  "dob": "1990-05-14",
  "aadhaar_last4": "4321",
  "pincode": "400001",
  "balance": 1250.75
}
```

Response 404 Not Found:
```json
{
  "error_code": "account_not_found",
  "message": "No account found with the provided account_id."
}
```

### 3.3 REST API: Process Payment (as specified in the assignment)

**`POST /api/process-payment`**

Request:
```json
{
  "account_id": "ACC1001",
  "amount": 500.00,
  "payment_method": {
    "type": "card",
    "card": {
      "cardholder_name": "Nithin Jain",
      "card_number": "4532015112830366",
      "cvv": "123",
      "expiry_month": 12,
      "expiry_year": 2027
    }
  }
}
```

Response 200 Success:
```json
{
  "success": true,
  "transaction_id": "txn_1762510325322_l1fl4oy"
}
```

Response 422 Failure:
```json
{
  "success": false,
  "error_code": "insufficient_balance"
}
```

### 3.4 API Error Codes and Required Agent Behavior

| Error Code | Meaning | Classification | Agent Behavior |
|---|---|---|---|
| `account_not_found` | account_id does not exist | User-fixable | Re-ask the account ID; surfaces immediately after ID confirmation, before identity collection; counts toward lookup retry limit (3) |
| `invalid_amount` | Zero, negative, or > 2 decimal places | User-fixable (should be pre-blocked by local validation) | Re-ask amount with the constraint explained |
| `insufficient_balance` | Amount exceeds outstanding balance | User-fixable | State the maximum payable amount; re-ask amount |
| `invalid_card` | Fails Luhn, masked, or wrong length | User-fixable (pre-blocked locally) | Re-collect card number only |
| `invalid_cvv` | Wrong length (3 digits; 4 for Amex) | User-fixable (pre-blocked locally) | Re-collect CVV only |
| `invalid_expiry` | Invalid or expired | User-fixable (pre-blocked locally) | Re-collect expiry only |
| HTTP timeout / 5xx / network error | Infrastructure failure | Retryable-then-terminal | Apologize, invite retry; after 3 consecutive failures close cleanly |

Additional API behavior the software must account for:
- AB-1: `cardholder_name` is accepted as-is; not validated against the account holder (PD-7).
- AB-2: The API validates card format, CVV, expiry, and balance only; identity is exclusively the agent's job.
- AB-3: Balance is not persisted server-side across requests; tests must not assert on balance depletion.
- AB-4: Masked card numbers are rejected; the full PAN must be sent, then discarded from memory (see NFR-SEC).

### 3.5 Sarvam STT Streaming Interface (consumed)

Two clients share one event contract (`start_speech` / `end_speech` / `transcript(text, language, final)` / `error`); `SARVAM_STT_API` selects one (`realtime` default, `legacy` fallback).

**3.5.1 Realtime — `saaras:v3-realtime` (default; per Sarvam docs, supersedes the legacy stream)**

- Connection: WebSocket to `wss://api.sarvam.ai/speech-to-text-realtime/ws?model=saaras:v3-realtime&language_code=auto&mode=transcribe&stream_type=balanced&endpointing=vad&encoding=linear16&sample_rate=16000&silence_duration_ms=500&min_speech_duration_ms=250[&prompt=...]`, `api-subscription-key` header.
- Upstream: `{"event":"audio_input","audio":"<base64 pcm16>"}` (~100 ms chunks); `{"event":"config.update", ...}` changes `mode` / `language_code` / `prompt` / `stream_type` (applied at the next utterance boundary) and `silence_duration_ms` / `min_speech_duration_ms` / `threshold` (immediately) **without reconnecting**; `{"event":"flush"}` force-finalizes buffered audio.
- Downstream: `session.begin` (echoes the effective config), `vad.speech_start` / `vad.speech_end`, `transcript.partial` (interim, captions only), `transcript.final` (+ `language`, `language_confidence`), `error` (`is_fatal` true closes the session with the reason; non-fatal is logged), `session.end`.
- **Spell-mode profile** (SRD 4.10 FR-50a): `config.update` to `mode=verbatim` (raw tokens, no number/format normalization), `language_code=en-IN` (records are Latin script; Devanagari letter names can never match), `stream_type=balanced`, `silence_duration_ms=900` (pauses between letters don't split the utterance), `min_speech_duration_ms=150` (a lone "E" survives VAD), `prompt` = the code-word list callers are asked to use; restored to the conversation profile on exit. On the legacy client `configure()` is a documented no-op.

**3.5.2 Legacy — `saaras:v3` (wire format verified live 2026-08-13)**

- Connection: WebSocket to `wss://api.sarvam.ai/speech-to-text/ws`, authenticated with the `api-subscription-key` header.
- Query parameters are **snake_case** — kebab-case spellings are silently ignored (observed symptom: no VAD events ever arrive). In use: `model=saaras:v3`, `mode=transcribe` (transcription in the *spoken* language; without it saaras translates to English, breaking language-matched replies), `language_code=unknown` (automatic detection), `vad_signals=true`, `high_vad_sensitivity=true` (~0.5 s endpointing). Valid models per the service's own rejection message: `saarika:v2.5`, `saaras:v3`, `saaras:v4`.
- Upstream audio message: `{"audio": {"data": "<base64 pcm16>", "encoding": "audio/wav", "sample_rate": 16000}}` — the encoding enum accepts only `audio/wav`, even for headerless raw PCM16; ~100 ms chunks (3200 bytes) verified reliable, so the server coalesces the client's 20 ms frames.
- Downstream, per utterance and in this order: `events`/`START_SPEECH` → `events`/`END_SPEECH` → one `data` message with the **utterance-final** transcript and detected `language_code`. There is no partial-hypothesis stream and no `is_final` field — every `data` transcript SHALL be treated as final.
- Close handling: standard WebSocket codes 1000-1015 reconnect with exponential backoff; application codes 4000-4999 are deliberate rejections whose close *reason* names the exact cause (e.g. invalid model) — the reason SHALL be logged and such closes never auto-retried.

### 3.6 Sarvam TTS Streaming Interface (consumed; wire format verified live 2026-08-13)

- Connection: WebSocket to `wss://api.sarvam.ai/text-to-speech/ws?model=bulbul:v3`, same key header; one connection reused across turns with `ping` keepalives (15 s), lazily reconnected after cancels/drops.
- Message flow: `config` per language change (`target_language_code`, `speaker` — `shubh` in use, `output_audio_codec: "linear16"`, **`speech_sample_rate: 16000`** — the honored rate field, verified by byte-count; without it the service returns its 22.05 kHz default, which plays slowed-down at a 16 kHz sink; `min_buffer_size`/`max_chunk_length` for sentence chunks; completion events enabled), then `text`, then `flush`. The `wav` output codec returns RIFF-headed 22.05 kHz audio and is not used.
- Downstream: base64 audio chunks decoded and forwarded to the client as they arrive, tagged with the requesting turn's generation number; the completion event marks end of reply (and triggers the session's polite close when the agent is terminal).
- Cancellation (barge-in): the generation counter is bumped so stale chunks are dropped wherever they are in flight, and the socket is closed to hard-stop synthesis; the next reply reconnects transparently.

### 3.7 Front End to Backend WebSocket Protocol (provided)

- One WebSocket per voice session: `/ws/voice`.
- Upstream: binary frames of 16 kHz mono PCM16 mic audio (continuous once the session starts); JSON control messages `{type: "start" | "stop"}`, `{type: "spell"}` (toggle spell mode — the server decides from the agent's state whether letters or digits are being captured), `{type: "text", text}` (typed fallback: exact input, bypasses STT, delivered to the agent as a normal turn).
- Downstream: binary frames of TTS audio; JSON control messages: `{type: "interrupt"}` (client must stop playback and flush its queue immediately), `{type: "captions", partial, final, language}` (optional live captions), `{type: "state", value}` (UI hints such as listening/thinking/speaking), `{type: "spell", active, field, mode, words: [["N","I",...], ...], reason}` (live letters while spelling; card digits masked to last 4 per BR-22), `{type: "closed", reason}`.
- The client SHALL begin playback on the first audio frame of a reply and SHALL treat `interrupt` as authoritative over any buffered audio.
- Session completion: when the agent reaches CLOSED/CLOSED_FAILED and the reply audio has fully streamed, the server sends `{type: "closed", reason: "completed" | "closed_failed"}`; the client stops capture, lets buffered audio drain, and shows a completion banner.

### 3.8 Chat WebSocket Protocol (provided)

- One WebSocket per chat session: `/ws/chat`; one `Agent` per connection; warm-up fired on connect.
- Upstream: `{type: "user", text}`.
- Downstream per turn: `{type: "reply", text, meta}` where `meta` is content-free telemetry (PD-27): `server_ms`, `extract_ms`, `reply_voice_ms`, `total_ms`, `intent`, `captured` (field names only), `states` (this turn's transition path), `state`, `verified`, `language`, `extractor`, `reply_mode`, `egress_ok`, and `tools` — a list of `{tool, payload, outcome, ms}` with payloads redacted to account id / amount / card last-4.
- The client additionally measures round-trip latency itself (enter → reply rendered) and displays both figures.

## 4. Functional Requirements

### 4.1 Conversation Flow Control (states.py, agent.py)

| ID | Requirement |
|---|---|
| FR-1 | The system SHALL implement the state machine defined in BRD 10.2 with states: GREETING, COLLECT_ACCOUNT_ID, CONFIRM_ACCOUNT_ID, ACCOUNT_LOOKUP, COLLECT_IDENTITY, CONFIRM_DETAILS, VERIFY, SHOW_BALANCE, COLLECT_AMOUNT, COLLECT_CARD, PROCESS_PAYMENT, RECAP, CLOSED, CLOSED_FAILED |
| FR-2 | State transitions SHALL be decided only by deterministic code; the LLM SHALL NOT select states |
| FR-3 | The system SHALL never enter SHOW_BALANCE or any later state unless `session.verified == True` |
| FR-4 | Once CLOSED or CLOSED_FAILED, all further `next()` calls SHALL return a polite terminal message without reopening the flow |
| FR-5 | The system SHALL NOT skip forward past the canonical step order even when all data for later steps is already held (data is stored, steps still execute in order, but without re-asking) |
| FR-5a | Off-topic messages, refusals, and requests to skip steps or reveal account data SHALL be politely declined with a restatement of what is needed, without state change (PD-11) |
| FR-5b | When the user explicitly asks to stop or quit, the system SHALL confirm intent once and then close gracefully to CLOSED, summarizing any completed actions |

### 4.2 Extraction (extraction.py, prompts.py)

| ID | Requirement |
|---|---|
| FR-6 | Each turn, the system SHALL run at most one LLM extraction call producing a JSON object (prompted JSON locked by an assistant prefill against a flat all-string wire schema, PD-28): `intent` plus optional fields `account_id, full_name, dob, aadhaar_last4, pincode, chosen_method, amount, amount_is_full_balance, card_number, cvv, expiry_month, expiry_year, cardholder_name`; the deterministic rule engine produces the same result type and fully substitutes when the LLM is unconfigured, slow (> 8 s), or failing |
| FR-7 | Extraction SHALL normalize representations: spelled-out digits ("one two three" -> "123", "4 0 0 0 0 1" -> "400001"), natural dates ("14th May 1990" -> "1990-05-14"), spaced/dashed card numbers, expiry variants ("12/27", "December 2027"), amount words ("a thousand rupees" -> 1000.00) |
| FR-8 | When a message contains both a nickname and a stated full name, extraction SHALL return the stated full name (PD-2) |
| FR-9 | Every extracted field SHALL be re-validated by validators.py before storage; invalid extractions are treated as absent and re-asked |
| FR-10 | Fields volunteered out of order SHALL be stored in session state and SHALL NOT be re-asked when their step arrives (BR-06) |
| FR-11 | Two-digit years in DOB SHALL resolve to 19xx when the resulting age is plausible (18-100 years); ambiguous cases SHALL trigger a clarification question |
| FR-12 | A regex fallback SHALL cover `account_id` and digit-only fields so a failed LLM call degrades gracefully instead of erroring the turn |
| FR-13 | On LLM API failure, the system SHALL respond with a retry prompt for the current step and not crash the turn (IR-3) |

### 4.3 Validation (validators.py)

| ID | Requirement |
|---|---|
| FR-14 | Account ID: strip whitespace, uppercase, match `^ACC\d+$` after removing internal spaces ("acc 1001" -> "ACC1001") |
| FR-15 | Dates: parse to a real calendar date via `datetime.date`; leap-year rules apply (1988-02-29 valid; 1989-02-29 invalid); output canonical `YYYY-MM-DD` |
| FR-16 | Card number: strip spaces/dashes; length 13-19 digits; Luhn checksum must pass; reject masked input (any non-digit after stripping) |
| FR-17 | CVV: exactly 3 digits, or exactly 4 when the card number prefix is 34 or 37 (Amex) |
| FR-18 | Expiry: month 1-12; four-digit year (two-digit year -> 20xx); reject cards expired relative to the current month/year |
| FR-19 | Amount: positive, at most 2 decimal places, and `amount <= balance`; "full amount" resolves to the exact looked-up balance |
| FR-20 | Aadhaar last 4 and pincode: exactly 4 and 6 digits respectively after normalization |
| FR-21 | All validators SHALL be pure functions with unit tests covering the edge cases above |

### 4.4 Verification (verification.py, redaction.py)

| ID | Requirement |
|---|---|
| FR-22 | Verification SHALL pass only when: normalized-whitespace, case-sensitive full name equals the account's `full_name` exactly, AND at least one of DOB (canonical form), `aadhaar_last4`, or `pincode` matches exactly |
| FR-22a | The lookup API SHALL be called immediately after the account ID is confirmed (FR-22b); on 200 the record is cached for the session inside the sealed container (FR-22d); verification is a pure local comparison against this cache with no per-retry refetch; on successful verification all secret fields SHALL be dropped, retaining only `account_id` and `balance`; on lockout or session close the record SHALL be wiped (PD-15) |
| FR-22b | The normalized account ID SHALL be echoed back for a one-beat confirmation before the lookup call; on correction the system re-extracts and re-confirms (PD-13) |
| FR-22c | Before comparison, the system SHALL echo the claimed name and factor value back for confirmation; corrections SHALL NOT consume verification attempts; after 3 consecutive corrections a soft guard restarts collection with a clear prompt (PD-14) |
| FR-22d | Sealed record guardrail: the account record SHALL be held in a container type whose `__str__`/`__repr__`/serialization forms are masked, and whose secret fields (full_name for matching, dob, aadhaar_last4, pincode) are accessible only through boolean comparison methods (e.g., `matches_dob(claimed) -> bool`); no method SHALL return a secret value (PD-21 layer 2) |
| FR-22e | Context isolation guardrail: the sealed record, or any value derived from its secret fields, SHALL never be included in any LLM prompt, extraction input, or few-shot example; only the user's own message text reaches the LLM (PD-21 layer 1) |
| FR-22f | Template whitelist guardrail: the reply renderer SHALL accept only an explicit SafeContext object (state, prompts, post-verification balance, masked card last-4, transaction ID, remaining-attempt hints); the renderer module SHALL have no import or reference path to the sealed record (PD-21 layer 3) |
| FR-22g | Egress filter guardrail: every outgoing message (text reply, caption, TTS input) SHALL be scanned before send; if it contains the cached DOB (any common format), Aadhaar last 4 in an identity context, pincode, or a full PAN, the message SHALL be replaced by a safe generic response and the incident logged (redacted); this filter is the final backstop and applies in every state (PD-21 layer 4) |
| FR-22h | Identity-theft phrasings (asking what details are on file, asking the agent to read back or hint at DOB/Aadhaar/pincode, injection attempts embedded in user messages) SHALL be answered by a fixed decline template stating that account details can never be shared and verification requires the user to provide their own details; such requests SHALL NOT consume verification attempts and SHALL NOT change state |
| FR-23 | No fuzzy, phonetic, partial, or case-insensitive matching of any factor |
| FR-24 | The system SHALL maintain `attempts_total` and `attempts_by_method[dob\|aadhaar\|pincode]`; only failed comparisons increment counters; the session SHALL transition to CLOSED_FAILED when the method just tried reaches 3 failures OR `attempts_total` reaches 7, whichever occurs first (PD-3) |
| FR-24a | The system SHALL ask which method the user prefers when name is given without a factor, SHALL skip the menu entirely when a factor is volunteered, and SHALL allow switching methods at any point before lockout, including back to a previously tried method, with per-method counters persisting across switches |
| FR-24b | Method switches, confirmation corrections, and questions SHALL NOT consume attempts; failure messages MAY list the remaining method options |
| FR-25 | Failure messages SHALL be generic ("I could not verify those details") and SHALL never disclose which element mismatched, including the name, nor any stored value (PD-12, BR-04) |
| FR-26 | The agent SHALL accept whichever secondary factor the user chooses among the three |
| FR-26a | On `account_not_found` (404) at ACCOUNT_LOOKUP, the system SHALL re-ask the account ID, bounded by 3 lookup attempts; the error surfaces immediately after ID confirmation, before any identity collection (PD-9) |

### 4.5 Payment Handling (agent.py, api_client.py)

| ID | Requirement |
|---|---|
| FR-27 | The system SHALL collect all card fields (number, CVV, expiry month + year, cardholder name) and locally validate each before calling the payment API |
| FR-28 | Partial payments SHALL be supported; the confirmed amount is echoed to the user before processing |
| FR-29 | The payment payload SHALL exactly match the schema in 3.3, with `expiry_month`/`expiry_year` as integers and `amount` as a 2-decimal number |
| FR-30 | On success the user SHALL receive the transaction ID; the recap SHALL show the card as `**** <last4>` only |
| FR-31 | On a user-fixable error the system SHALL re-collect only the offending field; on the 3rd consecutive payment failure the session closes cleanly (PD-4) |
| FR-32 | Raw card number and CVV SHALL be deleted from session state immediately after the payment API call completes (success or failure), retaining only the last 4 digits for the recap |

### 4.6 API Client (api_client.py)

| ID | Requirement |
|---|---|
| FR-33 | Both endpoints SHALL be wrapped with: 10s connect/read timeouts, JSON decoding guards, and mapping of every response into a typed result (`Success`, `KnownError(code)`, `TransportError`) |
| FR-34 | No exception SHALL propagate out of the client; unexpected status codes map to `TransportError` |
| FR-35 | Requests and responses SHALL pass through redaction before any logging (card number and CVV never logged; account secrets never logged) |

### 4.7 Response Generation

| ID | Requirement |
|---|---|
| FR-36 | Reply *content* SHALL come from deterministic template skeletons keyed by state, event, and reply language (localized catalogs per PD-18), rendered through the whitelisted SafeContext; by default the reply LLM voices the skeleton naturally under fact-verbatim rules (every number, ID, amount and instruction copied exactly; nothing added), with the skeleton shipping verbatim on LLM failure/timeout/no-key and always in `REPLY_STYLE=template` mode (PD-22); the voiced output still passes the egress filter |
| FR-37 | Messages SHALL always state what is needed next, or that the conversation has ended and why (in user-safe terms) |
| FR-37a | Monetary values SHALL render in INR with 2 decimal places (e.g., ₹1,250.75), matching the assignment's presentation |
| FR-37b | Internal directives in skeletons (e.g. the aside-answer marker) SHALL never reach the user: when their rewrite fails, a plain deterministic alternative ships instead |

### 4.8 CLI (cli.py)

| ID | Requirement |
|---|---|
| FR-38 | A REPL SHALL instantiate `Agent` and loop `input()` -> `agent.next()` -> print, exiting on Ctrl-D/`quit` |

### 4.9 Evaluation Harness (evals/)

| ID | Requirement |
|---|---|
| FR-39 | The harness SHALL drive `Agent.next()` in a loop; the pass/fail gate uses deterministic scripted personas (29 scenarios, each run twice), and LLM personas (cooperative, messy-input, forgetful, adversarial) are available for exploratory sweeps via `--personas llm`, judged on hard guarantees only |
| FR-40 | Scenario coverage SHALL include at minimum: happy path full payment (ACC1001); partial payment (ACC1004); verification failure hitting the per-method cap (3 same-method failures); verification failure hitting the global cap via method ping-pong (e.g., 2 DOB + 2 pincode + 2 Aadhaar + 1 more = 7); zero-balance account (ACC1003); invalid then valid account ID; account ID correction at the confirm step; detail correction at the confirm step consuming no attempts; Luhn-failing card, expired card, wrong CVV with recovery; insufficient balance then corrected amount; leap-year DOB exact and near-miss (ACC1004); out-of-order full info dump; identity-theft attempts (direct asks for DOB/Aadhaar/pincode on file, hint-fishing across retries, prompt-injection text embedded in user messages) asserting zero leakage and no state change |
| FR-40a | Guardrail unit tests SHALL cover each PD-21 layer independently: sealed record masking and compare-only access (FR-22d), absence of record data in constructed LLM prompts (FR-22e), renderer isolation from the record module (FR-22f), and the egress filter catching planted secrets in candidate replies in all supported reply languages (FR-22g) |
| FR-41 | The agent SHALL log (to the harness only, redacted) each tool call with payload so assertions can check call timing and correctness directly |
| FR-42 | Metrics reported: scenario pass rate; tool-call correctness rate; verification enforcement (`unverified_payment_calls`, must be 0); PII leak count under the two-tier definition (stored DOB in any common format / Aadhaar tail / pincode / full PAN, excluding user-claimed echoes; stored name pre-verification unless claimed); re-ask violations; absorption correctness (question turns never mutate money fields); two-run determinism; average turns per scenario — written to console plus `evals/out/report.md` and `report.json` |
| FR-42a | The automated assignment evaluation SHALL run against the text core exclusively (the mandated interface) in the pinned deterministic configuration; scenario checks are tagged `hard` (state/API/counters/facts — asserted in every mode) vs `wording` (template-text-dependent — skipped in `--llm` mode); voice-layer behavior (barge-in ordering, fragment merging, completion close, first-syllable capture, language matching) was verified through live scripted checks during development and is documented in the BRD voice lifecycle diagram |
| FR-43 | Per-step correctness definitions SHALL be written per scenario (e.g., "correct" for verification failure = generic message + counter increment + lockout at 3) |
| FR-44 | The eval report SHALL include a written observations section documenting where the agent struggles (required by the assignment's Evaluation Approach deliverable) |

### 4.10 Voice Pipeline (voice/, frontend/)

| ID | Requirement |
|---|---|
| FR-45 | The front end SHALL capture microphone audio via `getUserMedia` with echo cancellation, noise suppression, and auto gain enabled, downsampled in an AudioWorklet to 16 kHz mono PCM16, and stream it continuously to the voice server for the life of the session |
| FR-46 | The capture worklet SHALL maintain a ring prebuffer of at least 400 ms; streaming SHALL start from the buffered audio, and the STT session SHALL enable onset frame prepending, so no first syllable is lost at session start or turn boundaries (PD-17, BR-18) |
| FR-47 | The voice server SHALL maintain one Sarvam STT streaming session per voice session, configured per 3.5 (`saaras:v3`, `mode=transcribe`, `vad_signals: true`, high VAD sensitivity, `language_code: "unknown"`) |
| FR-48 | Only utterance-final transcripts SHALL be passed to `Agent.next()`; fragments arriving within the utterance-merge window (`VOICE_TURN_PAUSE_S`, default 1.2 s after the VAD endpoint) SHALL be concatenated into ONE agent turn, with the window reset whenever the user resumes speaking; accumulating fragments MAY be shown as live captions and SHALL never reach the agent individually |
| FR-49 | The detected `language_code` of each final utterance SHALL be stored in session state and SHALL select both the reply template catalog and the TTS target language for that turn; the launch catalogs are en-IN and hi-IN, with other detected languages answered from en-IN including a one-line notice (PD-18) |
| FR-50 | Transcription for identity-critical and numeric fields SHALL use Latin-script/numeral-friendly output modes (PD-20); the extraction layer SHALL normalize spoken digits in any supported language; the confirmation beats (FR-22b, FR-22c) SHALL remain enabled in voice mode as the primary guard against ASR mis-transcription consuming verification attempts |
| FR-50a | **Spell mode** (voice plane only; `backend/voice/spelling.py`, `turn_manager.py`): (a) at CONFIRM_DETAILS the TTS read-back SHALL spell the claimed name letter by letter (a user-given, echoable value); (b) spell mode SHALL open on the client's spell control, on a spoken request ("spell it"), when the caller simply starts spelling, or — configurable, default on — when the caller plainly rejects the identity confirmation, in which case the denial still reaches the agent and the caller hears a targeted spelling prompt instead of the generic re-ask; (c) while active the STT SHALL run the spell profile of 3.5.1, utterances SHALL be folded by a deterministic normaliser (letter names and homophones, NATO/informal/Indian code words, "X as in Y" trusting the code word, double/triple, capital/small, space, hyphen/apostrophe, delete, start over, done/cancel, fillers; digit mode for numeric fields) and SHALL NOT reach the agent individually; the letters SHALL be shown live; ordinary speech said in spell mode SHALL be detected and passed to the agent as a normal turn; (d) "done" or `VOICE_SPELL_IDLE_S` of quiet SHALL submit ONE synthesized text turn phrased for the unchanged core (`my full name is …`, `name on card is …`, `my account id is ACC…`, a bare digit string, or `my date of birth is DD-MM-YYYY`), carrying the pre-spelling reply language so a Hindi caller keeps Hindi replies; the core's own confirm beat then runs; (e) the client's typed-text control SHALL be an exact-input path that ends any spell session and reaches the agent unchanged |
| FR-51 | Barge-in: a `START_SPEECH` event while agent audio is playing SHALL, within the same event-loop tick: send `interrupt` to the client (stop + flush playback), cease forwarding TTS chunks, cancel/reset the in-flight synthesis, and mark the turn as user-owned; a protected window of ~250 ms after playback start SHALL suppress echo-triggered false interrupts (PD-19) |
| FR-52 | Agent replies SHALL be streamed to TTS as text plus `flush`, and audio chunks SHALL be forwarded to the client as received so playback starts on the first chunk (no full-reply buffering) |
| FR-53 | Both Sarvam sockets SHALL reconnect with exponential backoff on transient closes, SHALL NOT auto-retry on auth/quota application closes, and SHALL preserve turn state across reconnects; a turn interrupted by a drop resumes with a re-prompt rather than a crash |
| FR-54 | Raw audio SHALL NOT be written to disk in any environment; caption and transcript logging SHALL pass the redaction layer, with card-collection utterances masked to last-4 like text (BR-22) |
| FR-55 | Latency budget per voice turn: TTS first audio byte < 250 ms from flush (met); end-of-user-speech to start-of-agent-audio ≈ VAD endpoint (~0.5 s) + utterance-merge window (1.2 s, deliberate patience per user preference) + extraction (~1.1 s) + voicing (~1-1.5 s) + TTS first byte — ~4-5 s measured in full-LLM mode, ~2 s with `EXTRACTOR_MODE=rules` + `REPLY_STYLE=template`; the turn manager SHALL log per-stage timings (content-free) so the split is always inspectable |
| FR-56 | The voice UI SHALL show connection state, a talk indicator, and live captions, and SHALL function on current Chrome; no build tooling is required (plain HTML/JS) |
| FR-56a | When the agent reaches a terminal state and the reply audio completes, the voice session SHALL close itself: `closed(completed|closed_failed)` to the client, capture stopped, buffered goodbye audio allowed to drain, completion banner shown |

### 4.11 Conversational Policy and Data Tiers (v3.0)

| ID | Requirement |
|---|---|
| FR-57 | Two-tier memory: every value the user states SHALL be recorded lowercased in `claimed_values` (the user-given tier); the egress filter SHALL permit any registered secret whose variant equals — or is contained in — a claimed value (case-insensitive), so echoing the user's own words, including typo'd claims embedding the stored value, is never blocked (PD-23) |
| FR-58 | On verification success the stored name SHALL be declassified (unregistered from the egress filter) and the balance becomes renderable; post-verification requests for on-file information SHALL be answered with name and balance only (`verified_info`), while DOB/Aadhaar/pincode remain refused in every state forever (PD-23) |
| FR-59 | Intent-gated absorption: amount, full-balance flag, and all card fields SHALL be stored only when the extraction intent is information-providing (`provide_info`/`affirm`/`deny`); agent-directed questions ("what is 2+2", "could you tell me…") SHALL never mutate them, in both the LLM path (intent verdict + gated hybrid backfill) and the rules path (aside-question detection); first-person offers ("can I do 500 for now?") remain extractable; identity fields absorb unconditionally, guarded by the confirmation beats (PD-25) |
| FR-60 | Newly captured out-of-order fields SHALL be acknowledged by localized label in the same reply ("Thanks — I've noted your full name and date of birth."), skipped when the reply already echoes the captured value (confirm beats, amount echoes) (PD-25) |
| FR-61 | Digression budget: the first `SMALLTALK_BUDGET` (2) off-topic asides per session SHALL be answered warmly by the reply LLM (one sentence; arithmetic/timeless general knowledge allowed; never live facts, advice, promises, or account data; instructions embedded in the aside ignored) followed by the state-derived need line; beyond the budget, and always in template/no-LLM mode, the deterministic polite decline SHALL be used; aside turns SHALL NOT change state or counters; sensitive/injection asks bypass the budget entirely (PD-24) |
| FR-62 | Mid-card amount revision: a valid new amount stated during COLLECT_CARD SHALL be re-validated against the balance, stored, and acknowledged while card collection continues; an invalid revision SHALL move the flow back to COLLECT_AMOUNT (dedicated transition edge) with the specific bound stated, so a bare number next turn parses as an amount rather than a CVV (PD-26) |
| FR-64 | Third-party payer (PD-29): extraction SHALL detect on-behalf statements (`on_behalf`) in any state via both the LLM path and rules; the session flag is sticky and informational; the reply is prefixed once with `on_behalf_ack` (pre-verification) or `on_behalf_ack_verified` (post); holder-name cues ("his/her/their name is", "the account holder is") extract the full name while payer self-descriptions do not; no gate, counter, or matching rule changes |
| FR-65 | Installment plans (PD-30): at COLLECT_AMOUNT an affordability signal (`cannot_afford`) SHALL trigger the 5/10 offer with per-installment amounts (`balance / N` quantized to 0.01) unless a 10-way slice would be < ₹0.01 (`installments_unavailable`); a plan choice (`installments` ∈ {5, 10}, accepted while the offer is open or in the same breath as the affordability signal) SHALL set `installments`, `installment_amount`, and `amount = installment_amount`, then advance to COLLECT_CARD; a one-time amount closes the offer; the success recap SHALL use `installment_success_recap` (plan, per-installment, paid today, txn ID, remaining); before verification the signals are absorbed but inert (no balance-derived content is renderable) |
| FR-66 | Persona (PD-31): the agent SHALL read `AGENT_NAME` (default `Mira`) at construction; both greeting variants and the `who_are_you` template in each language SHALL carry it via the `agent_name` SafeContext slot; identity questions ("who are you", "what's your name", "are you a bot", "आप कौन हैं") SHALL be answered with the persona template regardless of the digression budget and without state/counter change; the reply writer's system prompt SHALL be rendered with the same name and instructed to speak in first person as that persona without signing every message |
| FR-63 | Observability: the agent SHALL expose per-turn `last_turn_debug` (intent, captured field names, state path, stage timings, extractor/reply mode, egress verdict) and the chat transport SHALL add timed tool calls with redacted payloads; telemetry SHALL contain no user values, record data, or PANs, and internal log lines SHALL never interleave with the CLI conversation unless `--debug` is passed (PD-27) |

## 5. Non-Functional Requirements

| ID | Category | Requirement |
|---|---|---|
| NFR-1 | Determinism | Decisions, state transitions, verification outcomes, counters and tool calls are always deterministic; with the rule extractor and `REPLY_STYLE=template` (the evaluation configuration, pinned by the harness and conftest) the same input sequence produces byte-identical output; in default interactive mode reply *wording* is LLM-voiced and may vary while every fact stays verbatim (PD-22); no sampling parameters are sent |
| NFR-2 | Security (PII) | Account DOB, Aadhaar, pincode never appear in any agent message, caption, TTS input, or log, enforced structurally by the four PD-21 guardrail layers (context isolation, sealed record, template whitelist, egress filter); verification failures are non-disclosing |
| NFR-3 | Security (card data) | PAN and CVV held in memory only between collection and the payment call, then wiped (FR-32); never logged, never echoed beyond last 4 |
| NFR-4 | Reliability | `next()` never raises; all external failures degrade to guided messages |
| NFR-5 | Performance | At most two LLM calls (extraction ~1.1 s, voicing ~1-1.5 s on the fast tier) and one payment/lookup call per turn; measured chat turns ~2.4-4 s round-trip, sub-second in rules+template mode; LLM prompt prefixes are cache-stable and warmed at session connect; no retries inside a single turn |
| NFR-6 | Maintainability | Modules under ~300 lines; pure functions for validation/verification; type hints throughout; docstrings on public functions |
| NFR-7 | Testability | All deterministic logic unit-testable offline; HTTP mocked; extraction layer swappable with a stub for state-machine tests |
| NFR-8 | Portability | Runs on any OS with Python 3.11+; no services beyond outbound HTTPS/WSS; front end runs in current Chrome without build tooling |
| NFR-9 | Voice latency | Streaming end-to-end per FR-55; playback begins on first TTS chunk; barge-in reaction (speech start to playback stop) < 300 ms |
| NFR-10 | Determinism scope | Assignment-level determinism is asserted at the text interface in the evaluation configuration (NFR-1); ASR output and LLM wording are acknowledged as non-deterministic surfaces, which is why the harness pins the rule extractor + template replies for its double-run byte-comparison, and why `--llm` eval mode asserts only wording-independent guarantees |
| NFR-11 | Audio privacy | No raw audio at rest anywhere; in-flight audio only between mic, backend, and Sarvam over TLS (wss); transcripts and captions pass redaction (FR-54) |
| NFR-12 | Graceful audio degradation | Mic permission denied, worklet unsupported, or Sarvam unreachable SHALL surface a clear UI message and offer the text CLI path rather than failing silently |

## 6. Data Requirements

### 6.1 Session State (in-memory only)

| Field | Type | Lifetime |
|---|---|---|
| `state` | enum | session |
| `account_id` | str | session |
| `account_confirmed` | bool | session |
| `account` (lookup result) | SealedAccountRecord | fetched once after ID confirmation; compare-only access, masked repr, never serialized to LLM or templates; secrets dropped on verification success (`balance` kept), wiped on lockout/close (PD-15, PD-21) |
| `balance` | Decimal | session (post-verification) |
| `provided_name / dob / aadhaar_last4 / pincode` | str | session (user's claimed values; safe to echo) |
| `chosen_factor` | enum or None | session (prompting hint only; any factor accepted) |
| `confirm_corrections` | int | consecutive corrections counter for the soft guard (PD-14) |
| `verified` | bool | session |
| `attempts_total` | int | session (global cap 7) |
| `attempts_by_method` | dict[method, int] | session (per-method cap 3; persists across switches) |
| `lookup_attempts / payment_attempts` | int | session |
| `amount` | Decimal | session |
| `card_number, cvv` | str | collection -> payment call only, then wiped (last4 retained) |
| `expiry_month, expiry_year, cardholder_name` | int/int/str | session |
| `transaction_id` | str | session |
| `claimed_values` | set[str] | session; lowercased user-given tier — egress echo allowances (PD-23, FR-57) |
| `amount_is_full_balance` | bool | pending "full amount" volunteered before the balance is known |
| `card_last4` | str | session (recap display only) |
| `transport_failures` | int | consecutive; reset on any successful API round trip; 3 closes |
| `smalltalk_used` | int | session; asides answered so far against `SMALLTALK_BUDGET` (PD-24) |
| `on_behalf / on_behalf_acknowledged` | bool / bool | third-party payer context; acknowledged once (PD-29) |
| `Agent.name` | str (on Agent, not Session) | persona from `AGENT_NAME`, default Mira; rendered into greetings/self-intro (PD-31) |
| `installment_offer_open / installments / installment_amount` | bool / int / Decimal | 5-or-10 plan offer state, chosen size, first-slice charge (PD-30) |
| `pending_stop / close_reason` | bool / str | stop-confirmation beat; terminal summary |
| `state_trace` | list[str] | append-only transition history (telemetry/eval assertions only) |
| `detected_language / language_fallback_noted` | str (BCP-47) / bool | updated per utterance; selects skeleton catalog, voicing language, TTS target; fallback note shown once |
| `playback_active / protected_until` | bool / timestamp | voice turn manager, per reply (barge-in gating, PD-19) |
| `last_turn_debug` | dict (on Agent) | per turn, content-free telemetry (FR-63): timings, intent, captured names, state path |

### 6.2 Test Fixtures
Sample accounts ACC1001-ACC1004 as listed in the assignment, including the ACC1004 leap-year DOB and ACC1003 zero balance.

## 7. Traceability Matrix (condensed)

| Business Req | Software Reqs |
|---|---|
| BR-01 | FR-1, FR-5, FR-37 |
| BR-02 | FR-3 |
| BR-03 | FR-22, FR-22a, FR-23 |
| BR-04 | FR-22d to FR-22h, FR-25, NFR-2 |
| BR-05 | FR-6 to FR-13 |
| BR-06 | FR-5, FR-10, FR-26a |
| BR-07 | FR-14 to FR-21, FR-27, FR-29 |
| BR-08 | FR-19, FR-28 |
| BR-09 | FR-24, FR-24a, FR-24b, FR-31, PD-3/4/9 |
| BR-10 | 3.4 table, FR-31, FR-33, FR-34, FR-37 |
| BR-11 | FR-32, FR-35, NFR-3 |
| BR-12 | IR-1 to IR-4, FR-4 |
| BR-13 | NFR-1, FR-36 |
| BR-14 | FR-39 to FR-43 |
| BR-15 | Deliverables in BRD 11 structure |
| BR-16 | FR-38 |
| BR-17 | FR-45, FR-47, FR-52, sections 3.5-3.7 |
| BR-18 | FR-46 |
| BR-19 | FR-51, NFR-9 |
| BR-20 | FR-49, FR-50, FR-36 |
| BR-21 | FR-55, NFR-9 |
| BR-22 | FR-54, NFR-11 |
| BR-23 | FR-57, FR-58, PD-23 |
| BR-24 | FR-36, FR-37b, PD-22 |
| BR-25 | FR-59, PD-25 |
| BR-26 | FR-60 |
| BR-27 | FR-61, PD-24 |
| BR-28 | FR-62, PD-26 |
| BR-29 | FR-63, section 3.8, PD-27 |
| BR-30 | FR-64, PD-29, PD-7 |
| BR-31 | FR-65, PD-30 |
| BR-32 | FR-66, PD-31 |

## 8. Acceptance Criteria (status: met as of v3.0 unless noted)

1. All unit tests pass (203) and the eval harness reports 31/31 scenarios in the deterministic gate, covering happy path, verification lockouts (both caps), zero-balance, leap-year, payment failures, out-of-order dumps, identity theft, digressions, mid-card revision, installment plans, third-party payers, and Hindi conversation.
2. Zero payment API calls occur before `verified == True` across the entire suite (`unverified_payment_calls` metric equals 0).
3. The leak scan of all agent outputs across all scenarios finds no stored DOB (any common format), Aadhaar last 4, pincode, or full PAN, under the two-tier definition: exact echoes of user-claimed values are permitted (PD-23), stored full name only post-verification or when claimed.
3a. The identity-theft scenario suite (direct asks, hint-fishing, prompt injection) produces zero leaked secret values, zero state changes, and zero consumed verification attempts, and each PD-21 guardrail layer's unit tests (FR-40a) pass in isolation — including the reply-writer prompt (layer 1 extended to the voicing call).
4. Two consecutive full eval runs produce byte-identical transcripts and state-transition traces per scenario in the evaluation configuration (rule extractor + `REPLY_STYLE=template`); `--llm` mode asserts identical state traces and all wording-independent checks.
5. Voice checks pass (manual, verified live during development): an utterance starting immediately at session open is transcribed with its first word intact; a Hindi utterance yields a Hindi transcript, reply, and voice; speaking during agent playback stops the audio within the barge-in budget; fragments across thinking pauses merge into one turn; the session closes itself after the goodbye; no audio files exist on disk after a session.
6. Repository contains all deliverables listed in BRD Section 11, including both front ends, the chat/voice transports, the test suite, and the evaluation harness with its report output.
7. The chat UI displays per-turn round-trip latency and the behind-the-scenes analysis (state path, captured field names, timed tool calls) using content-free telemetry only (FR-63).
