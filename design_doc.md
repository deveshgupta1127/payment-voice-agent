# Design Document — Payment Collection AI Agent

## 1. Architecture overview

The system is split into two planes with a hard boundary between them:

```
frontend/  (browser)          backend/voice  (transport plane)         backend/core + backend/agent.py  (text plane)
┌─────────────────────┐      ┌──────────────────────────────┐         ┌──────────────────────────────────────────┐
│ mic → AudioWorklet  │ WS   │ TurnManager                  │  text   │ Agent.next(transcript) -> {"message"}    │
│ 16 kHz PCM16 frames ├─────►│  ├─ Sarvam Saaras STT (VAD,  ├────────►│  extraction (LLM or rules)               │
│ ~400 ms ring        │      │  │  auto language detect)    │         │  → deterministic validation              │
│ playback queue      │◄─────┤  └─ Sarvam Bulbul TTS        │◄────────┤  → state machine → API call              │
│ barge-in flush      │ audio│     (generation-tagged)      │  reply  │  → SafeContext templates → egress filter │
└─────────────────────┘      └──────────────────────────────┘         └──────────────────────────────────────────┘
```

**The text plane is the evaluated contract.** `agent.py` at the repository root re-exports
`backend.agent.Agent`, whose `next(user_input) -> {"message": str}` holds all state internally,
never raises, and behaves deterministically. The voice plane consumes that interface as-is
(final transcript in, reply text out), so running as a chatbot requires no changes.

**Turn pipeline (text plane).** Each turn: one LLM extraction call (or the deterministic
rule-based extractor) → every extracted field re-validated by pure functions
(`validators.py`) → global intercepts (identity-theft/injection decline, stop confirmation)
→ a state handler decides transitions → replies render from fixed localized templates →
an egress filter scans the outgoing message. The LLM never chooses states, never sees the
account record, and is never in the response path.

**State machine.** `GREETING → COLLECT_ACCOUNT_ID → CONFIRM_ACCOUNT_ID → ACCOUNT_LOOKUP →
COLLECT_IDENTITY → CONFIRM_DETAILS → VERIFY → SHOW_BALANCE → COLLECT_AMOUNT → COLLECT_CARD →
PROCESS_PAYMENT → RECAP → CLOSED / CLOSED_FAILED`, with an explicit transition table
(`states.py`). `ACCOUNT_LOOKUP / VERIFY / SHOW_BALANCE / PROCESS_PAYMENT / RECAP` are
transient — executed synchronously inside a turn. Volunteered out-of-order data is stored
and reused; steps still execute in order but never re-ask.

## 2. Key decisions and why

1. **LLM for NLU only; hand-rolled state machine.** All control flow, matching, retry
   accounting and payload construction is plain Python — inspectable and deterministic.
   No orchestration framework: the transition table is ~40 lines and is the artifact
   being graded.
2. **Hybrid extraction with a deterministic fallback.** A rule-based extractor covers all
   of the assignment's messy-input examples (spelled-out digits, "acc 1001",
   "14th May 1990", "call me Raja but my full name is…", "clear the full amount", Hindi
   digit words). With an API key, one fast LLM call (prompted JSON, prefill-locked,
   tight timeout) handles the long tail and the rules backfill/override it for guard
   intents; on LLM failure or slowness the turn degrades gracefully instead of crashing.
   (Constrained-decoding structured outputs were measured at 45–60 s per call on this
   account's grammar service and dropped in favor of prompted JSON — safe because every
   extracted value is re-validated deterministically before use.)
3. **Lookup-first verification with a sealed record.** The lookup runs once, immediately
   after the account ID is confirmed (a wrong ID surfaces instantly). The record lives in
   a `SealedAccountRecord`: masked `repr`, unpicklable, secrets reachable **only** through
   boolean `matches_*` comparisons. On verification success the secrets are dropped
   (only `account_id` + `balance` survive); on lockout or close the record is wiped.
4. **Anti-leak guardrails are structural, not model judgment** (four independent layers):
   context isolation (record never serialized into any prompt), the sealed container,
   a template whitelist (the renderer accepts only a `SafeContext` of pre-formatted safe
   strings; the templates package has no import path to the record), and an egress filter
   that scans every outgoing message for the stored DOB (any common rendering), Aadhaar
   tail, pincode, or a full PAN and replaces the reply if one appears.
5. **Confirmation beats before spending anything.** The account ID is echoed back before
   the lookup; claimed name + factor are echoed back before comparison. Corrections are
   free (never consume verification attempts); a soft guard restarts collection after
   3 consecutive corrections. This is also the primary defense against ASR
   mis-transcription burning attempts in voice mode.
6. **Dual-cap retry policy.** 3 failed attempts per method AND 7 total across methods;
   method switching (including back) is allowed until a cap trips. Failure messages are
   generic — they never disclose which element mismatched (anti-oracle).
7. **Two-layer replies: deterministic content, LLM voice.** For every turn the state
   machine renders a *content skeleton* from fixed localized catalogs (en-IN and hi-IN) —
   the exact facts, amounts, IDs and "what's needed next". By default an LLM then voices
   that skeleton naturally in the user's language (temperature-less, instructed to keep
   every value verbatim and add nothing); the skeleton itself is the automatic fallback
   on any LLM failure, and `REPLY_STYLE=template` disables the rewrite entirely for
   byte-identical repeat runs. The rewrite prompt receives only whitelisted safe values
   (never the sealed record), and its output still passes the egress filter. Reply
   language follows the latest utterance's detected language.
8. **Voice is a wrapper.** One full-duplex WebSocket; the client streams continuously from
   a ~400 ms ring prebuffer so the first syllable survives; `START_SPEECH` during playback
   triggers barge-in (client `interrupt`, chunk-generation tagging drops stale audio,
   in-flight synthesis cancelled), with a ~250 ms protected window against echo-triggered
   false interrupts. Only final transcripts reach the agent. Per-stage latency timings are
   logged content-free.
9. **No database, `requests` + `pydantic` only.** All state must live inside the `Agent`
   instance between calls (interface requirement), and card data must not outlive the
   payment flow — persistence would be a liability, not a feature.
10. **Spell mode lives entirely in the voice plane.** Names must match the record exactly
   and general ASR is unreliable on isolated letters (the E-set B/D/P/T/V, Nithin/Nitin),
   so the voice layer owns a letter-capture path: it reads the claimed name back letter by
   letter at the confirm beat, opens spell mode on rejection / request / button /
   unprompted spelling, reconfigures the STT mid-stream (`saaras:v3-realtime`
   `config.update`: `verbatim`, `en-IN`, 900 ms endpointing, code-word prompt), folds
   utterances with a deterministic normaliser that trusts code words over bare letters,
   and submits ONE synthesized text turn (`my full name is Nithin Jain`) that the unchanged
   core already parses — so the evaluated contract, the state machine and the guardrails
   are untouched, and a misheard name costs zero verification attempts. Deliberately not
   done: fuzzy-snapping the transcript to the sealed record (FR-23 + oracle risk), an LLM
   in the per-letter loop (300–800 ms for nothing the normaliser can't do), and a
   self-hosted constrained decoder (out of scope per BRD; the natural next step if
   measured residual error warrants it).

## 3. Resolved ambiguities (assumptions)

| Topic | Decision |
|---|---|
| Name matching | Whitespace-collapsed, **case-sensitive** exact match; casing is identity data |
| Nicknames | An explicit "full name is X" wins over "call me Y" |
| Retry limits | Verification 3/method + 7 global; lookup 3; payment 3 user-fixable declines; 3 consecutive transport failures |
| Zero balance | Inform and close; card details are never collected (data minimization) |
| "Full amount" | Resolves to the exact looked-up balance (2 dp) |
| Cardholder name | Accepted as-is; third-party payers allowed (API behavior) |
| Restart after lockout | Not allowed within the session |
| Numeric dates | Day-first (Indian convention, matches the assignment's `14-05-1990`); swapped only when day-first is impossible |
| Leap years | `1988-02-29` verifies exactly; `1988-02-28` is a normal mismatch (consumes an attempt); an impossible date (`1989-02-29`) is re-asked at **zero** attempt cost — you can't compare a date that doesn't exist |
| Two-digit years | DOB → 19xx/20xx, whichever makes the age plausible (18–100), else ask; expiry → 20xx |
| Echo policy | Only values the user themselves said this session may be echoed (confirmation beats); stored values that the user did not provide are never emitted — this is also how the egress filter defines a leak |
| Multi-factor claims | Verification passes if the name and **any** claimed factor match; a failure is charged as one attempt against the chosen/primary factor |
| Card data retention | PAN/CVV wiped immediately on success and on any terminal close; across a *user-fixable* decline only the offending field is cleared and re-collected, so retrying doesn't force re-entering everything (interpretation of FR-31 vs FR-32 recorded here deliberately) |
| Injection / on-file probes | Fixed decline template; the turn changes no state, consumes no attempts, and nothing inside such a message is absorbed as claimed data |
| Third-party payers | "Paying for my father" is acknowledged once and never gates anything: the *account holder's* identity is verified exactly as strictly, and the card may be in the payer's name (the API accepts cardholder name as-is) |
| Installments | The API has no plan concept and doesn't persist balances, so a 5/10 split can only mean *charge the first installment now* and state the schedule; the recap says exactly that (plan, paid today, remaining) so nothing is over-promised; offered only post-verification, and any smaller one-time amount is always an alternative |

## 4. Tradeoffs accepted

- **Two confirmation beats cost turns** but make extraction/ASR slips free instead of
  costing verification attempts — the right trade for an automated evaluator and voice.
- **The rule extractor is conservative**: unusual phrasings fall back to a re-ask rather
  than a guess. The LLM path recovers most of that; correctness beats fluency here.
- **Egress filter is deliberately blunt** — a triggered filter replaces the whole reply
  with a generic line. Awkward prose in exchange for a structural no-leak guarantee.
- **Barge-in cancels TTS by closing the socket** (reconnect on next reply): a hard
  guarantee that synthesis stops, at the price of a reconnect (~100–200 ms) per barge-in.
- **Determinism scope**: decisions, state transitions, verification outcomes and tool
  calls are always deterministic. Reply *wording* is LLM-composed by default and varies
  between runs — a deliberate trade of byte-level repeatability for naturalness;
  `REPLY_STYLE=template` (plus the rule extractor) restores fully byte-identical
  conversations when exact-repeat behavior is needed (e.g., automated evaluation).

## 5. What I would improve with more time

1. **CI wiring** — the unit suite (200 tests) and the scenario gate (31 scenarios,
   determinism double-runs, zero-leak / zero-unverified-payment assertions) exist and
   run locally (`pytest`, `python -m evals.run_evals`); the next step is running both
   on every push, plus a scheduled `--llm` sweep to catch model-behavior drift.
2. **Voice hardening** — WebRTC/telephony leg for real call traffic, TTS phrase caching
   for the fixed templates, jitter-buffer tuning, resumable sessions across reconnects.
3. **More languages** — the template catalogs are drop-in; adding ta-IN/te-IN/bn-IN is
   content work, not code work.
4. **Card handling** — tokenization vault instead of holding the PAN in memory during the
   payment sub-flow; PCI-scope isolation of the payment call into its own process.
5. **Observability** — structured, redacted event logs with per-turn timing dashboards
   (the voice layer already logs content-free stage timings).
