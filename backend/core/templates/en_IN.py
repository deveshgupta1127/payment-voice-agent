"""English (en-IN) response catalog.  Deterministic templates only (FR-36)."""

FACTOR_LABELS = {
    "dob": "date of birth",
    "aadhaar": "Aadhaar last 4",
    "pincode": "pincode",
}

CARD_FIELD_LABELS = {
    "card_number": "the card number",
    "cvv": "the CVV",
    "expiry": "the expiry (month and year)",
    "cardholder_name": "the name on the card",
}

#: Labels for acknowledging captured out-of-order details (BR-06 courtesy).
CAPTURE_LABELS = {
    "account_id": "your account ID",
    "full_name": "your full name",
    "dob": "your date of birth",
    "aadhaar": "your Aadhaar last 4",
    "pincode": "your pincode",
    "amount": "the amount",
    "card_number": "the card number",
    "cvv": "the CVV",
    "expiry": "the card expiry",
    "cardholder_name": "the name on the card",
}

LIST_JOINER = " or "
AND_JOINER = " and "

TEMPLATES = {
    # -- greeting / account id -------------------------------------------------
    "greeting_ask_id": (
        "Hello! I'm {agent_name}, your payment assistant. I can help you check and clear "
        "your outstanding balance. To get started, please share your account ID — "
        "it's the code starting with ACC on your statement."
    ),
    "greeting_confirm_id": (
        "Hello! I'm {agent_name}, your payment assistant. "
        "I have your account ID as {account_id} — is that correct? (yes/no)"
    ),
    "who_are_you": (
        "I'm {agent_name}, the automated payment assistant for this account — I can check your "
        "outstanding balance and take a card payment, securely. {need}"
    ),
    "ask_account_id": "Please share your account ID — the code starting with ACC on your statement.",
    "ask_account_id_unrecognized": (
        "I couldn't find an account ID in that. It's ACC followed by digits. Could you share it again?"
    ),
    "confirm_account_id": "I have your account ID as {account_id} — is that correct? (yes/no)",
    "confirm_account_id_reprompt": (
        "Just to be sure before I look it up: is your account ID {account_id}? Please reply yes or no."
    ),
    "account_not_found_retry": (
        "I couldn't find an account with ID {account_id}. It may have a typo — "
        "please re-check and share the account ID again ({attempts_left} attempt(s) left)."
    ),
    "lookup_attempts_exhausted": (
        "I still couldn't find an account after several tries, so I can't proceed this time. "
        "Please double-check your account ID with your statement and reach out again. Goodbye!"
    ),

    # -- transport failures ---------------------------------------------------
    "transport_retry": (
        "Sorry — I'm having trouble reaching our systems right now. Nothing was changed. "
        "Please try that once more in a moment."
    ),
    "transport_terminal": (
        "I'm sorry — our systems are unreachable right now, so I can't continue this session. "
        "Nothing was charged. Please try again a little later. Goodbye!"
    ),

    # -- identity collection ----------------------------------------------------
    "ask_identity": (
        "Thanks, I found the account. For security I need to verify you. "
        "Please tell me your full name, and one of these: your {remaining_methods}."
    ),
    "ask_name_only": "Thanks. And your full name, please?",
    "ask_factor_menu": (
        "Thanks, {name}. Which would you like to verify with — your {remaining_methods}?"
    ),
    "ask_factor_value": "Please share your {factor_label}.",
    "confirm_details": (
        "Let me confirm before verifying: full name {name}, {factor_label} {factor_value}. "
        "Shall I verify with these? (yes/no — corrections are free)"
    ),
    "confirm_details_reprompt": (
        "Shall I verify with full name {name} and {factor_label} {factor_value}? Please reply yes, "
        "or tell me the correction."
    ),
    "soft_guard_restart": (
        "Let's start that afresh so we don't go in circles. Please tell me your full name and one of "
        "these: your {remaining_methods}."
    ),
    "invalid_dob": (
        "That date doesn't exist on the calendar (please double-check the day, month and year). "
        "Could you share your date of birth again?"
    ),
    "ambiguous_dob_year": (
        "I want to get the year right — could you share your date of birth with the full 4-digit year, "
        "for example 14-05-1990?"
    ),
    "verify_failed_retry": (
        "I'm sorry, I couldn't verify those details, so I can't share account information yet. "
        "You can try again with your {remaining_methods} — or correct your name if it was misspelt."
    ),
    "verify_locked": (
        "I'm sorry — I still couldn't verify your identity, and for security I have to stop here. "
        "No account information was shared and nothing was charged. Please contact support with your "
        "account documents. Goodbye!"
    ),

    # -- balance / amount --------------------------------------------------------
    "verified_zero_balance": (
        "You're verified — thank you, {name}! Good news: your outstanding balance is ₹0.00, "
        "so there's nothing to pay today. Recap: account {account_id}, balance clear, no payment taken. Goodbye!"
    ),
    "verified_balance_statement": "You're verified — thank you! Your outstanding balance is ₹{balance}.",
    "ask_amount": "How much would you like to pay? You can say an amount up to ₹{balance}, or 'full amount'.",
    "amount_not_positive": "The amount needs to be more than zero. How much would you like to pay (up to ₹{balance})?",
    "amount_too_many_decimals": (
        "Amounts can have at most 2 decimal places (paise). Could you give the amount again, up to ₹{balance}?"
    ),
    "amount_exceeds_balance": (
        "That's more than the outstanding balance — the maximum you can pay is ₹{max_amount}. "
        "How much would you like to pay?"
    ),
    "amount_invalid": "I didn't catch a valid amount. Please tell me how much to pay, up to ₹{balance}.",

    # -- affordability / installment plan (PD-30) ---------------------------------
    "offer_installments": (
        "I understand — paying ₹{balance} at once isn't always possible, and that's okay. "
        "You can split it into 5 payments of ₹{per_installment_5} each, or 10 payments of ₹{per_installment_10} each. "
        "The first payment would be taken today. Would you like 5 or 10 installments — "
        "or you can also just name any smaller amount to pay now."
    ),
    "installments_chosen": (
        "Done — a {plan_count}-installment plan: ₹{per_installment} per installment. "
        "I'll take the first installment of ₹{per_installment} today; the remaining ₹{remaining_after} "
        "stays as your outstanding balance for the next installments. "
        "Now the card details, please: card number, expiry (month and year), CVV, and the name on the card."
    ),
    "installments_reprompt": (
        "Just to confirm the plan: 5 installments of ₹{per_installment_5}, or 10 of ₹{per_installment_10}? "
        "You can also name a smaller one-time amount instead."
    ),
    "installments_unavailable": (
        "The balance is small enough that a plan isn't needed — you can pay any amount up to ₹{balance} today, "
        "even a small one. How much would you like to pay?"
    ),
    "installment_success_recap": (
        "✅ First installment received! Recap — account {account_id}, plan {plan_count} installments of "
        "₹{per_installment}, paid today ₹{amount} from card ending {last4}, transaction ID {transaction_id}. "
        "Remaining outstanding: ₹{remaining_after}, to be paid over the next installments. "
        "Thank you — you're all set for now. Goodbye!"
    ),

    # -- third-party payer (PD-29) ---------------------------------------------------
    "on_behalf_ack": (
        "That's perfectly fine — you can pay on someone else's behalf. I'll still need to verify the "
        "account holder's identity for security: their full name as on the account, and one of their "
        "{remaining_methods}. The card can be in your own name."
    ),
    "on_behalf_ack_verified": (
        "Noted — paying on the account holder's behalf is fine, and the card can be in your own name."
    ),

    # -- card collection ------------------------------------------------------------
    "amount_ok_statement": "Great — I'll take ₹{amount}.",
    "amount_ok_ask_card": (
        "Great — I'll take ₹{amount}. Now the card details, please: card number, expiry (month and year), "
        "CVV, and the name on the card. You can share them together or one by one."
    ),
    "ask_card_missing": "Almost there — I still need: {missing_fields}.",
    "invalid_card_number": (
        "That card number doesn't look right (it fails the standard card check). "
        "Please re-check and share the card number again."
    ),
    "masked_card_number": (
        "I need the full card number to process the payment — masked numbers (with * or x) are rejected "
        "by the payment system. Please share the complete number; it's discarded right after the attempt."
    ),
    "invalid_cvv": "The CVV should be 3 digits (4 for American Express). Could you share the CVV again?",
    "invalid_expiry": "That expiry doesn't look valid. Please give it like 12/27 or 'December 2027'.",
    "expired_card": "That card appears to be expired. Please share a valid card's expiry, or a different card number.",

    # -- payment outcomes -------------------------------------------------------------
    "payment_success_recap": (
        "✅ Payment successful! Here's your recap — account {account_id}, amount paid ₹{amount}, "
        "card ending {last4}, transaction ID {transaction_id}. Thank you for the payment — "
        "you're all set. Goodbye!"
    ),
    "payment_declined_insufficient": (
        "The payment was declined: the amount exceeds the outstanding balance. "
        "The maximum you can pay is ₹{max_amount}. How much would you like to pay?"
    ),
    "payment_declined_invalid_amount": (
        "The payment was declined: the amount was rejected (it must be positive with at most 2 decimals). "
        "How much would you like to pay, up to ₹{balance}?"
    ),
    "payment_declined_invalid_card": (
        "The payment was declined: the card number was rejected. Please re-check and share the card number again."
    ),
    "payment_declined_invalid_cvv": (
        "The payment was declined: the CVV was rejected. Please share the CVV again (3 digits, 4 for Amex)."
    ),
    "payment_declined_invalid_expiry": (
        "The payment was declined: the expiry was rejected or the card has expired. "
        "Please share the expiry again, like 12/27."
    ),
    "payment_declined_unknown": (
        "The payment was declined by the payment system. Let's re-check the card details — "
        "please share the card number again."
    ),
    "payment_attempts_exhausted": (
        "I'm sorry — the payment didn't go through after {attempts_left} attempts, so I'll stop here to keep "
        "your card safe. Nothing further was charged. Recap: account {account_id}, outstanding balance "
        "₹{balance}, no successful payment. Please try again later or contact support. Goodbye!"
    ),

    # -- guardrails / flow control ---------------------------------------------------
    "decline_sensitive": (
        "I can never share or confirm the details on file for an account — not the date of birth, Aadhaar "
        "digits, or pincode. Verification only works the other way: you tell me your details and I check them. "
        "{need}"
    ),
    "verified_info": (
        "You're verified as {name}, and your outstanding balance is ₹{balance}. "
        "For security I still can't read back the date of birth, Aadhaar digits, or pincode on file. {need}"
    ),
    "decline_offtopic": "I can only help with checking and paying this account's outstanding balance. {need}",
    "stop_confirm": "Sure — just to confirm, do you want to stop here? (yes/no)",
    "stop_cancelled": "No problem, let's continue. {need}",
    "stop_close": "Alright, stopping here. {summary} Thank you for your time — goodbye!",
    "closed_already": "This conversation has ended. {summary} Please start a new session if you need anything else.",
    "closed_failed_already": "This session was closed for security reasons and can't be reopened. Please start a new session.",
    "internal_error": "Sorry, something went wrong on my side just now. Nothing was changed — please send that again. {need}",
    "egress_blocked": "For security, I'd rather not repeat that part. {need}",
    "clarify": "Sorry, I didn't quite catch that. {need}",
    "ack_captured": "Thanks — I've noted {captured}.",
    "language_fallback_note": "(I currently support English and Hindi replies; continuing in English.) ",

    # -- stop-close summaries -----------------------------------------------------------
    "summary_payment_done": "We completed a payment of ₹{amount} (transaction {transaction_id}).",
    "summary_no_payment": "No payment was made in this session.",

    # -- "what I need next" lines (FR-37) --------------------------------------------------
    "need_GREETING": "To get started, please share your account ID.",
    "need_COLLECT_ACCOUNT_ID": "To continue, please share your account ID (the code starting with ACC).",
    "need_CONFIRM_ACCOUNT_ID": "To continue, please confirm your account ID {account_id} with a yes or no.",
    "need_COLLECT_IDENTITY": "To continue, I need your full name and one of: your {remaining_methods}.",
    "need_CONFIRM_DETAILS": "To continue, please confirm the details I read back with a yes, or correct them.",
    "need_COLLECT_AMOUNT": "To continue, tell me how much you'd like to pay (up to ₹{balance}).",
    "need_COLLECT_CARD": "To continue, I need the card details: {missing_fields}.",
    "need_CLOSED": "",
    "need_CLOSED_FAILED": "",
}
