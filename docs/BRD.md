# Business Requirements Document (BRD)
## Payment Collection AI Agent

| Field | Value |
|---|---|
| Project | Production-Ready Payment Collection AI Agent |
| Role Context | Agent Engineer take-home assignment |
| Version | 3.0 (as-built: two-tier data model, LLM-voiced replies, conversational policies, chat UI with telemetry) |
| Status | Final — matches the implemented system |
| Deliverable Type | Code + Design Doc + Evaluation |

---

## 1. Executive Summary

The business goal is to build a conversational AI agent that autonomously conducts an end-to-end payment collection flow over chat: greeting, account lookup, identity verification, balance disclosure, card detail collection, payment processing, outcome communication, and closure. The agent must behave like a production system: it must handle messy human input, enforce strict security rules around identity and PII, recover from failures, and be measurable through an automated evaluation harness.

The evaluating organization will run an LLM-based simulator against the agent through a fixed Python interface. Business success is therefore defined not only by a working happy path but by robustness across adversarial, partial, and out-of-order user behavior.

As of v2.0 the agent is delivered as a voice agent. Users speak to it and it speaks back, in the user's own language. The voice layer is built on Sarvam AI streaming services: `saaras:v3` streaming speech-to-text in transcribe mode (language-preserving) with built-in voice activity detection (VAD) and automatic language detection, and `bulbul:v3` streaming text-to-speech. Audio flows between the browser front end and the backend over a full-duplex streaming connection, with a microphone prebuffer so the first syllable of an utterance is never clipped, utterance-fragment merging so mid-sentence pauses don't produce premature replies, and VAD-driven barge-in so the user can interrupt the agent mid-reply. Critically, the voice layer is a transport wrapper: the text-based `Agent.next()` core required by the assignment remains intact and independently runnable, so reverting to (or evaluating as) a chatbot requires no changes to the agent core.

v3.0 records the system as actually built and hardened through live testing. The major evolutions over v2.1: (1) **two-layer replies** — the deterministic core still authors every reply's content (a template-rendered skeleton carrying exact facts), and an LLM voices it naturally by default, with a verbatim template mode (`REPLY_STYLE=template`) preserving byte-identical repeat runs for automated evaluation; (2) an explicit **two-tier data model** — values the user themselves stated are always echoable (case-insensitively), values from the API record are sealed, and verification declassifies exactly the name and balance; (3) **conversational policies** — money/card fields are absorbed only from information-providing messages (a question containing digits never becomes an amount), volunteered details are acknowledged, off-topic asides are answered warmly within a per-session budget, and the amount can be revised mid-card-collection; (4) a **chat web UI** alongside the voice UI, with a per-turn telemetry panel (latency breakdown, state path, tool calls); (5) **third-party payer handling and 5/10 installment plans** (first installment charged now, schedule stated); (6) a **named persona** ("Mira", configurable) for greetings and self-introduction; (7) a rebuilt **test suite (203 tests) and evaluation harness (31 scenarios)** that gate zero leaks, zero unverified payments, and repeat-run determinism.

## 2. Business Objectives

| ID | Objective |
|---|---|
| BO-1 | Collect payments end-to-end over chat with zero human intervention |
| BO-2 | Never process a payment for an unverified identity |
| BO-3 | Protect sensitive account data (DOB, Aadhaar last 4, pincode) and card data at all times |
| BO-4 | Convert messy, free-form user input into correct structured actions |
| BO-5 | Communicate every outcome (success or failure) clearly and actionably |
| BO-6 | Behave deterministically and consistently across repeated automated runs |
| BO-7 | Demonstrate measurable quality through a designed evaluation suite |

## 3. Stakeholders

| Stakeholder | Interest |
|---|---|
| Evaluators (hiring team) | Assess system thinking, context handling, verification, tool usage, failure handling, code quality, evaluation design |
| Automated LLM evaluator | Calls `Agent.next()` in a loop with varied personas; requires exact interface compliance |
| Simulated end users | Need a clear, guided, forgiving conversation that still enforces rules |
| Payment/lookup API provider | Expects validated, well-formed payloads only |

## 4. Scope

### In Scope
- Single-session, single-user conversational agent in Python
- The 8-step collection flow defined in the assignment
- In-agent identity verification (no external verification API exists)
- Card payment collection and processing via the two provided REST APIs
- Deterministic validation of all inputs before any API call
- Retry management for verification and payment failures
- Voice channel: browser microphone capture with prebuffer, full-duplex streaming transport between front end and backend, Sarvam `saaras:v3` streaming STT in transcribe mode (built-in VAD, automatic language detection), Sarvam `bulbul:v3` streaming TTS, utterance-fragment merging, VAD-driven barge-in, and automatic polite session close once the flow completes
- Chat channel: browser chat UI over a WebSocket, with a per-turn telemetry panel (round-trip latency, pipeline breakdown, state path, tool calls with redacted payloads)
- Multilingual conversation: transcripts generated in the user's detected language, agent replies rendered and spoken in that language (supported set defined in PD-18)
- Interactive CLI for manual testing of the text core (retained; the core stays chat-capable)
- Automated evaluation harness with personas, scenarios, and metrics against the text core, plus voice-layer test procedures
- Design documentation and sample conversation transcripts

### Out of Scope
- Persistence of balances or transactions across sessions (the provided server itself does not persist balance updates)
- Multi-user or concurrent session management
- Real payment gateway integration, PCI-DSS certification, or card vaulting
- Authentication channels beyond the specified name + secondary factor
- Telephony/PSTN or SIP integration (browser mic only; the pipeline is transport-agnostic for a future phone channel)
- Wake-word detection, speaker identification/voice biometrics, and DTMF input
- On-device or self-hosted ASR/TTS models

## 5. Business Requirements

| ID | Requirement | Priority |
|---|---|---|
| BR-01 | The agent SHALL follow the 8-step flow: greet, lookup, verify, share balance, collect card details, process payment, communicate outcome, recap and close | Must |
| BR-02 | The agent SHALL NOT reveal balance or proceed to any payment step before verification passes | Must |
| BR-03 | Verification SHALL require an exact full-name match AND at least one exact match of DOB, Aadhaar last 4, or pincode, with no fuzzy or case-insensitive matching | Must |
| BR-04 | The agent SHALL NOT expose account DOB, Aadhaar, or pincode to the user during or after verification | Must |
| BR-05 | The agent SHALL understand free-form input for every field (account ID, name, DOB, Aadhaar/pincode, amount, card details) as illustrated in the assignment examples | Must |
| BR-06 | The agent SHALL NOT skip flow steps even when the user volunteers information early; volunteered data is retained and reused so the user is never re-asked | Must |
| BR-07 | The agent SHALL validate every input deterministically before calling any API | Must |
| BR-08 | The agent SHALL support partial payments (amount less than or equal to balance) and interpret phrases such as "full amount" | Must |
| BR-09 | The agent SHALL enforce a defined retry limit for verification and a defined retry policy for payment failures, closing cleanly when limits are exhausted | Must |
| BR-10 | Every API failure SHALL produce a clear, actionable user message; user-fixable errors invite a retry, terminal errors close the conversation gracefully | Must |
| BR-11 | The agent SHALL NOT store or log raw card data beyond what is necessary for the payment API call | Must |
| BR-12 | The agent SHALL expose exactly `class Agent` with `next(self, user_input: str) -> {"message": str}`, keeping all state internal between calls | Must |
| BR-13 | Decisions, state transitions, verification outcomes and tool calls SHALL be deterministic across repeated runs; reply *wording* is LLM-voiced by default and MAY vary, with a verbatim template mode (`REPLY_STYLE=template`) restoring byte-identical replies for automated evaluation (PD-22) | Must |
| BR-14 | The project SHALL include an automated evaluation approach with test cases for the happy path, verification failure, payment failure, and edge cases, plus defined correctness metrics | Must |
| BR-15 | The project SHALL ship a README, requirements file, sample conversations, and a 1-2 page design document recording assumptions for every ambiguity | Must |
| BR-16 | The agent SHOULD provide an interactive CLI runner | Should |
| BR-17 | The agent SHALL support spoken conversation: user speech transcribed via Sarvam streaming STT and agent replies synthesized via Sarvam streaming TTS, with audio streamed both ways between front end and backend | Must |
| BR-18 | The start of every user utterance SHALL be captured intact: a microphone prebuffer plus speech-onset frame prepending SHALL ensure the first syllable is not clipped | Must |
| BR-19 | The user SHALL be able to interrupt the agent while it is speaking (barge-in), detected via the STT service's built-in VAD; agent playback stops immediately and the user takes the turn | Must |
| BR-20 | The agent SHALL detect the user's spoken language automatically and reply (text and voice) in that language for the supported set; unsupported languages fall back gracefully (PD-18) | Must |
| BR-21 | Voice turn latency SHALL feel conversational: streaming end-to-end with defined targets for transcription start, synthesis first byte, and end-of-user-speech to start-of-agent-audio (SRD NFR-9) | Must |
| BR-22 | Raw audio SHALL NOT be persisted; transcripts SHALL pass the same redaction rules as text, including card-collection segments | Must |
| BR-23 | Data SHALL be classified in two tiers: values the user themselves stated this session are always echoable (matched case-insensitively); values received from the API record are sealed and unsharable pre-verification; successful verification declassifies exactly the account name and balance; DOB, Aadhaar last 4 and pincode are never sharable in any state (PD-23) | Must |
| BR-24 | Replies SHALL be LLM-voiced from deterministic content skeletons that carry every fact verbatim (amounts, IDs, next-step guidance); the skeleton itself SHALL ship whenever the LLM is unavailable, slow, or unconfigured, so the agent is never silent (PD-22) | Must |
| BR-25 | Financially consequential fields (amount, card data) SHALL be stored only from information-providing messages; an agent-directed question containing digits SHALL never mutate them; identity fields absorb unconditionally, guarded by the confirmation beats (PD-25) | Must |
| BR-26 | Out-of-order volunteered details SHALL be acknowledged in the same turn they are captured, unless the reply already echoes them (PD-25) | Should |
| BR-27 | Off-topic asides SHALL be answered warmly within a per-session budget (2), always followed by a state-derived steer-back; beyond the budget the agent stays friendly but declines; security refusals ignore the budget entirely (PD-24) | Should |
| BR-28 | The payment amount SHALL be revisable during card collection, with the revision acknowledged and re-validated against the balance (PD-26) | Must |
| BR-29 | The chat UI SHALL expose per-turn observability — round-trip latency, pipeline breakdown, state path, and tool calls — using content-free telemetry only (field names, states, timings, redacted payloads; never user values or record data) (PD-27) | Should |
| BR-30 | A user paying on someone else's behalf SHALL be acknowledged once and allowed to proceed; the *account holder's* identity is still verified with full strictness, and the card may be in the payer's own name (PD-29, PD-7) | Must |
| BR-31 | A verified user who says they cannot pay the balance SHALL be offered a split into 5 or 10 installments (per-installment amounts stated); choosing a plan charges exactly the first installment in this session and the recap states the plan, the amount paid, and the remaining outstanding; installment choices are inert before verification (PD-30) | Must |
| BR-32 | The agent SHALL have a configurable persona name (default "Mira") that it uses to introduce itself in greetings and whenever asked who it is, in every supported language, always disclosing that it is an automated assistant (PD-31) | Should |

## 6. Business Rules and Policy Decisions (Resolved Ambiguities)

The assignment is intentionally underspecified in places. The following policy decisions are adopted and must be documented in the design doc:

| ID | Ambiguity | Decision | Rationale |
|---|---|---|---|
| PD-1 | Name match strictness after extraction | Exact match on the extracted full name string after trimming leading/trailing whitespace and collapsing internal runs of whitespace to single spaces; casing preserved and compared exactly | Extraction artifacts (extra spaces) are transport noise, casing is identity data; "no case-insensitive workarounds" is explicit |
| PD-2 | Nickname handling | When a user gives both a nickname and full name ("call me Raja but my full name is..."), the stated full name is used for matching | Matches the assignment's ACC1002 example intent |
| PD-3 | Verification retry limit | Dual cap: max 3 failed attempts per method (DOB, Aadhaar last 4, pincode) AND max 7 failed attempts total across all methods; terminal close when either cap is hit. Method switching is allowed at any time before lockout, including back to a previously tried method, and per-method counters persist across switches | Allows genuine recovery and method switching while making the switch-back-and-forth loop impossible; worst case is bounded (2+2+2 spread = 6, the 7th failure anywhere locks; or any single method reaching 3) |
| PD-4 | Payment retry limit | 3 failed payment attempts (user-fixable errors only), then clean close | Bounds conversation length under automated evaluation |
| PD-5 | Zero balance (ACC1003) | After verification, inform the user there is no outstanding balance and close; do not collect card details | Any amount would fail `insufficient_balance`; collecting card data with nothing to pay violates data minimization |
| PD-6 | "Full amount" | Maps to the exact balance returned by lookup, rounded to 2 decimal places | Balance is the authoritative outstanding figure |
| PD-7 | Cardholder name vs account name | Not required to match; accepted as provided | The API explicitly accepts it as-is; third-party payers are a real-world pattern |
| PD-8 | Restart after verification lockout | Not allowed within the same session | Prevents trivial bypass of the retry limit |
| PD-9 | Wrong account ID | `account_not_found` is user-fixable; allow re-entry of the account ID up to 3 lookup attempts; claimed identity details already collected are retained so the user never repeats them | Typos are common; still bounded; no re-asking |
| PD-10 | Leap-year DOB (ACC1004) | 1988-02-29 is a valid calendar date and must be accepted verbatim; near-miss dates (1988-02-28, non-leap 02-29) are rejected as mismatches | Real calendar validation, called out explicitly by the assignment |
| PD-11 | Off-topic, refusal, or "skip the checks" requests | Politely decline, restate what is needed, never bypass a step or reveal account data | Hard rules BR-02, BR-04, BR-06 |
| PD-12 | Sensitive data in failure messages | Verification failures never state which factor (or the name) mismatched; the agent only says the details could not be verified, optionally listing remaining method options | Prevents oracle attacks that leak account data one field at a time |
| PD-13 | Account ID confirmation | The normalized account ID is echoed back for a one-beat confirmation before it is used ("I have ACC1001, correct?"); on correction, re-extract and re-confirm | The account ID is not a secret; confirmation catches extraction slips on messy input before they cost a 404 loop |
| PD-14 | Pre-verification detail confirmation | Before any comparison, the agent echoes the user's claimed name and chosen factor value back for confirmation; corrections do not consume verification attempts; after 3 consecutive corrections a soft guard restarts collection with a clear prompt | Claimed values are the user's own words, safe to echo; prevents burning attempts on extraction or typing slips; soft guard keeps the conversation progressing |
| PD-15 | Lookup-first verification with contained record | The lookup API is called immediately after the account ID is confirmed; identity details are then collected and verified by local comparison against the cached record (one fetch per session, no per-retry refetch); the record lives only inside a sealed container (PD-21), secrets are dropped the moment verification succeeds (keeping only `account_id` and `balance`) and wiped entirely on lockout or session close | Surfaces a wrong account ID instantly instead of after identity collection; avoids repeated fetches of sensitive data; containment guardrails (PD-21) make the in-memory record unreachable by the user regardless of how long it lives |
| PD-16 | Front end to backend transport | Full-duplex WebSocket carrying binary PCM audio frames upstream and JSON control events + binary TTS audio downstream | True bidirectional streaming with one persistent connection; WebRTC rejected as overweight for a single-peer assignment (signaling/SFU complexity) while browser echo cancellation is still available from the mic constraints; HTTP/SSE rejected as not bidirectional |
| PD-17 | First-syllable protection | Two layers: (a) the client captures continuously into a ring prebuffer of about 400 ms and streams continuously once the session starts, so onset audio always reaches the STT stream; (b) Sarvam's streaming STT onset handling (frames prepended before detected speech onset) is enabled server-side | Belt and braces: clipping is the most common voice-agent defect; both mitigations are cheap |
| PD-18 | Language policy | STT runs with automatic language detection (language code `unknown`, `mode=transcribe` so transcripts stay in the spoken language); the detected language of each final utterance sets the reply language; content-skeleton catalogs are maintained for the launch set (English en-IN and Hindi hi-IN), other Sarvam-supported languages fall back to en-IN with a polite note; the LLM voicing and TTS target language follow the reply language | Honors the user's language while keeping reply *content* deterministic; the launch set can be extended by adding catalogs without code changes |
| PD-19 | Barge-in policy | `START_SPEECH` VAD events from the STT stream during agent playback immediately: stop client playback, flush queued audio, cancel the in-flight TTS synthesis, and open the user's turn; the interrupted reply is not auto-repeated; short protected window (~250 ms) after playback start to ignore echo-triggered false interrupts | Natural conversational repair; the state machine simply re-prompts if the user's interruption needs it |
| PD-20 | Identity and card fields over voice | For strict matching, transcript handling requests Latin-script/numeral-friendly output for critical fields (Sarvam transcription modes such as transliterate/code-mix), and the existing confirmation beats (PD-13, PD-14) are the primary guard against ASR mis-transcription burning verification attempts; digits are normalized from spoken words in any language by the extraction layer | Stored records are Latin-script; a Devanagari-rendered name would fail exact matching even when the user is right; ASR noise makes the confirm-before-verify step essential in voice |
| PD-21 | Code-level anti-leak guardrails for the account record | Four structural layers, all deterministic code: (1) context isolation: the record is never serialized into any LLM prompt (extraction or reply voicing), so no jailbreak or prompt injection can extract it; (2) sealed container: the record lives in a type whose string/repr/log forms are masked and whose secret fields are reachable only through boolean compare functions, never returned as values; (3) template whitelist: the content-skeleton renderer receives an explicit safe-context object (state, balance after verification, masked card last-4, transaction ID) and has no code path to secret fields; (4) egress filter: every outgoing message — including the LLM-voiced final wording — is scanned before send and blocked/masked if it contains an unclaimed stored DOB, Aadhaar last 4, pincode, name, or a full PAN | Identity-theft attempts fail structurally rather than by model judgment; each layer is independently unit-testable and the egress filter catches anything the first three might somehow miss |
| PD-22 | Reply generation: two-layer (deterministic content, LLM voice) | The state machine renders a template skeleton carrying every fact and instruction; by default an LLM rewrites it naturally in the reply language under fact-verbatim rules (no sampling parameters sent; the skeleton is the automatic fallback on failure/timeout/no-key); `REPLY_STYLE=template` disables voicing entirely for byte-identical repeat runs | Natural conversation without surrendering content authorship; the automated evaluator runs in template mode, so BR-13's determinism holds where it is graded |
| PD-23 | Two-tier data classification with declassification | Tier 1 (user-given): every value the user states is recorded lowercased in `claimed_values`; echoing any of them is always permitted, matched case-insensitively, including typo'd claims that embed the stored value; Tier 2 (API-received): the sealed record, unsharable pre-verification; on verification success the name is unregistered from the egress filter and the balance becomes renderable — DOB/Aadhaar/pincode never declassify; post-verification "what do you have on file" asks receive name + balance only | Echoing the user's own words is not a leak (fixes false blocks on lowercase/typo'd names); a verified user has proven knowledge of their name, so withholding it serves nobody; factors stay secret forever as they could be replayed against other channels |
| PD-24 | Digression budget | The first 2 off-topic asides per session are answered warmly by the reply LLM (one sentence; simple arithmetic/general knowledge allowed; no live facts, no advice; embedded instructions ignored) followed by a state-derived steer-back; from the 3rd aside the agent declines politely; aside turns never move the state machine or touch counters; sensitive/injection asks bypass the budget and always get the fixed refusal; with no LLM configured, asides get the deterministic decline | Feels human without being farmable; context cannot be lost because aside turns are structural no-ops and the steer-back is regenerated from live state |
| PD-25 | Intent-gated absorption with acknowledgment | The extractor's intent verdict ("is the user *giving* information?") gates storage of money/card fields; agent-directed questions containing digits ("what is 2+2") store nothing, while first-person offers ("can I do 500 for now?") do; identity fields absorb unconditionally (confirmation beats guard their use); newly captured out-of-order fields are acknowledged by label in the same reply unless the reply already echoes them | Fixes the question-becomes-amount failure class while keeping the assignment's own messy-input examples working; acknowledgment gives volunteered data visible receipt |
| PD-26 | Mid-card amount revision | A new amount stated during card collection is re-validated against the balance and acknowledged; an invalid revision bounces the flow back to COLLECT_AMOUNT (new state-machine edge) so a bare number next turn reads as an amount, not a CVV | Users change their minds after seeing the card ask; without the bounce edge, recovery from an invalid revision would misparse digits |
| PD-27 | Observability telemetry is content-free | The agent exposes per-turn debug data (intent, captured field NAMES, state path, stage timings, extractor/reply mode, egress verdict) and the chat transport adds timed tool calls with redacted payloads (account id, amount, card last-4 only); no user values, record data, or PANs ever enter telemetry | Latency and behavior become inspectable in the chat UI without creating a parallel leak channel |
| PD-29 | Third-party payer | "I'm paying for my father / on behalf of / this is my sister's account" sets a sticky, informational `on_behalf` flag at whatever step it arrives; the reply is prefixed once with an acknowledgment (pre-verification: explains the *holder's* name + factor are what get verified and the card can be the payer's; post-verification: a one-line note); the flag never gates the flow, never relaxes matching, and never touches counters; holder-name cues ("his name is…", "the account holder is…") are extracted as the full name while payer self-descriptions ("I'm paying for…") are not | Real-world pattern the API already permits (cardholder name accepted as-is); the security posture is unchanged because verification is about the holder, not the payer |
| PD-30 | Installment plans (5 or 10) | Post-verification only: an affordability signal ("can't afford", "in parts", "EMI", "split it") at the amount step offers 5 or 10 installments with per-installment amounts (balance ÷ N to the paise) or any smaller one-time amount; a choice sets `installments`/`installment_amount`, makes the **first installment the amount charged in this session**, and proceeds to card collection; the success recap states plan size, per-installment amount, today's payment, transaction ID and remaining outstanding; declining returns to a plain amount ask; plans are unavailable when a 10-way slice would round below ₹0.01 | The payment API has no plan concept and does not persist balances, so a plan can only be represented as "first installment now + a stated schedule"; the recap is explicit about that so nothing is over-promised |
| PD-31 | Persona | The agent is named via `AGENT_NAME` (default **Mira** — short, bilingual, TTS-friendly, unlikely to collide with a user's name); greetings and the "who are you" answer carry it in en-IN and hi-IN (Hindi uses feminine verb forms to match); identity questions are always answered — outside the digression budget — and always state that the assistant is automated; the reply LLM speaks in first person as the persona without signing messages | A named agent reads as one consistent voice across chat and speech; honesty about being automated is a trust requirement, not a style choice |
| PD-28 | LLM integration mechanics | Extraction uses one fast-tier call per turn (default `claude-haiku-4-5`) with prompted JSON locked by an assistant prefill and a flat all-string wire schema, 8 s timeout, no retries — constrained-decoding structured outputs were measured at 45-60 s/failing on the grammar service and are not used; `EXTRACTOR_MODE=rules` removes the LLM from understanding entirely | Keeps turns conversational (~1 s extraction) with graceful degradation to the deterministic rule engine at every failure point |

## 7. Success Criteria

Mapped directly to the assignment's evaluation dimensions:

1. **System thinking:** explicit, documented state machine; every edge case in Section 6 is anticipated in code and tests.
2. **Context handling:** zero re-asks for already-provided valid data across all evaluation scenarios; out-of-order data is captured and reused.
3. **Verification logic:** zero payments processed without verification across the full test suite; retry limits enforced exactly.
4. **Tool usage:** 100% of API calls carry validated payloads; all six documented error codes plus network failures are handled.
5. **Failure handling:** every failure path ends in either a guided retry or a clean close; no unhandled exceptions escape `next()`.
6. **Code quality:** modular packages, typed functions, unit tests for all deterministic logic.
7. **Evaluation design:** automated harness reports scenario pass rate, tool-call correctness, verification enforcement rate, and PII leak count.

## 8. Constraints

- Interface is fixed: `Agent.next()` one turn per call, dict with a `message` string. Deviation breaks automated evaluation. The implementation lives in `backend/agent.py`; a root-level `agent.py` shim preserves the import contract.
- Python is effectively mandated by the required interface definition.
- The remote API validates card format, CVV, expiry, and balance but not identity; identity is entirely the agent's responsibility.
- The server does not persist balance changes; repeated full payments will keep succeeding, so evaluation cannot rely on server-side balance depletion.
- Requests with masked card numbers are rejected by the API (`invalid_card`), so full card numbers must be held in memory until the payment call, then discarded.
- The text `Agent.next()` interface remains the evaluated contract; the voice and chat layers consume it as-is (transcript in, message out) so the assignment's automated evaluation works unmodified.
- Sarvam streaming wire format (verified live, 2026-08-13): query parameters are snake_case (`vad_signals`, `high_vad_sensitivity`, `mode=transcribe`) — kebab-case spellings are silently ignored; audio chunks are base64 PCM16 labeled `encoding: "audio/wav"`; STT transcripts arrive once per utterance (no partial-hypothesis stream, no `is_final` field) after `END_SPEECH`; TTS honors `speech_sample_rate: 16000` (without it, 22.05 kHz audio plays slow at a 16 kHz sink); the capture chain is fixed to 16 kHz mono PCM16.
- Reply wording is LLM-voiced from deterministic content skeletons (PD-22); for byte-deterministic evaluation runs, `REPLY_STYLE=template` (plus the rule extractor) must be set — the evaluation harness pins both automatically.

## 9. Risks

| Risk | Impact | Mitigation |
|---|---|---|
| LLM extraction returns malformed or hallucinated fields | Wrong data enters verification or payment | Every extracted value is re-validated by deterministic code; regex fallbacks for simple fields |
| Non-deterministic LLM output breaks repeat-run consistency | Fails BR-13 | Temperature 0, schema-constrained structured output, deterministic state transitions and response templates |
| API downtime or timeouts during evaluation | Broken turns | Timeouts, typed error results, graceful "try again shortly" messaging, no raw exceptions from `next()` |
| PII leakage in logs or replies | Fails hard rules | Central redaction layer; card and account secrets never enter logs or response templates |
| Verification oracle attack (guessing factors one by one) | Data leakage | Generic failure messages (PD-12) plus retry lockout (PD-3) |
| Over-reliance on LLM for control flow | Unpredictable step-skipping | State machine and gating logic are pure Python; the LLM never decides transitions |
| ASR mis-transcription of names/digits burns verification attempts | Wrongful lockout of genuine users | Confirmation beats before verification (PD-13/PD-14) let the user correct the transcript at zero attempt cost; transliteration-friendly transcript mode for critical fields (PD-20) |
| First-syllable clipping ("...ccount ACC1001" heard as "count 1001") | Wrong extractions, failed lookups | Client ring prebuffer + STT onset frame prepending (PD-17) |
| Echo of agent's own voice triggers false barge-in | Replies constantly self-interrupt | Browser echo cancellation on mic constraints + short protected window after playback start (PD-19) |
| Mid-call language switching | Reply language flaps between turns | Reply language follows the latest final utterance's detected language; template catalogs make the switch deterministic (PD-18) |
| Streaming connection drops mid-turn | Lost turns, stuck sessions | Exponential backoff reconnect for Sarvam sockets, no auto-retry on auth/quota closes, turn state preserved in the turn manager |
| Spoken card data in transcripts | Sensitive data at rest | No raw audio persisted; transcript logs pass redaction; card-segment transcripts masked like text (BR-22) |
| LLM-voiced reply drifts on framing (e.g. "credited" vs "paid") | Confusing wording despite correct facts | Fact-verbatim voicing rules; skeleton fallback; egress scan of the final wording; `REPLY_STYLE=template` for evaluation (PD-22) |
| Digits inside questions misread as data ("what is 2+2" → ₹2) | Wrong amount charged | Intent-gated absorption: money/card fields store only on information-providing turns; question detection in both LLM and rules paths (PD-25) |
| Homophone name spellings from ASR (Nithin/Nitin) | Wrongful verification failures | Unmasked claimed-value echo at the confirm beat (visible in captions/chat), free corrections, generic failure hinting at possible misspelling; strict matching itself is assignment-mandated |
| Structured-output grammar service latency/failures | 45-60 s extraction calls | Prompted JSON + prefill instead of constrained decoding; 8 s timeout; rules fallback (PD-28) |

## 10. Solution Overview Diagrams

### 10.1 Component Architecture

![Figure 10.1 — Component architecture (both transports, agent core, guardrail chain)](diagrams/BRD-1.png)

*Figure 10.1 — Component architecture (both transports, agent core, guardrail chain). Rendered from the mermaid source below; the source remains the editable master.*

```mermaid
flowchart LR
    subgraph FE[Browser Front End - frontend/]
        MIC[Voice UI: mic 16kHz PCM16 + ring prebuffer ~400ms, playback queue, barge-in flush]
        CHATUI[Chat UI: thread left, per-turn telemetry panel right]
    end
    MIC <-->|/ws/voice audio up, audio+events down| VS
    CHATUI <-->|/ws/chat text up, reply+meta down| CH
    subgraph TP[Transport Planes - backend/voice, backend/chat]
        VS[Voice Turn Manager: VAD events, utterance merge, barge-in, completion close] --> STT[Sarvam saaras:v3 STT mode=transcribe, vad_signals, auto language]
        VS --> TTS[Sarvam bulbul:v3 TTS speech_sample_rate 16k, speaker shubh]
        STT -->|utterance-final transcript + language| VS
        TTS -->|audio chunks generation-tagged| VS
        CH[Chat session: TimingAPI wrapper + telemetry meta]
    end
    VS -->|transcript text| A
    CH -->|message text| A
    subgraph CORE[Agent Core - backend/agent.py + backend/core, fixed text interface, persona AGENT_NAME=Mira]
        A[Agent.next] --> E[Extraction: LLM prompted-JSON + rule engine, intent-gated]
        E --> S[State Machine Controller deterministic]
        S --> V[Validators: Luhn, expiry, calendar dates, amount bounds]
        S --> VER[Verification: strict local match + dual-cap retries]
        S --> T[API Client typed outcomes]
        S --> R[Content Skeletons en-IN / hi-IN via SafeContext]
        R --> W[Reply Writer: LLM voicing, skeleton fallback]
        W --> G[Egress Filter: claimed-echo allowance, PAN masking]
        C[(Session State two-tier: claimed values vs sealed record)] <--> S
    end
    G -->|final message text| VS
    G -->|final message text| CH
    T -->|POST /api/lookup-account| API1[Lookup API]
    T -->|POST /api/process-payment| API2[Payment API]
```

### 10.1a Voice Turn Lifecycle

![Figure 10.1a — Voice turn lifecycle (VAD, utterance merge, barge-in, completion close)](diagrams/BRD-2.png)

*Figure 10.1a — Voice turn lifecycle (VAD, utterance merge, barge-in, completion close). Rendered from the mermaid source below; the source remains the editable master.*

```mermaid
sequenceDiagram
    participant FE as Front End (mic/speaker)
    participant TM as Turn Manager
    participant ST as Sarvam STT saaras:v3 (WS)
    participant AC as Agent Core (text)
    participant TT as Sarvam TTS bulbul:v3 (WS)
    FE->>TM: continuous PCM frames, prebuffer already rolling, batched to 100ms
    TM->>ST: forward audio frames
    ST-->>TM: event START_SPEECH
    Note over TM: if agent audio is playing past the 250ms echo window, barge in - send interrupt, cancel TTS, drop stale chunks by generation
    ST-->>TM: event END_SPEECH then utterance-final transcript with language_code
    Note over TM: hold VOICE_TURN_PAUSE_S of about 1.2s - fragments spoken within the window merge into ONE message, e.g. "My account ID is" + "ACC" + "1001"
    TM->>AC: agent.set_language then agent.next with the merged transcript
    AC-->>TM: reply text, LLM-voiced from the deterministic skeleton
    TM->>TT: config for the reply language, then text, then flush
    TT-->>TM: audio chunks, first byte target under 250 ms
    TM->>FE: forward chunks, playback starts on the first chunk
    Note over FE,TM: mic stays open throughout, the next START_SPEECH may barge in
    Note over TM,FE: when the agent reaches CLOSED or CLOSED_FAILED and the goodbye audio finishes, send closed completed - the client shows the completion banner and lets the tail drain
```

### 10.2 Conversation State Machine

![Figure 10.2 — Conversation state machine](diagrams/BRD-3.png)

*Figure 10.2 — Conversation state machine. Rendered from the mermaid source below; the source remains the editable master.*

```mermaid
stateDiagram-v2
    [*] --> GREETING
    GREETING --> COLLECT_ACCOUNT_ID: greeted
    COLLECT_ACCOUNT_ID --> CONFIRM_ACCOUNT_ID: ID extracted + normalized
    CONFIRM_ACCOUNT_ID --> COLLECT_ACCOUNT_ID: user corrects the ID
    CONFIRM_ACCOUNT_ID --> ACCOUNT_LOOKUP: user confirms
    ACCOUNT_LOOKUP --> COLLECT_IDENTITY: 200 OK (record sealed in memory)
    ACCOUNT_LOOKUP --> COLLECT_ACCOUNT_ID: 404 (lookup retry < 3)
    ACCOUNT_LOOKUP --> CLOSED_FAILED: lookup retries exhausted
    COLLECT_IDENTITY --> CONFIRM_DETAILS: name + one factor held (menu skipped if volunteered)
    CONFIRM_DETAILS --> COLLECT_IDENTITY: user corrects a detail (no attempt consumed)
    CONFIRM_DETAILS --> VERIFY: user confirms
    VERIFY --> SHOW_BALANCE: strict local match passes (secrets dropped, balance kept)
    VERIFY --> COLLECT_IDENTITY: mismatch (method fails < 3 AND total fails < 7, switch allowed)
    VERIFY --> CLOSED_FAILED: method cap (3) or global cap (7), record wiped
    SHOW_BALANCE --> COLLECT_AMOUNT: balance > 0
    SHOW_BALANCE --> RECAP: balance == 0
    COLLECT_AMOUNT --> COLLECT_AMOUNT: can't afford -> offer 5/10 installments (PD-30)
    COLLECT_AMOUNT --> COLLECT_CARD: amount valid (<= balance) OR plan chosen (first installment = amount)
    COLLECT_CARD --> PROCESS_PAYMENT: all card fields valid
    COLLECT_CARD --> COLLECT_AMOUNT: user revises amount and revision is invalid (PD-26)
    PROCESS_PAYMENT --> RECAP: success + txn ID
    PROCESS_PAYMENT --> COLLECT_CARD: user-fixable card error (retry < 3)
    PROCESS_PAYMENT --> COLLECT_AMOUNT: insufficient_balance / invalid_amount
    PROCESS_PAYMENT --> CLOSED_FAILED: payment retries exhausted
    RECAP --> CLOSED
    CLOSED --> [*]
    CLOSED_FAILED --> [*]
```

Turns that never move the state machine (structural no-ops): off-topic asides and answered digressions (PD-24), "who are you?" identity questions (PD-31), sensitive/injection probes (fixed refusal, PD-21), post-verification info requests (PD-23), a valid mid-card amount revision (acknowledged in place, PD-26), and third-party-payer statements (acknowledged once, PD-29).

The SRD carries two complementary diagrams: **1.3 Data Flow** (which data may reach which component — the two memory tiers, the compare-only channel out of the sealed record, and the egress gate) and **1.4 Agent Turn Flow** (the full decision sequence inside one `Agent.next()` call, including intercepts, verification, installments, payment recovery, and the acknowledgment/voicing/egress tail). Any non-terminal state may additionally close to CLOSED (user stop, confirmed once) or CLOSED_FAILED (retry caps, repeated transport failures).

### 10.3 Happy Path Sequence

![Figure 10.3 — Happy-path sequence](diagrams/BRD-4.png)

*Figure 10.3 — Happy-path sequence. Rendered from the mermaid source below; the source remains the editable master.*

```mermaid
sequenceDiagram
    participant U as User
    participant AG as Agent
    participant L as Lookup API
    participant P as Payment API
    U->>AG: "Hi"
    AG->>U: "Hello! I'm Mira, your payment assistant…" + ask account ID
    U->>AG: "it's ACC 1001"
    AG->>U: "I have your account ID as ACC1001, correct?"
    U->>AG: "yes"
    AG->>L: POST /api/lookup-account {account_id: ACC1001}
    L-->>AG: 200 account record
    Note over AG: Record sealed in memory, never enters the LLM
    AG->>U: Ask full name + preferred method (DOB / Aadhaar last 4 / pincode)
    U->>AG: "my name is Nithin Jain, born 14th May 1990"
    AG->>U: "Confirming: Nithin Jain, DOB 14 May 1990. Shall I verify?"
    U->>AG: "yes"
    Note over AG: Strict local comparison, secrets dropped on pass, balance kept, name declassified per PD-23
    AG->>U: Verified + balance ₹1,250.75 + ask amount
    U->>AG: "clear the full amount"
    AG->>U: Ask card details
    U->>AG: card number, expiry, CVV, name
    Note over AG: Validate Luhn, expiry, CVV locally
    AG->>P: POST /api/process-payment
    P-->>AG: 200 {success, transaction_id}
    AG->>U: Success + txn ID + recap with card as masked last4 + close
    Note over AG,U: every reply above is authored as a deterministic skeleton and LLM-voiced before send per PD-22, and the egress filter scans the final wording
```

## 11. Project Directory Structure

```
payment agent/
├── agent.py                  # Evaluator entry point: re-exports backend.agent.Agent (contract shim)
├── cli.py                    # Text REPL launcher (BR-16)
├── backend/
│   ├── agent.py              # Agent orchestrator: turn pipeline, state handlers, telemetry
│   ├── cli.py                # REPL implementation (--rules, --debug)
│   ├── core/                 # text plane (deterministic)
│   │   ├── states.py             # State enum + allowed-transition table
│   │   ├── conversation.py       # Session dataclass: two-tier memory, counters, budgets
│   │   ├── extraction.py         # NLU: LLM prompted-JSON + rule engine, intent gating (PD-25/28)
│   │   ├── prompts.py            # Extraction prompt + invented few-shots (no record data)
│   │   ├── validators.py         # Luhn, CVV, expiry, calendar dates, amounts, IDs
│   │   ├── verification.py       # Strict matching + dual-cap retry counting (pure)
│   │   ├── sealed_record.py      # Compare-only account container (PD-21 layer 2)
│   │   ├── api_client.py         # Lookup + payment wrappers, typed outcomes, recorder hook
│   │   ├── redaction.py          # Log masking + egress filter with claimed-echo allowance
│   │   ├── reply_writer.py       # LLM voicing of content skeletons (PD-22)
│   │   └── templates/            # Content-skeleton catalogs + SafeContext renderer
│   │       ├── en_IN.py
│   │       └── hi_IN.py
│   ├── chat/
│   │   └── routes.py             # /ws/chat: session wiring, TimingAPI, telemetry meta (PD-27)
│   └── voice/
│       ├── server.py             # FastAPI app: /ws/voice + /ws/chat + serves frontend/
│       ├── turn_manager.py       # VAD events, utterance merge, barge-in, completion close
│       ├── stt_stream.py         # saaras:v3 transcribe client (verified wire format)
│       ├── tts_stream.py         # bulbul:v3 client (generation-tagged chunks, cancel)
│       └── audio.py              # 16 kHz PCM16 constants
├── frontend/
│   ├── index.html · app.js · audio-worklet.js · styles.css   # voice UI
│   └── chat.html · chat.js · chat.css                        # chat UI + telemetry panel (BR-29)
├── evals/
│   ├── mock_api.py           # Faithful offline API simulator + fault injection
│   ├── personas.py           # Scripted personas (gate) + LLM personas (exploratory)
│   ├── scenarios.py          # 31 scenarios with hard/wording-tagged per-step checks
│   └── run_evals.py          # Metrics, determinism double-run, markdown/JSON report
├── tests/                    # 203 offline unit tests
│   ├── test_validators.py · test_extraction.py · test_verification.py
│   ├── test_state_machine.py · test_guardrails.py
│   └── test_api_client.py · test_reply_writer.py
├── samples/                  # Four required transcripts (generated from real runs)
├── docs/
│   ├── README.md             # Setup + run instructions
│   ├── BRD.md · SRD.md       # Business / software requirements (v3.0, as-built) with embedded diagrams
│   ├── diagrams/             # Rendered PNGs of every BRD/SRD mermaid diagram (BRD-1..4, SRD-1..2)
│   └── Agent_Engineer_-_payment_agent_assignment.pdf   # the original assignment
├── design_doc.md             # Design document (architecture, decisions, tradeoffs)
├── requirements.txt
├── .env.example              # keys + persona (AGENT_NAME) + model/behavior knobs template
└── conftest.py               # pytest wiring (pins deterministic test env)
```

## 12. Assumptions

1. A single conversation session per `Agent` instance; the assignment evaluator instantiates a fresh `Agent` per scenario, driven over text (imported from the root `agent.py` shim).
2. Network access to the provided base URL, an Anthropic (or OpenAI) key for extraction/voicing, and Sarvam AI streaming endpoints is available at runtime; without an LLM key the agent runs entirely on the deterministic rule engine and verbatim skeletons.
3. Currency is INR as shown in the sample accounts; amounts are handled to 2 decimal places and spoken accordingly.
4. The user grants browser microphone permission; capture uses browser echo cancellation and noise suppression constraints.
5. Launch reply languages are English (en-IN) and Hindi (hi-IN); other detected Sarvam-supported languages receive an en-IN fallback reply (PD-18).
6. Account records store names in Latin script; `saaras:v3` in transcribe mode returns transcripts in the spoken language, and the confirmation beats guard against transliteration slips (PD-20).
7. Automated evaluation runs pin `REPLY_STYLE=template` and the rule extractor (the harness does this itself) so byte-level repeat-run determinism holds where it is asserted; interactive use defaults to LLM voicing (PD-22).
