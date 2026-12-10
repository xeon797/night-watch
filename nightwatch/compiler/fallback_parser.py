"""Deterministic pattern compiler used when every model has failed (D15).

This is the last resort in the `auto` chain:

    cache -> Gemini chain -> pattern fallback -> placeholder

The rule that governs this module is *never guess*. A leaf is compiled only
when its subject matches a published keyword phrase exactly and its boundary
phrase is one of the RL §1.7 allowed ones. Anything else - an unknown
subject, an unlisted window, an ambiguous number - makes the whole rule
unparseable, and an unparseable rule becomes a never-matching placeholder
rather than a rule that might fire on the wrong transactions.

The parser is deliberately shallow: it handles the leaf shapes that cover
almost every real rule, and it says "no" everywhere else.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import Any

from nightwatch.compiler.verify import parse_outcome
from nightwatch.rules.keywords import FACT_TYPES, KEYWORD_SET

logger = logging.getLogger(__name__)


def _speaker_phrases() -> dict[str, tuple[str, ...]]:
    """The subject phrases the desk speaker uses for every keyword.

    The parser reuses the speaker's own tables so the two cannot drift
    apart: a phrase the speaker can say is a phrase the parser can read.
    The tables live in `tools/` because they belong to the desk's voice,
    not to the runtime, so they are imported lazily and by path.
    """
    import sys
    from pathlib import Path

    tools_dir = Path(__file__).resolve().parent.parent.parent / "tools"
    if str(tools_dir) not in sys.path:
        sys.path.insert(0, str(tools_dir))
    try:
        import desk_speaker
    except ImportError:  # pragma: no cover - the speaker is optional here
        return {}

    out: dict[str, list[str]] = {}
    for table in (
        desk_speaker.FEATURE_PHRASES,
        desk_speaker.EVENT_FIELD_PHRASES,
        desk_speaker.BUILTIN_PHRASES,
    ):
        for fact, phrases in table.items():
            out.setdefault(fact, []).extend(phrases)
    return {fact: tuple(phrases) for fact, phrases in out.items()}


def _spoken_enums() -> dict[str, dict[str, str]]:
    """The desk's plain words for each enum value, from the speaker."""
    import sys
    from pathlib import Path

    tools_dir = Path(__file__).resolve().parent.parent.parent / "tools"
    if str(tools_dir) not in sys.path:
        sys.path.insert(0, str(tools_dir))
    try:
        import desk_speaker
    except ImportError:  # pragma: no cover - the speaker is optional here
        return {}
    return {fact: dict(values) for fact, values in desk_speaker.ENUM_SPEECH.items()}

# ---------------------------------------------------------------------------
# The subject phrases the parser understands
# ---------------------------------------------------------------------------

#: fact name -> the phrases that may stand for it. Every phrase is matched
#: case-insensitively after whitespace is collapsed. The phrases are copied
#: from the published keyword meanings (RL §2), never invented.
SUBJECT_PHRASES: dict[str, tuple[str, ...]] = {
    # --- built-in facts (RL §1.5) -----------------------------------------
    "f.mins_since_sim_swap": (
        "the whole minutes since the latest SIM swap of the same customer",
        "the number of minutes since the customer's SIM was swapped",
        "how many minutes ago the customer's SIM was swapped",
        "the minutes since the customer's SIM swap",
        "the customer's SIM was swapped",
        "their SIM was swapped",
        "the customer's latest SIM swap was",
    ),
    "f.mins_since_device_change": (
        "the whole minutes since the latest device change of the same customer",
        "the number of minutes since the customer's device changed",
    ),
    "f.mins_since_login": (
        "the whole minutes since the latest successful login of the same customer",
        "the number of minutes since the customer last logged in",
    ),
    "f.mins_since_fail": (
        "the whole minutes since the latest failed login of the same customer",
        "the number of minutes since the customer last failed to log in",
    ),
    "f.mins_since_out": (
        "the whole minutes since the latest outgoing payment of the same account",
        "the number of minutes since the account last made an outgoing payment",
    ),
    "f.mins_since_reset": (
        "the whole minutes since the latest password reset of the same customer",
        "the number of minutes since the customer last reset the password",
    ),
    "counterparty.is_new": (
        "the counterparty is a payee this customer has never paid before",
        "it's a transfer to a payee they have never paid before",
        "it's a transfer to a payee this customer has never paid before",
        "the payee has never been paid before by this customer",
        "the counterparty is new",
        "a payee they have never paid before",
        "a payee this customer has never paid before",
        "the payee has never been paid before",
    ),
    "counterparty.confirmed_fraud": (
        "the counterparty is a confirmed fraud payee",
        "the payee is a confirmed fraud payee",
    ),
    "counterparty.first_seen_days": (
        "the whole days since the payee was first seen",
        "the number of days since the counterparty was first seen",
    ),
    "counterparty.mins_since_beneficiary_add": (
        "the whole minutes since the beneficiary was added",
        "the number of minutes since the payee was added as a beneficiary",
    ),
    "txn.hour": (
        "the hour of the day of this event",
        "the hour of this event",
    ),
    "txn.geo_is_home": (
        "the geo of this event is the customer's home geo",
        "this event is in the customer's home geo",
    ),
    "txn.amount_pct_of_monthly_avg": (
        "the amount as a percentage of the customer's average monthly outgoing amount",
    ),
    "account.balance": (
        "the available balance of the account",
        "the balance of the account",
    ),
    # --- features (RL §2) -------------------------------------------------
    "f.failed_logins_45m": (
        "the number of failed logins of the same customer in the 45 minutes before this one",
        "how many times the same customer failed to log in in the 45 minutes before this one",
        "the customer has failed to log in",
        "the customer failed to log in",
        "failed logins of the same customer in the 45 minutes before this one",
    ),
    "f.failed_logins_20m": (
        "the number of failed logins of the same customer in the 20 minutes before this one",
        "how many times the same customer failed to log in in the 20 minutes before this one",
        "failed logins of the same customer in the 20 minutes before this one",
    ),
    "f.failed_logins_30m": (
        "the number of failed logins of the same customer in the 30 minutes before this one",
        "how many times the same customer failed to log in in the 30 minutes before this one",
        "failed logins of the same customer in the 30 minutes before this one",
    ),
    "f.failed_logins_60m": (
        "the number of failed logins of the same customer in the 60 minutes before this one",
        "how many times the same customer failed to log in in the 60 minutes before this one",
        "failed logins of the same customer in the 60 minutes before this one",
    ),
    "f.failed_25m": (
        "the number of failed logins of the same customer in the 25 minutes before this one",
        "how many times the same customer failed to log in in the 25 minutes before this one",
        "failed logins of the same customer in the 25 minutes before this one",
    ),
    "f.out_count_10m": (
        ("the number of outgoing payments (transfers, MFS cash-outs, card payments or bill "
        "payments) from the same account in the 10 minutes before this one"),
        ("how many outgoing payments (transfers, MFS cash-outs, card payments or bill payments) "
        "the same account made in the 10 minutes before this one"),
        "the account has already sent",
        "the account already made",
        "this account already made",
        "this account has already sent",
        "the account made",
        ("outgoing payments (transfers, MFS cash-outs, card payments or bill payments) in the "
        "10 minutes before this one"),
    ),
    "f.out_count_15m": (
        ("the number of outgoing payments (transfers, MFS cash-outs, card payments or bill "
        "payments) from the same account in the 15 minutes before this one"),
        ("how many outgoing payments (transfers, MFS cash-outs, card payments or bill payments) "
        "the same account made in the 15 minutes before this one"),
        "the account has already sent",
        "the account already made",
        "this account already made",
        "this account has already sent",
        "the account made",
        ("outgoing payments (transfers, MFS cash-outs, card payments or bill payments) in the "
        "15 minutes before this one"),
    ),
    "f.out_count_20m": (
        ("the number of outgoing payments (transfers, MFS cash-outs, card payments or bill "
        "payments) from the same account in the 20 minutes before this one"),
        ("how many outgoing payments (transfers, MFS cash-outs, card payments or bill payments) "
        "the same account made in the 20 minutes before this one"),
        "the account has already sent",
        "the account already made",
        "this account already made",
        "this account has already sent",
        "the account made",
        ("outgoing payments (transfers, MFS cash-outs, card payments or bill payments) in the "
        "20 minutes before this one"),
    ),
    "f.out_count_25m": (
        ("the number of outgoing payments (transfers, MFS cash-outs, card payments or bill "
        "payments) from the same account in the 25 minutes before this one"),
        ("how many outgoing payments (transfers, MFS cash-outs, card payments or bill payments) "
        "the same account made in the 25 minutes before this one"),
        "the account has already sent",
        "the account already made",
        "this account already made",
        "this account has already sent",
        "the account made",
        ("outgoing payments (transfers, MFS cash-outs, card payments or bill payments) in the "
        "25 minutes before this one"),
    ),
    "f.out_count_30m": (
        ("the number of outgoing payments (transfers, MFS cash-outs, card payments or bill "
        "payments) from the same account in the 30 minutes before this one"),
        ("how many outgoing payments (transfers, MFS cash-outs, card payments or bill payments) "
        "the same account made in the 30 minutes before this one"),
        "the account has already sent",
        "the account already made",
        "this account already made",
        "this account has already sent",
        "the account made",
        ("outgoing payments (transfers, MFS cash-outs, card payments or bill payments) in the "
        "30 minutes before this one"),
    ),
    "f.out_cnt_60m": (
        ("the number of outgoing payments (transfers, MFS cash-outs, card payments or bill "
        "payments) from the same account in the 60 minutes before this one"),
        ("how many outgoing payments (transfers, MFS cash-outs, card payments or bill payments) "
        "the same account made in the 60 minutes before this one"),
        "the account has already sent",
        "the account already made",
        "this account already made",
        "this account has already sent",
        "the account made",
        ("outgoing payments (transfers, MFS cash-outs, card payments or bill payments) in the "
        "60 minutes before this one"),
    ),
    "f.out_sum_15m": (
        ("the total amount of outgoing payments (transfers, MFS cash-outs, card payments or bill "
        "payments) from the same account in the 15 minutes before this one"),
    ),
    "f.out_sum_30m": (
        ("the total amount of outgoing payments (transfers, MFS cash-outs, card payments or bill "
        "payments) from the same account in the 30 minutes before this one"),
    ),
    "f.out_sum_60m": (
        ("the total amount of outgoing payments (transfers, MFS cash-outs, card payments or bill "
        "payments) from the same account in the 60 minutes before this one"),
    ),
    "f.out_sum_90m": (
        ("the total amount of outgoing payments (transfers, MFS cash-outs, card payments or bill "
        "payments) from the same account in the 90 minutes before this one"),
    ),
    "f.out_sum_30m_inc": (
        ("the total amount of outgoing payments (transfers, MFS cash-outs, card payments or bill "
        "payments) from the same account in the 30 minutes before this one, counting this one too"),
    ),
    "f.tr_max_60m": (
        ("the largest amount among the earlier transfers of the same account in the 60 minutes "
        "before this one"),
    ),
    "f.cash_max_45m": (
        ("the largest amount among the earlier MFS cash-outs of the same account in the 45 minutes "
        "before this one"),
    ),
    "f.card_max_30m": (
        ("the largest amount among the earlier card payments of the same card in the 30 minutes "
        "before this one"),
    ),
    "f.card_max_120m": (
        (
            "the largest card payment amount of the same card in the 120 minutes before this one, "
            "counting this one too"
        ),
    ),
    "f.dev_fail_30m": (
        "the number of earlier failed logins on the same device in the 30 minutes before this one",
    ),
    "f.dev_big_60m": (
        ("the number of earlier transfers or MFS cash-outs on the same device with an amount of "
        "at least 10000 in the 60 minutes before this one"),
    ),
    "f.devices_60m": (
        "the number of different devices the same customer used in the 60 minutes before this one",
    ),
    "f.dev_people_60m": (
        "the number of different customers on the same device in the 60 minutes before this one",
    ),
    "f.payers_60m": (
        "the number of different accounts that paid this payee in the 60 minutes before this one",
    ),
    "f.senders_15m": (
        ("the number of different accounts that sent to this payee in the 15 minutes before this "
        "one"),
        ("the number of different accounts that sent money to the same payee account in the "
        "15 minutes before this one, counting this one too"),
    ),
    "f.senders_to_cp_60m": (
        "the number of different accounts that sent to this payee in the 60 minutes before this one",
    ),
    "f.cp_senders_30m": (
        ("the number of different customers that sent to this payee in the 30 minutes before this "
        "one"),
    ),
    "f.bills_20m": (
        "the number of earlier bill payments of the same account in the 20 minutes before this one",
    ),
    "f.cashouts_10m": (
        "the number of earlier MFS cash-outs of the same account in the 10 minutes before this one",
    ),
    "f.cash_count_60m": (
        "the number of earlier MFS cash-outs of the same customer in the 60 minutes before this one",
    ),
    "f.card_30m": (
        "the number of earlier card payments of the same card in the 30 minutes before this one",
    ),
    "f.card_cnt_5m": (
        "the number of earlier card payments of the same card in the 5 minutes before this one",
    ),
    "f.card_count_10m": (
        "the number of earlier card payments of the same card in the 10 minutes before this one",
    ),
    "f.card_txn_15m": (
        "the number of earlier card payments of the same card in the 15 minutes before this one",
    ),
    "f.small_card_10m": (
        ("the number of earlier card payments of the same card with an amount of at most 100 in "
        "the 10 minutes before this one"),
    ),
    "f.agents_90m": (
        ("the number of different MFS agents the same account used in the 90 minutes before this "
        "one"),
    ),
    "f.out_new_sum_90m": (
        ("the total amount of outgoing payments (transfers, MFS cash-outs, card payments or bill "
        "payments) from the same account in the 90 minutes before this one to a payee never paid "
        "before"),
    ),
    "f.cust_amt_60m": (
        ("the total amount of the earlier transfers or logins of the same customer in the 60 "
        "minutes before this one"),
    ),
    "f.last_memo": (
        "the memo of the latest earlier transfer of the same account",
    ),
    "f.last_out_memo": (
        "the memo of the latest earlier outgoing payment of the same account",
    ),
    "f.last_reset_method": (
        "the method of the latest earlier password reset of the same customer",
    ),
    "f.new_device": (
        "the new device of the latest earlier device change of the same customer",
    ),
    # --- event fields ------------------------------------------------------
    "event.amount": (
        "the amount of this event",
        "the amount",
    ),
    "event.rail": (
        "the rail of this event",
        "the rail",
    ),
    "event.geo": (
        "the geo of this event",
        "the geo",
    ),
    "event.entry_mode": (
        "the entry mode of this event",
        "the entry mode",
    ),
    "event.memo": (
        "the memo of this event",
        "the memo",
    ),
    "event.success": (
        "whether this event succeeded",
        "the login worked",
        "the success of this event",
    ),
    "event.account_id": (
        "the account of this event",
        "the customer's own account at the bank",
    ),
    "event.device_id": (
        "the device of this event",
        "the device id of this event",
    ),
    "event.customer.segment": (
        "the segment of this customer",
        "the customer segment",
    ),
    "event.customer.age_band": (
        "the age band of this customer",
        "the customer age band",
    ),
    "event.customer.home_geo": (
        "the home geo of this customer",
        "the customer home geo",
    ),
    "event.counterparty.account_id": (
        "the counterparty account of this event",
        "the payee account",
    ),
    "event.counterparty.first_seen": (
        "when the counterparty was first seen",
        "the first seen of the counterparty",
    ),
    "event.method": (
        "the method of this event",
        "the reset method",
    ),
    "event.new_device_id": (
        "the new device of this event",
    ),
    "event.agent_id": (
        "the agent of this event",
        "the MFS agent",
    ),
    "event.card_id": (
        "the card of this event",
        "the card id of this event",
    ),
}

# ---------------------------------------------------------------------------
# Boundary phrases (RL §1.7 "Boundaries") - the only allowed ones
# ---------------------------------------------------------------------------

#: operator -> the phrases that mean it. "X or more" puts the number first,
#: "at least X" puts it second. The optional currency word lets the desk say
#: "50000 Taka or more".
BOUNDARY_PATTERNS: dict[str, tuple[tuple[str, str], ...]] = {
    # (regex, group holding the number)
    "gte": (
        (r"^(?P<n>-?\d+)(?:\s+(?:taka|tk|৳))? or more$", "n"),
        (r"^at least (?P<n>-?\d+)$", "n"),
        (r"^no less than (?P<n>-?\d+)$", "n"),
    ),
    "lte": (
        (r"^(?P<n>-?\d+)(?:\s+(?:taka|tk|৳))? or less$", "n"),
        (r"^at most (?P<n>-?\d+)$", "n"),
        (r"^no more than (?P<n>-?\d+)$", "n"),
    ),
    "gt": ((r"^more than (?P<n>-?\d+)$", "n"),),
    "lt": ((r"^less than (?P<n>-?\d+)$", "n"),),
    "eq": ((r"^exactly (?P<n>-?\d+)$", "n"),),
    "neq": ((r"^not exactly (?P<n>-?\d+)$", "n"),),
}

#: "the number N" / "the string S" - the desk naming the type explicitly.
_TYPED_NUMBER_RE = re.compile(r"^the number (-?\d+)$")
_TYPED_STRING_RE = re.compile(r'^the string "(.*)"$')

#: A predicate whose boundary phrase is inside the verb phrase:
#: "has failed to log in 2 or more times", "has already sent 1 or more ...".
#: The verb part is anything; the boundary part is the phrase that carries
#: the number. Trailing text after the boundary is allowed.
_VERB_PREDICATE_RE = re.compile(
    r"^(?:has\s+(?:already\s+)?)?(?P<verb>.*?)"
    r"(?P<boundary>-?\d+\s+or\s+(?:more|less)"
    r"|at\s+(?:least|most)\s+-?\d+"
    r"|no\s+(?:less|more)\s+than\s+-?\d+"
    r"|more\s+than\s+-?\d+"
    r"|less\s+than\s+-?\d+)"
    r"(?P<tail>.*)$",
    flags=re.IGNORECASE,
)

#: The currency word the desk appends to an amount: "50000 Taka".
_CURRENCY_SUFFIX_RE = re.compile(r"\s*(?:taka|tk|৳)\s*$", flags=re.IGNORECASE)

#: A predicate with the boundary in the middle: "60 minutes ago or less".
_AGO_PREDICATE_RE = re.compile(
    r"^(?P<n>-?\d+)\s+(?:minutes?|mins?|hours?|days?)\s+ago\s+(?P<tail>or\s+\w+)$",
    flags=re.IGNORECASE,
)

#: "they have never paid before" - the payee is new to this customer.
_NEVER_PAID_RE = re.compile(
    r"^(?:that\s+|which\s+|they\s+|he\s+|she\s+)?"
    r"(?:has|have|had)\s+never\s+been\s+paid\s+before"
    r"|^(?:that\s+|which\s+|they\s+)?have\s+never\s+paid\s+before"
    r"|^has\s+never\s+been\s+paid\s+before",
    flags=re.IGNORECASE,
)

#: A boundary in the middle with the window that identifies the feature:
#: "2 or more times in the 45 minutes before this one".
_WINDOW_PREDICATE_RE = re.compile(
    r"^(?P<boundary>-?\d+\s+or\s+(?:more|less)|at\s+(?:least|most)\s+-?\d+)"
    r".*?\bin\s+the\s+(?P<window>\d+)\s+minutes?\s+before\s+this\s+(?:one|event)$",
    flags=re.IGNORECASE,
)

#: The window a feature name declares, e.g. f.out_count_10m -> 10.
_FEATURE_WINDOW_RE = re.compile(r"_(\d+)m$")

_WS_RE = re.compile(r"\s+")


#: A quoted run of text. The desk copies open text values exactly, so the
#: case inside the quotes is part of the value and must survive matching.
_QUOTED_RE = re.compile(r'"[^"]*"')


def _norm(text: str) -> str:
    """Lowercase and collapse whitespace so phrases match the desk's speech.

    Text inside double quotes is left exactly as it is: the desk copies open
    text values verbatim ("Cash" is not "cash"), so lowercasing them would
    change the value the rule compares against.
    """
    parts: list[str] = []
    last = 0
    for m in _QUOTED_RE.finditer(text):
        parts.append(_WS_RE.sub(" ", text[last : m.start()].strip().lower()))
        parts.append(m.group(0))
        last = m.end()
    parts.append(_WS_RE.sub(" ", text[last:].strip().lower()))
    return " ".join(p for p in parts if p)


def _feature_window(fact: str) -> int | None:
    """The window a feature name declares, e.g. f.out_count_10m -> 10."""
    m = _FEATURE_WINDOW_RE.search(fact)
    if m is None:
        return None
    return int(m.group(1))


_FAILED_LOGIN_WINDOW_RE = re.compile(
    r"^the number of failed logins of the same customer in the "
    r"(?P<window>\d+) minutes before this one (?P<predicate>.+)$",
    flags=re.IGNORECASE,
)


@dataclass(frozen=True, slots=True)
class ParsedLeaf:
    """One leaf the pattern parser understood."""

    fact: str
    op: str
    value: Any = None


class PatternParser:
    """Compiles rule texts whose every clause follows a known pattern."""

    def __init__(self, subjects: dict[str, tuple[str, ...]] | None = None) -> None:
        if subjects is None:
            # The speaker's own phrases first, then this module's extra
            # phrasings on top. Both are keyed by the same facts.
            raw = _speaker_phrases()
            for fact, phrases in SUBJECT_PHRASES.items():
                merged = list(raw.get(fact, ()))
                for phrase in phrases:
                    if phrase not in merged:
                        merged.append(phrase)
                raw[fact] = tuple(merged)
        else:
            raw = subjects
        # Longest phrase first: "the amount of this event" must win over "the amount".
        self._subjects: list[tuple[str, str]] = []
        for fact, phrases in raw.items():
            if fact not in KEYWORD_SET:
                raise ValueError(f"subject phrase for unknown keyword {fact!r}")
            for phrase in phrases:
                self._subjects.append((_norm(phrase), fact))
        self._subjects.sort(key=lambda pair: len(pair[0]), reverse=True)

    # -- leaf parsing ------------------------------------------------------

    def parse_leaf(self, clause: str) -> ParsedLeaf | None:
        """Parse one clause, or return None when the shape is not known."""
        text = _norm(clause)
        if not text:
            return None
        # The desk sometimes opens a clause with "if".
        text = re.sub(r"^if\s+", "", text)

        # Split the subject from the predicate: the subject is the longest
        # known phrase that the clause starts with.
        for phrase, fact in self._subjects:
            if not text.startswith(phrase):
                continue
            rest = text[len(phrase) :].strip()
            if not rest:
                # The whole clause was the subject: it stands on its own, so
                # it is a statement of fact ("a payee they have never paid
                # before" -> the counterparty is new).
                return ParsedLeaf(fact, "eq", True)
            leaf = self._parse_predicate(fact, rest)
            if leaf is not None:
                return leaf
        unsupported_window = _FAILED_LOGIN_WINDOW_RE.match(text)
        if unsupported_window is not None:
            window = int(unsupported_window.group("window"))
            fact = f"f.failed_logins_{window}m"
            if fact not in KEYWORD_SET:
                # RL §1.6 item 5 / D21: keep the spoken window exact as an
                # unknown, always-missing fact rather than choosing a nearby feature.
                unknown_fact = f"unknown.failed_logins_{window}m"
                return self._parse_predicate(
                    unknown_fact, unsupported_window.group("predicate")
                )
        return None

    def _parse_verb_predicate(self, fact: str, rest: str) -> ParsedLeaf | None:
        """Parse a predicate that carries its own boundary phrase.

        The desk says "the customer has failed to log in 2 or more times" and
        "the account has already sent 1 or more outgoing payments (...)".
        The number and the boundary live inside the verb phrase, so they are
        matched here rather than by the generic "is X" path.
        """
        m = _VERB_PREDICATE_RE.match(rest)
        if m is None:
            return None
        boundary = m.group("boundary").strip()
        for op, patterns in BOUNDARY_PATTERNS.items():
            for pattern, group in patterns:
                bm = re.match(pattern, boundary)
                if bm:
                    return ParsedLeaf(fact, op, int(bm.group(group)))
        return None

    def _parse_ago_predicate(self, fact: str, rest: str) -> ParsedLeaf | None:
        """Parse "60 minutes ago or less" - a boundary inside the phrase.

        The desk says "the customer's SIM was swapped 60 minutes ago or less",
        which puts the number and the boundary in the middle rather than at
        the end.
        """
        m = _AGO_PREDICATE_RE.match(rest)
        if m is None:
            return None
        value = int(m.group("n"))
        tail = m.group("tail").strip()
        if tail in ("or less", "or fewer"):
            return ParsedLeaf(fact, "lte", value)
        if tail in ("or more", "or greater"):
            return ParsedLeaf(fact, "gte", value)
        return None

    def _parse_window_predicate(self, fact: str, rest: str) -> ParsedLeaf | None:
        """Parse "2 or more times in the 45 minutes before this one".

        The window in the text must match the window the feature name
        declares. Without that check the parser could not tell
        `f.out_count_10m` from `f.out_count_30m`, and a rule would silently
        use the wrong window (D21: never approximate a missing window).
        """
        m = _WINDOW_PREDICATE_RE.match(rest)
        if m is None:
            return None
        declared = _feature_window(fact)
        if declared is None:
            return None
        if declared != int(m.group("window")):
            logger.info(
                "pattern parser: the text says a %s minute window but %s is %s minutes",
                m.group("window"),
                fact,
                declared,
            )
            return None
        boundary = m.group("boundary").strip()
        for op, patterns in BOUNDARY_PATTERNS.items():
            for pattern, group in patterns:
                bm = re.match(pattern, boundary)
                if bm:
                    return ParsedLeaf(fact, op, int(bm.group(group)))
        return None

    def _parse_value(self, fact: str, operand: str) -> Any:
        """Turn an operand into a value of the fact's type.

        Returns `_NO_VALUE` when the operand does not fit the type, so the
        caller can refuse the clause rather than guess.
        """
        text = operand.strip()
        if not text:
            return _NO_VALUE

        # A quoted string is a string, whatever the fact's type is.
        if len(text) >= 2 and text[0] == '"' and text[-1] == '"':
            return text[1:-1]

        # A boolean fact compares against "true" or "false", not against
        # the strings "true" and "false".
        if FACT_TYPES.get(fact) == "bool":
            if text in ("true", "yes"):
                return True
            if text in ("false", "no"):
                return False
            return _NO_VALUE

        # The desk names the type explicitly: "the number 1", "the string \"7000\"".
        m = _TYPED_NUMBER_RE.match(text)
        if m:
            return int(m.group(1))
        m = _TYPED_STRING_RE.match(text)
        if m:
            return m.group(1)

        bare = _CURRENCY_SUFFIX_RE.sub("", text).strip()
        if re.fullmatch(r"-?\d+", bare):
            return int(bare)

        # An enum value spoken in plain words.
        enum = _enum_value(fact, text)
        if enum is not None:
            return enum

        return text

    def _parse_predicate(self, fact: str, rest: str) -> ParsedLeaf | None:
        """Parse what follows the subject."""
        # "is missing or null"
        if rest in ("is missing or null", "is missing", "is null"):
            return ParsedLeaf(fact, "is_missing", None)

        # RL §1.7 list search is spoken without an "is" before "contains".
        # RL §1.4: case-insensitivity is semantic, not conditional on wording.
        contains_any = re.match(
            r"^contains any of these(?:, ignoring case)?:\s*(.*)$", rest
        )
        if contains_any is not None:
            if not contains_any.group(1).strip():
                return None
            raw_items = _split_list(contains_any.group(1))
            if any(not item for item in raw_items):
                return None
            items = [
                item[1:-1] if len(item) >= 2 and item[0] == item[-1] == '"' else item
                for item in raw_items
            ]
            return ParsedLeaf(fact, "contains_any", items)

        if rest == "contains any of an empty list of strings, which is never true":
            return ParsedLeaf(fact, "contains_any", [])

        # "is true" / "is false"
        if rest in ("is true", "is true."):
            return ParsedLeaf(fact, "eq", True)
        if rest in ("is false", "is false."):
            return ParsedLeaf(fact, "eq", False)

        # A predicate with no "is": "a payee they have never paid before".
        if _NEVER_PAID_RE.match(rest):
            return ParsedLeaf(fact, "eq", True)

        # "is not equal to X"
        m = re.match(r"^is not equal to (.+)$", rest)
        if m:
            value = self._parse_value(fact, m.group(1))
            if value is _NO_VALUE:
                return None
            return ParsedLeaf(fact, "neq", value)

        # Verb predicates that carry their own boundary phrase:
        # "has failed to log in 2 or more times",
        # "has already sent 1 or more outgoing payments (...)".
        leaf = self._parse_verb_predicate(fact, rest)
        if leaf is not None:
            return leaf

        # "60 minutes ago or less" - a boundary inside the phrase.
        leaf = self._parse_ago_predicate(fact, rest)
        if leaf is not None:
            return leaf

        # "2 or more times in the 45 minutes before this one" - a boundary in
        # the middle, followed by the window that identifies the feature.
        leaf = self._parse_window_predicate(fact, rest)
        if leaf is not None:
            return leaf

        # "is X"
        m = re.match(r"^is (.+)$", rest)
        if not m:
            return None
        operand = m.group(1).strip()

        # "is exactly X" - the desk's explicit equality marker.
        m = re.match(r"^exactly (.+)$", operand, flags=re.IGNORECASE)
        if m:
            operand = m.group(1).strip()

        # "is one of these: a, b, c"
        if operand == "one of an empty list of values, which is never true":
            return ParsedLeaf(fact, "in", [])
        m = re.match(r"^one of these:\s*(.*)$", operand)
        if m:
            items = [self._parse_value(fact, part) for part in _split_list(m.group(1))]
            if not items or any(v is _NO_VALUE for v in items):
                return None
            return ParsedLeaf(fact, "in", list(items))

        # "is none of these: a, b, c"
        m = re.match(r"^none of these:\s*(.*)$", operand)
        if m:
            items = [self._parse_value(fact, part) for part in _split_list(m.group(1))]
            if any(v is _NO_VALUE for v in items):
                return None
            return ParsedLeaf(fact, "not_in", list(items))

        # "contains any of these, ignoring case: a, b"
        m = re.match(r"^contains any of these(?:, ignoring case)?:\s*(.+)$", operand)
        if m:
            items = [part.strip().strip('"') for part in _split_list(m.group(1))]
            if not all(items):
                return None
            return ParsedLeaf(fact, "contains_any", items)

        # A boundary phrase: "50000 or more", "at least 50000", ...
        for op, patterns in BOUNDARY_PATTERNS.items():
            for pattern, group in patterns:
                m = re.match(pattern, operand)
                if m:
                    return ParsedLeaf(fact, op, int(m.group(group)))

        # "is the number 1" / "is the string \"7000\""
        m = _TYPED_NUMBER_RE.match(operand)
        if m:
            return ParsedLeaf(fact, "eq", int(m.group(1)))
        m = _TYPED_STRING_RE.match(operand)
        if m:
            return ParsedLeaf(fact, "eq", m.group(1))

        # "is 50000 Taka" - the desk names the currency after the amount.
        bare = _CURRENCY_SUFFIX_RE.sub("", operand).strip()
        if bare != operand:
            if re.fullmatch(r"-?\d+", bare):
                return ParsedLeaf(fact, "eq", int(bare))
            for op, patterns in BOUNDARY_PATTERNS.items():
                for pattern, group in patterns:
                    m = re.match(pattern, bare)
                    if m:
                        return ParsedLeaf(fact, op, int(m.group(group)))

        # "is 50000" - a bare number is an equality.
        if re.fullmatch(r"-?\d+", operand):
            return ParsedLeaf(fact, "eq", int(operand))

        # "is \"Cash\"" - a quoted string.
        if len(operand) >= 2 and operand[0] == '"' and operand[-1] == '"':
            return ParsedLeaf(fact, "eq", operand[1:-1])

        # A bare enum value (the desk names enums in plain words).
        enum = _enum_value(fact, operand)
        if enum is not None:
            return ParsedLeaf(fact, "eq", enum)

        return None

    # -- rule parsing ------------------------------------------------------

    def parse_rule(self, rule_id: str, text: str) -> dict[str, Any] | None:
        """Compile one rule text, or return None when it cannot be parsed.

        The rule is only compiled when *every* clause is understood and the
        outcome is stated unambiguously.
        """
        outcome = parse_outcome(text)
        if not outcome.complete:
            return None

        tree = self._parse_condition_tree(text)
        if tree is None:
            return None

        return {
            "id": rule_id,
            "when": tree,
            "then": {
                "decision": outcome.decision,
                "reason": outcome.reason,
                "freeze": outcome.freeze,
            },
            "stop": bool(outcome.stop),
        }

    def _parse_condition_tree(self, text: str) -> dict[str, Any] | None:
        """Build the condition tree from the desk's condition speech.

        The desk says a condition tree in four shapes, and the parser reads
        all four:

        - a leaf: "the amount of this event is 50000 or more"
        - a conjunction: "both A and B" (the "both" is optional)
        - a disjunction: "either A or B", or "any one of these: A, B, C"
        - a negation: "it is not the case that <group>"

        A group inside a group keeps its own shape: "both A and B and either
        C or D" means A AND B AND (C OR D), so the disjunction has to survive
        as a nested group. Flattening it into the conjunction would change
        the rule's meaning.
        """
        body = _condition_body(text)
        if not body:
            return None

        # "If it is not the case that ..." - the opening "if" is a filler.
        body = re.sub(r"^if\s+", "", body, flags=re.IGNORECASE)

        # "it is not the case that <group>" - the negation covers the whole
        # group it is said over.
        negated = _NOT_PREFIX_RE.match(body)
        if negated is not None:
            inner = self._parse_condition_tree(negated.group(1))
            if inner is None:
                return None
            return {"not": inner}

        # "any one of these: A, B, C" - a disjunction of three or more.
        listed = _ANY_LIST_RE.match(body)
        if listed is not None:
            children = []
            for item in _split_list(listed.group(1)):
                child = self._parse_condition_tree(item)
                if child is None:
                    logger.info("pattern parser: cannot parse list item %r", item)
                    return None
                children.append(child)
            if not children:
                return None
            return {"any": children}

        parts = _split_top_level(text)
        if not parts:
            return None

        leaves: list[dict[str, Any]] = []
        for part in parts:
            either = _split_either(part)
            if either is None:
                leaf = self.parse_leaf(part)
                if leaf is None:
                    logger.info("pattern parser: cannot parse clause %r", part)
                    return None
                leaves.append(_leaf_to_dict(leaf))
                continue

            _before, left, right = either
            left_child = self._parse_condition_tree(left)
            right_child = self._parse_condition_tree(right)
            if left_child is None or right_child is None:
                logger.info("pattern parser: cannot parse the either/or group %r", part)
                return None
            leaves.append({"any": [left_child, right_child]})

        if len(leaves) == 1:
            return {"all": leaves}
        return {"all": leaves}


class _NoValue:
    """Sentinel: the operand could not be turned into a value."""

    __slots__ = ()

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return "<no value>"


_NO_VALUE = _NoValue()


def _leaf_to_dict(leaf: ParsedLeaf) -> dict[str, Any]:
    """Turn a parsed leaf into its AST form.

    `is_missing` carries an explicit `value: None` so the node has the same
    shape as every other leaf; the engine reads the operator, not the value.
    """
    return {"fact": leaf.fact, "op": leaf.op, "value": leaf.value}


def _split_list(text: str) -> list[str]:
    """Split "a, b, c" into its parts, respecting quotes."""
    if not text.strip():
        return []
    parts: list[str] = []
    current: list[str] = []
    in_quote = False
    for ch in text:
        if ch == '"':
            in_quote = not in_quote
            current.append(ch)
            continue
        if ch == "," and not in_quote:
            parts.append("".join(current).strip())
            current = []
            continue
        current.append(ch)
    tail = "".join(current).strip()
    if tail:
        parts.append(tail)
    return parts


#: Conjunctions the desk really uses, strongest first. "on top of both of
#: those either" binds an `either ... or` group to the clauses before it.
_CONJ_SPLIT_RE = re.compile(
    r"\s*(?:,\s*)?\b(?:and also on top of (?:both of )?those|and also|and)\b\s*",
    flags=re.IGNORECASE,
)

#: Filler that carries no condition: "on top of both of those", "as well".
_FILLER_RE = re.compile(
    r"^(?:on top of both of those|on top of those|both of those|as well|also)$",
    flags=re.IGNORECASE,
)


def _split_top_level(text: str) -> list[str]:
    """Split the condition body into its top-level clauses.

    The split honours only the conjunctions the desk really uses: "and",
    "and also", "and also on top of those". The "either ... or" group is
    *not* broken up here: it stays inside one part so the caller can keep it
    as a nested `any` group.

    A clause that cannot be separated makes the whole rule unparseable, so a
    part that is still empty afterwards is a hard failure.
    """
    body = _condition_body(text)
    if not body:
        return []

    # "on top of both of those either ..." - the filler only binds the group.
    body = re.sub(
        r"\s*on top of both of those\s*", " ", body, flags=re.IGNORECASE
    )
    body = re.sub(r"\s*on top of those\s*", " ", body, flags=re.IGNORECASE)

    # "three things come together: ..." - the grouping words introduce the
    # conditions and carry none themselves.
    body = _GROUP_INTRO_RE.sub("", body).strip(" ,:\n\t")

    # "both A and B" - the conjunction marker carries no condition.
    body = _BOTH_PREFIX_RE.sub("", body)

    parts = _CONJ_SPLIT_RE.split(body)
    cleaned: list[str] = []
    for part in parts:
        part = part.strip(" ,")
        if not part or _FILLER_RE.match(part):
            continue
        # A part may still hold several conditions separated by commas:
        # "the customer's SIM was swapped 60 minutes ago or less, it's a
        # transfer to a payee they have never paid before".
        cleaned.extend(_split_commas(part))
    return cleaned


def _split_clauses(text: str) -> list[str]:
    """Split a rule text into its clauses, flattening any `either ... or`.

    This is the flat view: "both A and B and either C or D" gives four
    clauses. The condition *tree* built by `PatternParser` uses
    `_split_top_level` instead, which keeps the group nested.
    """
    parts = _split_top_level(text)
    out: list[str] = []
    for part in parts:
        either = _split_either(part)
        if either is None:
            out.append(part)
            continue
        _before, left, right = either
        out.extend(_split_top_level(left) if left.strip() else [])
        out.append(left)
        out.append(right)
    return out


def _split_commas(part: str) -> list[str]:
    """Split commas between conditions, preserving value lists (RL §1.7).

    A comma inside brackets, quotes, or a spoken value list does not separate
    conditions.
    """
    if re.search(
        r"\bcontains any of these\b|\b(?:one|none) of (?:these|an empty list)\b"
        r"|\bcounting this one too\b",
        part,
        flags=re.IGNORECASE,
    ):
        return [part.strip()]
    out: list[str] = []
    current: list[str] = []
    depth = 0
    in_quote = False
    for ch in part:
        if ch == '"':
            in_quote = not in_quote
            current.append(ch)
            continue
        if in_quote:
            current.append(ch)
            continue
        if ch in "([":
            depth += 1
            current.append(ch)
            continue
        if ch in ")]":
            depth -= 1
            current.append(ch)
            continue
        if ch == "," and depth == 0:
            out.append("".join(current).strip())
            current = []
            continue
        current.append(ch)
    out.append("".join(current).strip())
    return [piece for piece in out if piece]


#: The "or" that closes an "either ... or" group. The one that matters is the
#: first "or" that is *not* part of a boundary phrase ("50000 Taka or more",
#: "1 or more"), because those belong to the clause on their left.
_EITHER_OR_RE = re.compile(
    r"\bor\b(?!\s+(?:more|less|above|below|over|under)\b)", flags=re.IGNORECASE
)


def _split_either(body: str) -> tuple[str, str, str] | None:
    """Split the last "either X or Y" out of `body`.

    Returns `(body_before, left, right)` or None when there is no such group.
    """
    marker = None
    for m in re.finditer(r"\beither\b", body, flags=re.IGNORECASE):
        marker = m
    if marker is None:
        return None
    tail = body[marker.end() :]
    # The "or" that closes the group: the first one that is not part of a
    # boundary phrase. The right-hand side runs to the end.
    or_match = _EITHER_OR_RE.search(tail)
    if or_match is None:
        return None
    left = tail[: or_match.start()].strip(" ,")
    right = tail[or_match.end() :].strip(" ,")
    if not left or not right:
        return None
    before = body[: marker.start()].strip(" ,")
    return before, left, right


def _strip_outcome(text: str) -> str:
    """Remove the outcome clause from a rule text.

    The outcome is parsed separately by `parse_outcome`, so it must not be
    fed to the clause splitter.
    """
    body = text
    # Cut at the first outcome verb.
    m = re.search(
        r"\b(?:then\s+)?(?:approve|hold|decline)\s+it\b",
        body,
        flags=re.IGNORECASE,
    )
    if m:
        body = body[: m.start()]
    # Cut at "and freeze the account" / "freeze the account".
    body = re.sub(
        r",?\s*(?:and\s+)?freeze the account\b.*$",
        "",
        body,
        flags=re.IGNORECASE | re.DOTALL,
    )
    # Cut at the stop clause.
    body = re.sub(
        r",?\s*(?:and\s+)?(?:don't|do not)\s+check\s+any\s+further\s+rules\b.*$",
        "",
        body,
        flags=re.IGNORECASE | re.DOTALL,
    )
    body = re.sub(
        r",?\s*(?:and\s+)?keep\s+checking\s+the\s+rest\b.*$",
        "",
        body,
        flags=re.IGNORECASE | re.DOTALL,
    )
    return body.strip(" ,.\n\t")


#: The desk sometimes states the outcome first and the conditions after:
#: "Decline it as an account takeover ... when three things come together: ...".
_OUTCOME_FIRST_RE = re.compile(
    r"^.*?\b(?:approve|hold|decline)\s+it\b.*?"
    r"\bwhen\s+(?P<body>.*)$",
    flags=re.IGNORECASE | re.DOTALL,
)

#: The grouping words the desk uses to introduce a list of conditions.
_GROUP_INTRO_RE = re.compile(
    r"^(?:the\s+)?(?:three|two|four|five|\w+)\s+things?\s+come\s+together\s*:?\s*"
    r"|^when\s+"
    r"|^if\s+",
    flags=re.IGNORECASE,
)

#: "it is not the case that <group>" - the negation covers the whole group.
_NOT_PREFIX_RE = re.compile(
    r"^it\s+is\s+not\s+the\s+case\s+that\s+(?P<inner>.+)$",
    flags=re.IGNORECASE | re.DOTALL,
)

#: "any one of these: A, B, C" - a disjunction of three or more conditions.
_ANY_LIST_RE = re.compile(
    r"^any\s+one\s+of\s+these\s*:\s*(?P<items>.+)$",
    flags=re.IGNORECASE | re.DOTALL,
)

#: "both A and B" - the conjunction marker the desk puts in front.
_BOTH_PREFIX_RE = re.compile(r"^both\s+", flags=re.IGNORECASE)


def _condition_body(text: str) -> str:
    """Return just the condition part of a rule text.

    Handles both orders: "if <conditions>, <outcome>" and
    "<outcome> when <conditions>".
    """
    match = _OUTCOME_FIRST_RE.match(text.strip())
    if match is not None:
        body = match.group("body")
        # Drop the trailing stop clause, which may follow the conditions.
        body = re.sub(
            r",?\s*(?:and\s+)?(?:don't|do not)\s+check\s+any\s+further\s+rules\b.*$",
            "",
            body,
            flags=re.IGNORECASE | re.DOTALL,
        )
        body = re.sub(
            r",?\s*(?:and\s+)?keep\s+checking\s+the\s+rest\b.*$",
            "",
            body,
            flags=re.IGNORECASE | re.DOTALL,
        )
        return body.strip(" ,.\n\t")

    return _strip_outcome(text)


#: Enum values the desk speaks in plain words, per fact.
_PLAIN_ENUM: dict[str, dict[str, str]] = {
    "event.rail": {
        "rtgs": "RTGS",
        "beftn": "BEFTN",
        "npsb": "NPSB",
        "internal": "INTERNAL",
        "online": "ONLINE",
        "pos": "POS",
    },
    "event.channel": {
        "atm": "ATM",
        "pos": "POS",
        "online": "ONLINE",
        "mobile": "MOBILE",
        "branch": "BRANCH",
    },
    "event.customer.segment": {
        "student": "STUDENT",
        "salaried": "SALARIED",
        "business": "BUSINESS",
        "elderly": "ELDERLY",
        "expat family": "EXPAT_FAMILY",
        "general": "GENERAL",
    },
    "event.customer.age_band": {
        "18-25": "18-25",
        "26-35": "26-35",
        "36-45": "36-45",
        "46-59": "46-59",
        "60+": "60+",
        "aged 60 or more": "60+",
        "aged 18 to 25": "18-25",
    },
}


#: The desk's plain words for each enum value, filled in from the speaker so
#: the two cannot drift apart.
_SPOKEN_ENUMS: dict[str, dict[str, str]] = {}


def _enum_value(fact: str, operand: str) -> str | None:
    """Map a plain-word enum value onto its published code (RL §2).

    The desk's own wording comes first (the speaker's table), then this
    module's shorter table.
    """
    table = _PLAIN_ENUM.get(fact)
    if table is not None and operand in table:
        return table[operand]
    spoken = _SPOKEN_ENUMS.get(fact)
    if spoken is None:
        return None
    for code, phrase in spoken.items():
        if operand == _norm(phrase) or operand == code.lower():
            return code
    return None


def parse_rule(rule_id: str, text: str) -> dict[str, Any] | None:
    """Compile one rule text with the default pattern set."""
    return PatternParser().parse_rule(rule_id, text)


_SPOKEN_ENUMS.update(_spoken_enums())


__all__ = ["BOUNDARY_PATTERNS", "SUBJECT_PHRASES", "ParsedLeaf", "PatternParser", "parse_rule"]
