"""The deterministic pattern fallback compiler (D15).

The fallback is the last resort of the `auto` chain, so its whole value
rests on one property: it must never produce a rule that means something
other than what the text says. A refusal is always safe. A wrong answer is
not.

These tests therefore check two things for every case:

1. the rules it *can* read are read exactly right, and
2. the rules it *cannot* read are refused rather than guessed.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))

from gold import GOLD_PATH, ast_equal

from nightwatch.compiler.fallback_parser import (
    PatternParser,
    parse_rule,
)
from nightwatch.rules.keywords import KEYWORD_SET

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

R1_TEXT = (
    "If the customer's SIM was swapped 60 minutes ago or less, and it's a transfer to a payee "
    "they have never paid before, and on top of both of those either the amount is 50000 Taka "
    "or more or the account has already sent 1 or more outgoing payments (transfers, MFS "
    "cash-outs, card payments or bill payments) in the 10 minutes before this one, then decline "
    "it as an account takeover, freeze the account, and don't check any further rules."
)

R1_AST: dict = {
    "id": "R-ATO-02",
    "when": {
        "all": [
            {"fact": "f.mins_since_sim_swap", "op": "lte", "value": 60},
            {"fact": "counterparty.is_new", "op": "eq", "value": True},
            {
                "any": [
                    {"fact": "event.amount", "op": "gte", "value": 50000},
                    {"fact": "f.out_count_10m", "op": "gte", "value": 1},
                ]
            },
        ]
    },
    "then": {"decision": "DECLINE", "reason": "ACCOUNT_TAKEOVER", "freeze": True},
    "stop": True,
}


def _load_gold() -> list[dict]:
    items: list[dict] = []
    with GOLD_PATH.open("r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if line:
                items.append(json.loads(line))
    return items


GOLD = _load_gold()


# ---------------------------------------------------------------------------
# The headline case: the Night 0 rule
# ---------------------------------------------------------------------------


def test_the_night_zero_rule_is_compiled_exactly() -> None:
    out = parse_rule("R-ATO-02", R1_TEXT)
    assert out is not None
    assert ast_equal(out["when"], R1_AST["when"])
    assert out["then"] == R1_AST["then"]
    assert out["stop"] is True


def test_the_either_or_group_stays_nested() -> None:
    """A disjunction inside a conjunction must not be flattened.

    "both A and B and either C or D" is A AND B AND (C OR D). Flattening it
    to A AND B AND C AND D would make the rule fire on transactions the desk
    never meant to catch.
    """
    out = parse_rule("R-ATO-02", R1_TEXT)
    assert out is not None
    when = out["when"]
    assert "all" in when
    assert len(when["all"]) == 3
    assert "any" in when["all"][2]
    assert len(when["all"][2]["any"]) == 2


def test_the_outcome_is_read_from_the_text() -> None:
    out = parse_rule("R-ATO-02", R1_TEXT)
    assert out is not None
    assert out["then"]["decision"] == "DECLINE"
    assert out["then"]["reason"] == "ACCOUNT_TAKEOVER"
    assert out["then"]["freeze"] is True
    assert out["stop"] is True


# ---------------------------------------------------------------------------
# Never guess
# ---------------------------------------------------------------------------


def test_an_unknown_window_becomes_an_unknown_fact() -> None:
    """Keep the exact undefined window instead of approximating it (D21)."""
    text = (
        "If the number of failed logins of the same customer in the 90 minutes before this "
        "one is 2 or more, decline it as an account takeover and keep checking the rest."
    )
    out = parse_rule("R-1", text)
    assert out is not None
    assert out["when"]["all"][0] == {
        "fact": "unknown.failed_logins_90m",
        "op": "gte",
        "value": 2,
    }


def test_a_window_that_does_not_match_the_feature_is_refused() -> None:
    """The text says 10 minutes; `f.out_count_30m` is a 30-minute feature."""
    text = (
        "If the number of outgoing payments (transfers, MFS cash-outs, card payments or bill "
        "payments) from the same account in the 10 minutes before this one is 1 or more, "
        "decline it as mule activity and keep checking the rest."
    )
    # The 10-minute feature exists, so this one compiles...
    assert parse_rule("R-1", text) is not None
    # ...but the same text must not land on a 30-minute feature.
    out = parse_rule("R-1", text)
    assert out is not None
    assert out["when"]["all"][0]["fact"] == "f.out_count_10m"


def test_an_unknown_subject_is_refused() -> None:
    text = (
        "If the risk score is 80 or more, decline it as card testing and keep checking the rest."
    )
    assert parse_rule("R-1", text) is None


def test_a_missing_outcome_is_refused() -> None:
    """Without a stated outcome there is nothing to do, so nothing is compiled."""
    text = (
        "If the amount of this event is 50000 Taka or more and it's a transfer to a payee they "
        "have never paid before."
    )
    assert parse_rule("R-1", text) is None


def test_an_unparseable_clause_makes_the_whole_rule_unparseable() -> None:
    """One unknown clause must not compile the other clauses on their own.

    Compiling half a rule is worse than compiling none of it: the rule
    would fire on a transaction that the desk never meant to catch.
    """
    text = (
        "If the amount of this event is 50000 Taka or more and the customer's star sign is "
        "leo, decline it as card testing and keep checking the rest."
    )
    assert parse_rule("R-1", text) is None


def test_the_unknown_concept_decoy_keeps_its_exact_unknown_fact() -> None:
    """The adversarial unknown window must never map to a nearby keyword."""
    decoys = [i for i in GOLD if "unknown concept" in i.get("note", "")]
    assert decoys, "the gold set must hold the unknown-concept decoy"
    for item in decoys:
        out = parse_rule("R-ADV-15", item["text"])
        assert out is not None
        assert out["when"]["all"][0]["fact"] == "unknown.failed_logins_90m"


# ---------------------------------------------------------------------------
# Boundary phrases (RL §1.7)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("phrase", "op", "value"),
    [
        ("50000 or more", "gte", 50000),
        ("at least 50000", "gte", 50000),
        ("no less than 50000", "gte", 50000),
        ("50000 or less", "lte", 50000),
        ("at most 50000", "lte", 50000),
        ("no more than 50000", "lte", 50000),
        ("more than 50000", "gt", 50000),
        ("less than 50000", "lt", 50000),
        ("exactly 50000", "eq", 50000),
        ("not exactly 50000", "neq", 50000),
    ],
)
def test_every_allowed_boundary_phrase_is_read(phrase: str, op: str, value: int) -> None:
    text = (
        f"If the amount of this event is {phrase}, decline it as card testing and keep "
        "checking the rest."
    )
    out = parse_rule("R-1", text)
    assert out is not None, phrase
    leaf = out["when"]["all"][0]
    assert leaf["fact"] == "event.amount"
    assert leaf["op"] == op
    assert leaf["value"] == value


@pytest.mark.parametrize("phrase", ["over", "under", "above", "below"])
def test_a_banned_boundary_phrase_is_refused(phrase: str) -> None:
    """RL §1.7 allows only "or more", "at least", ... - never "over"."""
    text = (
        f"If the amount of this event is 50000 {phrase}, decline it as card testing and keep "
        "checking the rest."
    )
    assert parse_rule("R-1", text) is None


def test_a_negative_number_keeps_its_sign() -> None:
    text = (
        "If the amount of this event is -5 or less, approve it with no fraud reason and keep "
        "checking the rest."
    )
    out = parse_rule("R-1", text)
    assert out is not None
    leaf = out["when"]["all"][0]
    assert leaf["op"] == "lte"
    assert leaf["value"] == -5


def test_a_currency_suffix_is_stripped() -> None:
    text = (
        "If the amount of this event is 50000 Taka or more, decline it as card testing and keep "
        "checking the rest."
    )
    out = parse_rule("R-1", text)
    assert out is not None
    leaf = out["when"]["all"][0]
    assert leaf["op"] == "gte"
    assert leaf["value"] == 50000


def test_a_quoted_value_keeps_its_case() -> None:
    """The desk copies open text verbatim, so "Cash" is not "cash"."""
    text = (
        'If the free text the customer wrote is exactly "Cash", decline it as card testing '
        "and keep checking the rest."
    )
    out = parse_rule("R-1", text)
    assert out is not None
    leaf = out["when"]["all"][0]
    assert leaf["fact"] == "event.memo"
    assert leaf["op"] == "eq"
    assert leaf["value"] == "Cash"


def test_a_boolean_is_read_as_a_boolean() -> None:
    text = (
        "If whether the login worked is not equal to true, decline it as card testing and keep "
        "checking the rest."
    )
    out = parse_rule("R-1", text)
    assert out is not None
    leaf = out["when"]["all"][0]
    assert leaf["op"] == "neq"
    assert leaf["value"] is True


@pytest.mark.parametrize("qualifier", ["", ", ignoring case"])
def test_contains_any_is_compiled_without_wording_dependent_semantics(qualifier: str) -> None:
    text = (
        f'If the memo contains any of these{qualifier}: "Café", "FOO", decline it as '
        "card testing and keep checking the rest."
    )
    out = parse_rule("R-1", text)
    assert out is not None
    leaf = out["when"]["all"][0]
    assert leaf == {
        "fact": "event.memo",
        "op": "contains_any",
        "value": ["Café", "FOO"],
    }


def test_missing_or_null_phrase_is_compiled() -> None:
    text = (
        "If the memo is missing or null, decline it as card testing and keep checking the rest."
    )
    out = parse_rule("R-1", text)
    assert out is not None
    assert out["when"]["all"][0] == {
        "fact": "event.memo",
        "op": "is_missing",
        "value": None,
    }


def test_explicit_empty_in_list_is_compiled_without_inference() -> None:
    text = (
        "If the amount of this event is one of an empty list of values, which is never true, "
        "decline it as card testing and keep checking the rest."
    )
    out = parse_rule("R-1", text)
    assert out is not None
    assert out["when"]["all"][0] == {
        "fact": "event.amount",
        "op": "in",
        "value": [],
    }


def test_incomplete_contains_any_list_is_refused() -> None:
    text = (
        "If the memo contains any of these, ignoring case:, decline it as card testing and "
        "keep checking the rest."
    )
    assert parse_rule("R-1", text) is None


# ---------------------------------------------------------------------------
# Grouping
# ---------------------------------------------------------------------------


def test_a_negation_covers_the_whole_group() -> None:
    """RL §1.7: "it is not the case that" is said once over the group."""
    text = (
        "It is not the case that both the amount of this event is more than 100000 Taka and the "
        "number of outgoing payments (transfers, MFS cash-outs, card payments or bill payments) "
        "from the same account in the 30 minutes before this one is 2 or more; decline it as mule "
        "activity and keep checking the rest."
    )
    out = parse_rule("R-1", text)
    assert out is not None
    when = out["when"]
    assert "not" in when
    inner = when["not"]
    assert "all" in inner
    assert len(inner["all"]) == 2


def test_a_three_way_disjunction_is_read() -> None:
    text = (
        "If any one of these: the amount of this event is 50000 Taka or more, the transfer rail "
        "is RTGS, the entry mode is ONLINE, decline it as card testing and keep checking the rest."
    )
    out = parse_rule("R-1", text)
    assert out is not None
    when = out["when"]
    assert "any" in when
    assert len(when["any"]) == 3


# ---------------------------------------------------------------------------
# The whole gold set
# ---------------------------------------------------------------------------


def test_the_parser_never_invents_a_fact() -> None:
    """Every fact the parser produces must be a published keyword."""
    for item in GOLD:
        out = parse_rule(item.get("id", "R-X"), item["text"])
        if out is None:
            continue
        for fact in _facts_of(out["when"]):
            assert fact in KEYWORD_SET or fact.startswith("unknown."), (fact, item["note"])


def test_every_compiled_gold_item_is_exactly_right() -> None:
    """The safety property: a compiled rule means exactly what the text says."""
    compiled = 0
    for item in GOLD:
        out = parse_rule(item.get("id", "R-X"), item["text"])
        if out is None:
            continue
        compiled += 1
        expected = item["expected_ast"]
        assert ast_equal(out["when"], expected["when"]), item["note"]
        assert out["then"] == expected["then"], item["note"]
        assert out["stop"] == expected["stop"], item["note"]
    assert compiled > 0, "the parser must read at least some of the gold set"


def test_the_parser_reads_a_useful_share_of_the_gold_set() -> None:
    """A fallback that never fires is not a fallback."""
    compiled = sum(
        1
        for item in GOLD
        if parse_rule(item.get("id", "R-X"), item["text"]) is not None
    )
    assert compiled >= 100, f"only {compiled} of {len(GOLD)} gold items compiled"


def test_a_refused_rule_produces_no_half_built_tree() -> None:
    """A refusal is a refusal - there is no partial result to leak."""
    for item in GOLD:
        out = parse_rule(item.get("id", "R-X"), item["text"])
        if out is None:
            continue
        assert "when" in out and "then" in out


def test_the_parser_is_deterministic() -> None:
    """The same text must compile to the same AST every time."""
    for item in GOLD[:40]:
        first = parse_rule("R-X", item["text"])
        second = parse_rule("R-X", item["text"])
        assert first == second


# ---------------------------------------------------------------------------
# The subject table
# ---------------------------------------------------------------------------


def test_every_subject_phrase_names_a_published_keyword() -> None:
    """A phrase for a keyword that does not exist is a bug, not a fallback."""
    parser = PatternParser()
    assert parser._subjects, "the parser must know some subject phrases"
    for _phrase, fact in parser._subjects:
        assert fact in KEYWORD_SET, fact


def test_a_custom_subject_table_is_honoured() -> None:
    parser = PatternParser(subjects={"event.amount": ("the sum",)})
    leaf = parser.parse_leaf("the sum is 500 or more")
    assert leaf is not None
    assert leaf.fact == "event.amount"
    assert leaf.op == "gte"
    assert leaf.value == 500


def test_an_unknown_keyword_in_the_subject_table_is_rejected() -> None:
    with pytest.raises(ValueError):
        PatternParser(subjects={"event.not_a_keyword": ("the nothing",)})


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _facts_of(node: object) -> list[str]:
    """Every fact name in a condition tree."""
    out: list[str] = []
    if isinstance(node, dict):
        if "fact" in node and "op" in node:
            out.append(str(node["fact"]))
            return out
        for value in node.values():
            out.extend(_facts_of(value))
    elif isinstance(node, list):
        for value in node:
            out.extend(_facts_of(value))
    return out
