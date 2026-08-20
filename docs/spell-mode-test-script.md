# Spell mode — manual test dialogue (voice UI)

Wording below is the deterministic template text (`REPLY_STYLE=template`); with LLM
voicing the phrasing varies but every value, the letter read-back and the spell prompt
are the same.  "🔤 panel" = the purple *Spelling, letter by letter…* box with letter chips.

## Before you start

1. Real `SARVAM_API_KEY` in `.env` (the placeholder makes every session close with `stt_error (invalid_subscription_key)`).
2. `python scripts/spell_test_nithin.py --live` → expect `PASS` on the SPELL config (proves the realtime wire format + letter capture on clean audio).
3. `python -m backend.voice.server` → Chrome → <http://127.0.0.1:8000> → **Start conversation** → allow mic. Server log should show `STT connected (realtime)` and `STT session began (mode=transcribe lang=auto …)`.
4. Speak letters at a steady pace with **less than a second** between them. After the last letter say **"done"**, or just stay quiet ~3–4 s and it submits by itself.

---

## Scenario A — the Nithin Jain case (forced correction)

| # | You say | Expect |
|---|---|---|
| 1 | "Hi" | "Hello! I'm Mira… please share your account ID…" |
| 2 | "My account number is ACC1001" | "I have your account ID as ACC1001 — is that correct?" (spoken "A C C 1 0 0 1") |
| 3 | "Yes" | "Thanks, I found the account… full name, and one of these: date of birth, Aadhaar last 4 or pincode." |
| 4 | "My name is Nithin Jain and my date of birth is 14 May 1990" | "Let me confirm before verifying: full name *〈what it heard〉*, **spelled N I T … , J A I N**, date of birth 1990-05-14. Shall I verify with these?" — the name is read back **letter by letter**. |
| 5 | "No" *(say it even if it heard right — this is the path under test)* | "Okay, let's fix it. Please spell your full name letter by letter, with a word for each letter, like N as in Nancy. Say 'space' between the names and 'done' at the end. If a different detail was wrong, just tell me the correct one." → 🔤 panel opens ("listening for the first letter…"), status dot turns purple, button reads **Stop spelling**. Server log: `spell mode entered (field=name reason=deny stt_reconfigured=True)`. |
| 6 | "N as in Nancy, I as in India, T as in Tango, H as in Hotel, I, N — space — J as in Japan, A as in Apple, I, N — done" | Chips appear as you go: `N I T H I N` · `J A I N`. Panel closes. Caption **you: my full name is Nithin Jain**. Agent: "Let me confirm before verifying: full name Nithin Jain, spelled **N I T H I N, J A I N**, date of birth 1990-05-14…" |
| 7 | "Yes" | "You're verified — thank you! Your outstanding balance is ₹1,250.75. How much would you like to pay?…" |

Pass = step 6 caption is exactly `my full name is Nithin Jain` and step 7 verifies. Continue with amount/card if you like ("full amount", card `4532 0151 1283 0366`, CVV `123`, expiry `12/27`, name `Nithin Jain`).

## Scenario B — a name the ASR will really garble (natural correction)

Same as A but with **ACC1002** and "My name is Rajarajeswari Balasubramaniam, pincode 400002".
The read-back will almost certainly spell something wrong → say "No" → spell:
"R A J A R A J E S W A R I, space, B A L A S U B R A M A N I A M, done" (use code words for the E-set letters: "B as in Bombay, D as in Delhi, E as in Echo").
Expect `you: my full name is Rajarajeswari Balasubramaniam` → confirm → "Yes" → verified (balance ₹540.00).
Tip: this is the one to **type** if you'd rather not spell 29 letters — see Scenario G.

## Scenario C — just start spelling (no prompt, no button)

After step 3 of A, instead of saying the name, say: "N I T H I N, space, J A I N" and stop.
Expect: 🔤 panel opens by itself (reason=unprompted), chips fill, after ~3–4 s of quiet →
`you: my full name is Nithin Jain` → "Thanks, Nithin Jain. Which would you like to verify with — your date of birth, Aadhaar last 4 or pincode?"

## Scenario D — ask for it

After step 3 of A say: "Let me spell my name."
Expect: "Sure — let's take your full name letter by letter. Say each letter with a word, like N as in Nancy. Say 'space' between the first name and the surname, and say 'done' when you finish." → spell as in A6.

## Scenario E — it wasn't the name that was wrong

Reach the spell prompt (A5), then say a *normal* sentence: "My date of birth is 14th May 1990."
Expect: panel closes without any letters, the sentence goes to the agent as an ordinary correction → the confirm beat again with the same name and the DOB. (Server log: `spell mode exited`.)

## Scenario F — digits: pincode via the button

A1–A3, then "My name is Nithin Jain" → "Thanks, Nithin Jain. Which would you like to verify with…?" → "Pincode" → "Please share your pincode."
Click **Spell it out** → "Sure — say the digits one at a time, and say 'done' when you finish." (panel title *Digits, one at a time…*)
Say: "four zero zero zero zero one, done" → chips `4 0 0 0 0 1` → `you: 400001` → confirm beat → "Yes" → verified.
(Same with "date of birth": "one four zero five one nine nine zero done" → `you: my date of birth is 14-05-1990`.)

## Scenario G — typed fallback (exact input)

At any point, type in the box: `my full name is Rajarajeswari Balasubramaniam` → Enter.
Expect: if a spell session was open it closes; the text reaches the agent unchanged; confirm beat spells it back. Typing while Mira is talking interrupts her (barge-in).

## Scenario H — forgot to say "space"

A1–A5, then spell "N I T H I N J A I N done" with **no** "space".
Expect: still `you: my full name is Nithin Jain` — the earlier claim ("… Jain") supplies the word boundary.

## Scenario I — corrections while spelling

In spell mode: "N I T H I M — delete — N, space, J A I N, done" → `Nithin Jain`.
"A B C — start over — N I T H I N …" clears the chips.
"Never mind" (or click **Stop spelling**) → "Okay, no problem." → panel closes, the agent's last question still stands.

## Scenario J — Hindi caller keeps Hindi

"नमस्ते" → "मेरा अकाउंट ACC1001 है" → "हाँ" → "My name is Nitin Jain, date of birth 14 May 1990" *(any language; the reply follows the detected language)* → Hindi confirm beat with the letters → "नहीं" → the spell prompt is in **Hindi** ("… एक-एक अक्षर बोलकर बताइए, जैसे N for Nancy …") → spell in English letters → the confirm beat is still in Hindi with `Nithin Jain`.

## Scenario K — legacy STT comparison (optional)

Stop the server, set `SARVAM_STT_API=legacy`, restart, repeat A. Spell mode still opens and assembles letters, but the log says `stt_reconfigured=False` (no verbatim/en-IN/patient-endpointing profile) — the letters arrive through the normal transcript, so accuracy is what it was before. Compare against realtime on the same names.

## What to look at when something goes wrong

- Start the server with `VOICE_SPELL_DEBUG=1` while tuning: every spell-mode utterance is logged as `spell utterance: raw='…' -> letters='…' unmapped=[…]` — the fastest way to see whether a wrong letter came from the STT (raw is wrong) or the normaliser (raw is right, letters are wrong; send me the raw line).
- The grey live line under the transcript shows the **raw interim** the ASR is hearing while you spell — same diagnosis in real time.
- A duplicated turn ("my name is … my name is …") would mean an interim and a final were both taken for one utterance — fixed on 2026-08-18 (interims are captions-only now; a final supersedes them, and only a missing final promotes the last interim after `VOICE_FINAL_GRACE_S`). If you ever see it again, it's a regression: report it with the server log.
- Server log `STT: ignoring unknown event type …` = a wire-format difference on the realtime endpoint → tell me the event name (and `SARVAM_STT_API=legacy` keeps you running meanwhile).
- `spell mode entered … stt_reconfigured=False` on realtime = `configure()` wasn't honoured → check the log for a non-fatal `STT error (invalid_config)`.
- Letters keep getting cut into many utterances = speak with shorter gaps, or raise `silence_duration_ms` in `SPELL_STT_CONFIG` (900 → 1200).
