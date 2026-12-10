"""Render an AST as English the way the desk speaks (RL §1.7).

This is the inverse of the compiler. It turns a compiled rule into the kind
of free-form sentence a bank analyst would dictate, so that a gold set can be
built and the compiler can be measured against it.

The rules this renderer follows, from RL §1.7:

- Names are NEVER code names. Every keyword is spoken by its *meaning*.
- Numbers are in digits, exactly as the rule needs them.
- Open text values are in double quotes, copied exactly.
- Boundary phrases come only from the allowed list ("or more", "no more than",
  "more than", "less than", ...). Never "over", "under", "above", "below".
- "it is not the case that" is said once over the whole group it covers.
- Lists say every element, in order, with "is one of" / "is none of".
- Grouping is explicit: "both ... and", "either ... or", "all of these:",
  "any one of these:", or a spoken list ("three things: ...").
- The outcome is always said completely, once.

`tools/gold_roundtrip` asserts that the rendered text never contains a code
name, a banned word, or a spelled-out number.
"""

from __future__ import annotations

import random
from typing import Any

# ---------------------------------------------------------------------------
# Speaking templates for every keyword (RL §1.7 "How the desk speaks")
# ---------------------------------------------------------------------------

#: How to say each feature by meaning. Every entry names the event kinds, the
#: shared entity and the window - never the code name.
FEATURE_PHRASES: dict[str, list[str]] = {
    # --- failed logins -----------------------------------------------------
    "f.failed_25m": [
        "the number of failed logins of the same customer in the 25 minutes before this one",
        "how many times the same customer failed to log in in the 25 minutes before this one",
    ],
    "f.failed_logins_20m": [
        "the number of failed logins of the same customer in the 20 minutes before this one",
        "how many times the same customer failed to log in in the 20 minutes before this one",
    ],
    "f.failed_logins_30m": [
        "the number of failed logins of the same customer in the 30 minutes before this one",
        "how many times the same customer failed to log in in the 30 minutes before this one",
    ],
    "f.failed_logins_45m": [
        "the number of failed logins of the same customer in the 45 minutes before this one",
        "how many times the same customer failed to log in in the 45 minutes before this one",
    ],
    "f.failed_logins_60m": [
        "the number of failed logins of the same customer in the 60 minutes before this one",
        "how many times the same customer failed to log in in the 60 minutes before this one",
    ],
    # --- outgoing payment counts ------------------------------------------
    "f.out_count_10m": [
        ("the number of outgoing payments (transfers, MFS cash-outs, card payments or bill payments) "
        "from the same account in the 10 minutes before this one"),
        ("how many outgoing payments (transfers, MFS cash-outs, card payments or bill payments) "
        "the same account made in the 10 minutes before this one"),
    ],
    "f.out_count_15m": [
        ("the number of outgoing payments (transfers, MFS cash-outs, card payments or bill payments) "
        "from the same account in the 15 minutes before this one"),
        ("how many outgoing payments (transfers, MFS cash-outs, card payments or bill payments) "
        "the same account made in the 15 minutes before this one"),
    ],
    "f.out_count_20m": [
        ("the number of outgoing payments (transfers, MFS cash-outs, card payments or bill payments) "
        "from the same account in the 20 minutes before this one"),
        ("how many outgoing payments (transfers, MFS cash-outs, card payments or bill payments) "
        "the same account made in the 20 minutes before this one"),
    ],
    "f.out_count_25m": [
        ("the number of outgoing payments (transfers, MFS cash-outs, card payments or bill payments) "
        "from the same account in the 25 minutes before this one"),
        ("how many outgoing payments (transfers, MFS cash-outs, card payments or bill payments) "
        "the same account made in the 25 minutes before this one"),
    ],
    "f.out_count_30m": [
        ("the number of outgoing payments (transfers, MFS cash-outs, card payments or bill payments) "
        "from the same account in the 30 minutes before this one"),
        ("how many outgoing payments (transfers, MFS cash-outs, card payments or bill payments) "
        "the same account made in the 30 minutes before this one"),
    ],
    "f.out_cnt_60m": [
        ("the number of outgoing payments (transfers, MFS cash-outs, card payments or bill payments) "
        "from the same account in the 60 minutes before this one"),
        ("how many outgoing payments (transfers, MFS cash-outs, card payments or bill payments) "
        "the same account made in the 60 minutes before this one"),
    ],
    # --- outgoing payment sums --------------------------------------------
    "f.out_sum_15m": [
        ("the total amount of outgoing payments (transfers, MFS cash-outs, card payments or bill "
        "payments) from the same account in the 15 minutes before this one"),
        ("the sum of the amounts of outgoing payments (transfers, MFS cash-outs, card payments or "
        "bill payments) of the same account in the 15 minutes before this one"),
    ],
    "f.out_sum_30m": [
        ("the total amount of outgoing payments (transfers, MFS cash-outs, card payments or bill "
        "payments) from the same account in the 30 minutes before this one"),
        ("the sum of the amounts of outgoing payments (transfers, MFS cash-outs, card payments or "
        "bill payments) of the same account in the 30 minutes before this one"),
    ],
    "f.out_sum_60m": [
        ("the total amount of outgoing payments (transfers, MFS cash-outs, card payments or bill "
        "payments) from the same account in the 60 minutes before this one"),
        ("the sum of the amounts of outgoing payments (transfers, MFS cash-outs, card payments or "
        "bill payments) of the same account in the 60 minutes before this one"),
    ],
    "f.out_sum_90m": [
        ("the total amount of outgoing payments (transfers, MFS cash-outs, card payments or bill "
        "payments) from the same account in the 90 minutes before this one"),
        ("the sum of the amounts of outgoing payments (transfers, MFS cash-outs, card payments or "
        "bill payments) of the same account in the 90 minutes before this one"),
    ],
    "f.out_sum_30m_inc": [
        ("the total amount of outgoing payments (transfers, MFS cash-outs, card payments or bill "
        "payments) from the same account in the 30 minutes before this one, counting this one too"),
        ("the sum of the amounts of outgoing payments (transfers, MFS cash-outs, card payments or "
        "bill payments) of the same account in the 30 minutes before this one, counting this one too"),
    ],
    "f.out_new_sum_90m": [
        ("the total amount of outgoing payments (transfers, MFS cash-outs, card payments or bill "
        "payments) from the same account in the 90 minutes before this one to a payee never paid "
        "before"),
        ("the sum of the amounts of outgoing payments (transfers, MFS cash-outs, card payments or "
        "bill payments) of the same account in the 90 minutes before this one to a payee never "
        "paid before"),
    ],
    # --- mins since --------------------------------------------------------
    "f.mins_since_sim_swap": [
        "the whole minutes since the customer's latest SIM swap",
        "how many whole minutes ago the customer's SIM was swapped",
    ],
    "f.mins_since_login": [
        "the whole minutes since the customer's latest successful login",
        "how many whole minutes ago the customer last logged in successfully",
    ],
    "f.mins_since_fail": [
        "the whole minutes since the customer's latest failed login",
        "how many whole minutes ago the customer last failed to log in",
    ],
    "f.mins_since_out": [
        ("the whole minutes since the same account's latest outgoing payment (transfer, MFS "
        "cash-out, card payment or bill payment)"),
        ("how many whole minutes ago the same account last made an outgoing payment (transfer, MFS "
        "cash-out, card payment or bill payment)"),
    ],
    "f.mins_since_reset": [
        "the whole minutes since the customer's latest password reset",
        "how many whole minutes ago the customer's password was reset",
    ],
    "f.mins_since_device_change": [
        "the whole minutes since the customer's latest device change",
        "how many whole minutes ago the customer changed device",
    ],
    # --- latest field ------------------------------------------------------
    "f.last_memo": [
        "the memo of the same account's latest transfer",
        "the free text the customer wrote on the same account's latest transfer",
    ],
    "f.last_out_memo": [
        "the memo of the same account's latest transfer or MFS cash-out",
        "the free text the customer wrote on the same account's latest transfer or MFS cash-out",
    ],
    "f.last_reset_method": [
        "the method of the customer's latest password reset",
        "how the customer's latest password reset was done",
    ],
    "f.new_device": [
        "the new device of the customer's latest device change",
        "the device the customer moved to in their latest device change",
    ],
    # --- card payments -----------------------------------------------------
    "f.card_count_10m": [
        "the number of card payments of the same card in the 10 minutes before this one",
        "how many card payments the same card made in the 10 minutes before this one",
    ],
    "f.card_cnt_5m": [
        "the number of card payments of the same card in the 5 minutes before this one",
        "how many card payments the same card made in the 5 minutes before this one",
    ],
    "f.card_txn_15m": [
        "the number of card payments of the same card in the 15 minutes before this one",
        "how many card payments the same card made in the 15 minutes before this one",
    ],
    "f.card_30m": [
        "the number of card payments of the same card in the 30 minutes before this one",
        "how many card payments the same card made in the 30 minutes before this one",
    ],
    "f.card_max_30m": [
        "the largest card payment amount of the same card in the 30 minutes before this one",
        "the biggest amount paid with the same card in the 30 minutes before this one",
    ],
    "f.card_max_120m": [
        ("the largest card payment amount of the same card in the 120 minutes before this one, "
        "counting this one too"),
        ("the biggest amount paid with the same card in the 120 minutes before this one, counting "
        "this one too"),
    ],
    "f.small_card_10m": [
        ("the number of card payments of the same card of at most 100 Taka in the 10 minutes before "
        "this one"),
        ("how many card payments of at most 100 Taka the same card made in the 10 minutes before "
        "this one"),
    ],
    # --- MFS cash-outs -----------------------------------------------------
    "f.cashouts_10m": [
        "the number of MFS cash-outs of the same account in the 10 minutes before this one",
        "how many MFS cash-outs the same account made in the 10 minutes before this one",
    ],
    "f.cash_count_60m": [
        "the number of MFS cash-outs of the same customer in the 60 minutes before this one",
        "how many MFS cash-outs the same customer made in the 60 minutes before this one",
    ],
    "f.cash_max_45m": [
        "the largest MFS cash-out amount of the same account in the 45 minutes before this one",
        ("the biggest amount taken out through an MFS agent from the same account in the 45 "
        "minutes before this one"),
    ],
    "f.agents_90m": [
        ("the number of different MFS agents that paid out of the same account in the 90 minutes "
        "before this one, counting this one too"),
        ("how many different MFS agents cashed out of the same account in the 90 minutes before "
        "this one, counting this one too"),
    ],
    # --- transfers ---------------------------------------------------------
    "f.bills_20m": [
        "the number of bill payments of the same account in the 20 minutes before this one",
        "how many bill payments the same account made in the 20 minutes before this one",
    ],
    "f.tr_max_60m": [
        "the largest transfer amount of the same account in the 60 minutes before this one",
        "the biggest amount the same account transferred in the 60 minutes before this one",
    ],
    "f.cust_amt_60m": [
        ("the total amount of the same customer's transfers or logins in the 60 minutes before this "
        "one"),
        ("the sum of the amounts of the same customer's transfers or logins in the 60 minutes "
        "before this one"),
    ],
    "f.cp_senders_30m": [
        ("the number of different accounts that sent money to the same payee account in the 30 "
        "minutes before this one, counting this one too"),
        ("how many different accounts sent to the same payee account in the 30 minutes before this "
        "one, counting this one too"),
    ],
    "f.senders_15m": [
        ("the number of different accounts that sent money to the same payee account in the 15 "
        "minutes before this one, counting this one too"),
        ("how many different accounts sent to the same payee account in the 15 minutes before this "
        "one, counting this one too"),
    ],
    "f.senders_to_cp_60m": [
        ("the number of different accounts that sent money to the same payee account in the 60 "
        "minutes before this one, counting this one too"),
        ("how many different accounts sent to the same payee account in the 60 minutes before this "
        "one, counting this one too"),
    ],
    "f.payers_60m": [
        ("the number of different accounts that sent money to the same payee account in the 60 "
        "minutes before this one"),
        ("how many different accounts sent to the same payee account in the 60 minutes before this "
        "one"),
    ],
    # --- devices -----------------------------------------------------------
    "f.devices_60m": [
        ("the number of different devices the same customer logged in from in the 60 minutes before "
        "this one"),
        ("how many different devices the same customer used to log in in the 60 minutes before "
        "this one"),
    ],
    "f.dev_people_60m": [
        ("the number of different customers who used the same device in the 60 minutes before this "
        "one"),
        "how many different customers used the same device in the 60 minutes before this one",
    ],
    "f.dev_big_60m": [
        ("the number of transfers or MFS cash-outs of at least 10000 Taka on the same device in the "
        "60 minutes before this one"),
        ("how many transfers or MFS cash-outs of at least 10000 Taka the same device made in the 60 "
        "minutes before this one"),
    ],
    "f.dev_fail_30m": [
        "the number of failed logins on the same device in the 30 minutes before this one",
        "how many times the same device failed to log in in the 30 minutes before this one",
    ],
}

#: How to say each built-in fact.
BUILTIN_PHRASES: dict[str, list[str]] = {
    "account.balance": [
        "what the customer could still spend from their account",
        "the money the customer could still spend",
    ],
    "txn.hour": [
        "the hour a clock in Dhaka showed when the event happened",
        "the Dhaka hour of the event",
    ],
    "txn.geo_is_home": [
        "whether this event's place is exactly the customer's usual city",
        "whether the customer made this event from their usual city",
    ],
    "txn.amount_pct_of_monthly_avg": [
        "the amount as a percentage of the customer's average monthly outgoing amount",
        "how big the amount is compared with the customer's average monthly outgoing amount",
    ],
    "counterparty.is_new": [
        "whether this is a transfer to a payee this customer has never paid before",
        "whether the customer has never paid this payee before",
    ],
    "counterparty.first_seen_days": [
        "how many days ago the customer first paid this payee",
        "the days since the customer first paid this payee",
    ],
    "counterparty.confirmed_fraud": [
        "whether the bank's analysts have confirmed this payee as a fraudster",
        "whether this payee is a confirmed fraudster",
    ],
    "counterparty.mins_since_beneficiary_add": [
        "the whole minutes since this customer last added this payee as a beneficiary",
        "how many whole minutes ago this customer added this payee as a beneficiary",
    ],
}

#: How to say each event field.
EVENT_FIELD_PHRASES: dict[str, list[str]] = {
    "event.type": ["the type of this event"],
    "event.amount": ["the amount of this event"],
    "event.account_id": ["the customer's own account at the bank"],
    "event.customer.id": ["the customer"],
    "event.customer.segment": ["the customer's segment"],
    "event.customer.age_band": ["the customer's age band"],
    "event.customer.account_age_days": ["the days since the customer's account was opened"],
    "event.customer.last_active_days": ["the days since the customer was last active"],
    "event.customer.avg_monthly_out": ["the customer's average monthly outgoing amount"],
    "event.customer.home_geo": ["the customer's usual city"],
    "event.geo": ["where this event was made"],
    "event.device_id": ["the device used"],
    "event.rail": ["the transfer rail"],
    "event.memo": ["the free text the customer wrote"],
    "event.counterparty.account_id": ["the payee's account"],
    "event.counterparty.bank": ["the payee's bank"],
    "event.counterparty.name": ["the payee's name"],
    "event.counterparty.first_seen": ["the date the customer first paid this payee"],
    "event.agent_id": ["the MFS agent who paid the cash out"],
    "event.card_id": ["the card used"],
    "event.merchant.id": ["the merchant"],
    "event.merchant.category": ["what the merchant sells"],
    "event.merchant.country": ["the merchant's country"],
    "event.entry_mode": ["how the card was used"],
    "event.biller_category": ["what kind of bill this was"],
    "event.source": ["who paid the salary"],
    "event.source_country": ["where the remittance came from"],
    "event.success": ["whether the login worked"],
    "event.old_device_id": ["the device before the change"],
    "event.new_device_id": ["the device after the change"],
    "event.method": ["how the password was reset"],
    "event.beneficiary.account_id": ["the account saved as a payee"],
    "event.beneficiary.bank": ["the saved payee's bank"],
    "event.beneficiary.name": ["the saved payee's name"],
    "event.ref_seq": ["the seq of the earlier event the verdict is about"],
    "event.verdict": ["the analysts' verdict"],
}

#: Plain words for published enum values (RL §1.7 "Published enum values").
ENUM_SPEECH: dict[str, dict[str, str]] = {
    "event.customer.segment": {
        "STUDENT": "a student customer",
        "SALARIED": "a salaried customer",
        "BUSINESS": "a business customer",
        "ELDERLY": "an elderly customer",
        "EXPAT_FAMILY": "an expatriate family customer",
        "GENERAL": "a general customer",
    },
    "event.customer.age_band": {
        "18-25": "aged 18 to 25",
        "26-35": "aged 26 to 35",
        "36-45": "aged 36 to 45",
        "46-59": "aged 46 to 59",
        "60+": "aged 60 or more",
    },
    "event.rail": {
        "NPSB": "sent by NPSB",
        "BEFTN": "sent by BEFTN",
        "RTGS": "sent by RTGS",
        "INTERNAL": "sent inside this bank",
    },
    "event.entry_mode": {
        "ONLINE": "used online",
        "POS": "used at a point of sale",
    },
    "event.verdict": {
        "FRAUD": "a fraud verdict",
        "LEGIT": "a legitimate verdict",
    },
    "event.method": {
        "SMS_OTP": "reset by SMS_OTP",
        "CALL_CENTER": "reset by CALL_CENTER",
    },
}

#: How to say each outcome word.
DECISION_SPEECH: dict[str, str] = {
    "APPROVE": "approve it",
    "HOLD": "hold it for the analysts",
    "DECLINE": "decline it",
}

REASON_SPEECH: dict[str, str] = {
    "ACCOUNT_TAKEOVER": "as an account takeover",
    "MULE_ACTIVITY": "as mule activity",
    "SOCIAL_ENGINEERING_SCAM": "as a social engineering scam",
    "CARD_TESTING": "as card testing",
    "DORMANT_REACTIVATION": "as a dormant reactivation",
    "NONE": "with no fraud reason",
}

#: Words that must never appear in rendered rule text (RL §1.7).
BANNED_WORDS: frozenset[str] = frozenset({
    "over",
    "under",
    "above",
    "below",
    "up to",
    "within",
    "between",
    "around",
    "about",
    "unless",
    "stop",
    "block",
    "reject",
    "flag",
    "allow",
})

#: Boundary phrases and the operator they mean (RL §1.7 "Boundaries").
#: The phrasing differs per operator: "X or more" puts the number first,
#: "at least X" puts it second. Each entry is a template with {n} for the number.
BOUNDARY_PHRASES: dict[str, list[str]] = {
    "gte": ["{n} or more", "at least {n}", "no less than {n}"],
    "lte": ["{n} or less", "at most {n}", "no more than {n}"],
    "gt": ["more than {n}"],
    "lt": ["less than {n}"],
}


def _pick(rng: random.Random, options: list[str]) -> str:
    return rng.choice(options)


def _value_speech(fact: str, value: Any, rng: random.Random) -> str:
    """Say a comparison value the way the desk would."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if value is None:
        return "null"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, str):
        enum = ENUM_SPEECH.get(fact, {})
        if value in enum:
            return enum[value]
        return f'"{value}"'
    if isinstance(value, list):
        return ", ".join(_value_speech(fact, v, rng) for v in value)
    return str(value)


def _leaf_speech(leaf: dict[str, Any], rng: random.Random) -> str:
    """Say one leaf condition."""
    fact = leaf["fact"]
    op = leaf["op"]
    value = leaf.get("value")

    if op == "is_missing":
        subject = _subject(fact, rng)
        return f"{subject} is missing or null"

    subject = _subject(fact, rng)

    if op == "eq":
        return f"{subject} is {_value_speech(fact, value, rng)}"
    if op == "neq":
        return f"{subject} is not equal to {_value_speech(fact, value, rng)}"
    if op in ("gt", "gte", "lt", "lte"):
        phrase = _pick(rng, BOUNDARY_PHRASES[op])
        return f"{subject} is {phrase.format(n=value)}"
    if op == "in":
        if not value:
            return f"{subject} is one of an empty list of values, which is never true"
        items = ", ".join(_value_speech(fact, v, rng) for v in value)
        return f"{subject} is one of these: {items}"
    if op == "not_in":
        if not value:
            return f"{subject} is none of an empty list of values, which is always true"
        items = ", ".join(_value_speech(fact, v, rng) for v in value)
        return f"{subject} is none of these: {items}"
    if op == "contains_any":
        items = ", ".join(f'"{v}"' for v in value)
        return f"{subject} contains any of these, ignoring case: {items}"
    raise ValueError(f"unsupported operator {op!r}")


def _subject(fact: str, rng: random.Random) -> str:
    """The spoken name of a fact keyword."""
    if fact.startswith("f."):
        options = FEATURE_PHRASES.get(fact)
        if options is None:
            raise KeyError(f"no speaking phrase for feature {fact!r}")
        return _pick(rng, options)
    if fact in BUILTIN_PHRASES:
        return _pick(rng, BUILTIN_PHRASES[fact])
    if fact in EVENT_FIELD_PHRASES:
        return _pick(rng, EVENT_FIELD_PHRASES[fact])
    if fact.startswith("unknown."):
        return f"the unknown thing {fact.split('.', 1)[1].replace('_', ' ')}"
    raise KeyError(f"no speaking phrase for fact {fact!r}")


_NUMBER_WORDS = [
    "zero",
    "one",
    "two",
    "three",
    "four",
    "five",
    "six",
    "seven",
    "eight",
    "nine",
    "ten",
    "eleven",
    "twelve",
    "thirteen",
    "fourteen",
    "fifteen",
    "sixteen",
    "seventeen",
    "eighteen",
    "nineteen",
    "twenty",
]


def _condition_speech(cond: dict[str, Any], rng: random.Random) -> str:
    """Say a condition tree."""
    if "fact" in cond and "op" in cond:
        return _leaf_speech(cond, rng)

    if "all" in cond:
        children = cond["all"]
        if not children:
            return "all of an empty list of conditions are met, which is always true"
        parts = [_condition_speech(c, rng) for c in children]
        if len(parts) == 1:
            return parts[0]
        return "both " + " and ".join(parts)

    if "any" in cond:
        children = cond["any"]
        if not children:
            return "any one of an empty list of conditions, which is never true"
        parts = [_condition_speech(c, rng) for c in children]
        if len(parts) == 1:
            return parts[0]
        if len(parts) == 2:
            return "either " + parts[0] + " or " + parts[1]
        return "any one of these: " + ", ".join(parts)

    if "not" in cond:
        inner = _condition_speech(cond["not"], rng)
        return "it is not the case that " + inner

    raise ValueError(f"unsupported condition shape: {sorted(cond)}")


def _outcome_speech(then: dict[str, Any], stop: bool, rng: random.Random) -> str:
    """Say the outcome completely, once."""
    decision = then["decision"]
    reason = then["reason"]
    parts = [f"{DECISION_SPEECH[decision]} {REASON_SPEECH[reason]}"]
    if then.get("freeze"):
        parts.append("freeze the account")
    parts.append(
        "don't check any further rules" if stop else "keep checking the rest"
    )
    return ", and ".join(parts)


def speak_rule(rule: dict[str, Any], rng: random.Random) -> str:
    """Render a compiled rule as English the desk would say."""
    condition = _condition_speech(rule["when"], rng)
    outcome = _outcome_speech(rule["then"], bool(rule.get("stop", False)), rng)

    template = rng.choice(
        [
            "If {cond}, {outcome}.",
            "When {cond}, {outcome}.",
            "Whenever {cond}, {outcome}.",
            "{outcome} when {cond}.",
            "In case {cond}, {outcome}.",
        ]
    )
    return template.format(cond=condition, outcome=outcome)


def speak_ruleset(rules: list[dict[str, Any]], rng: random.Random) -> str:
    """Render several rules as one spoken text (one paragraph per rule)."""
    return " ".join(speak_rule(r, rng) for r in rules)


__all__ = [
    "BANNED_WORDS",
    "BOUNDARY_PHRASES",
    "BUILTIN_PHRASES",
    "DECISION_SPEECH",
    "ENUM_SPEECH",
    "EVENT_FIELD_PHRASES",
    "FEATURE_PHRASES",
    "REASON_SPEECH",
    "speak_rule",
    "speak_ruleset",
]
