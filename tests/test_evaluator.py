"""Exhaustive tests for AST, evaluator, and outcome resolution (RL §1.1-1.4, D2)."""

from __future__ import annotations

import pytest

from nightwatch.history import History
from nightwatch.rules.ast import (
    AllCondition,
    AnyCondition,
    LeafCondition,
    NotCondition,
    RulesetAST,
)
from nightwatch.rules.evaluator import eval_condition, evaluate
from nightwatch.rules.facts import FactContext


def _leaf(fact: str, op: str, value=None) -> LeafCondition:
    return LeafCondition(fact=fact, op=op, value=value)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "op,target,fact_val,expected",
    [
        # eq
        ("eq", 10, 10, True),
        ("eq", 10, 11, False),
        ("eq", 10, None, False),
        ("eq", 10, True, False),  # bool is NOT int
        ("eq", True, 1, False),
        ("neq", 1, True, False),  # mismatched JSON types never satisfy neq
        ("eq", "BD", "bd", False),  # case-sensitive
        ("eq", "BD", "BD", True),
        ("eq", "10", 10, False),
        # neq (missing/null/wrong-type => False!)
        ("neq", 10, 11, True),
        ("neq", 10, 10, False),
        ("neq", 10, None, False),
        ("neq", 10, True, False),
        ("neq", 10, "10", False),
        ("neq", True, False, True),
        # gt / gte / lt / lte
        ("gt", 10, 11, True),
        ("gt", 10, 10, False),
        ("gt", 10, None, False),
        ("gt", 10, True, False),
        ("gt", 10, "20", False),
        ("gte", 1, True, False),
        ("lt", 1, True, False),
        ("gte", 10, 10, True),
        ("lt", 10, 9, True),
        ("lte", 10, 10, True),
        ("lte", 10, False, False),  # bool False == 0 in Python, must be False!
        # in
        ("in", [1, 2], 2, True),
        ("in", [1, 2], True, False),  # True == 1 in Python, must be False!
        ("in", [True], 1, False),
        ("in", [], 1, False),
        ("in", [1], None, False),
        # not_in
        ("not_in", [1, 2], 3, True),
        ("not_in", [1, 2], 1, False),
        ("not_in", [1, 2], True, True),  # bool != int, so True is not in [1, 2]
        ("not_in", [True], 1, True),  # int 1 is not equal to boolean true
        ("not_in", [], 1, True),
        ("not_in", [], None, False),  # missing is ALWAYS False for not_in!
        ("not_in", [1, 2], None, False),
        # contains_any
        ("contains_any", ["Invest", "Bonus"], "INVESTMENT", True),
        ("contains_any", ["café"], "cafe\u0301", True),  # NFC normalization
        ("contains_any", ["STRASSE"], "Die Straße", True),  # Unicode case folding
        ("contains_any", [], "anything", False),
        ("contains_any", [""], "anything", True),
        ("contains_any", [""], "", True),
        ("contains_any", [""], None, False),
        ("contains_any", ["123"], 123, False),
        # is_missing
        ("is_missing", None, None, True),
        ("is_missing", None, "", False),
        ("is_missing", None, 0, False),
        ("is_missing", None, False, False),
    ],
)
def test_leaf_operators(op: str, target, fact_val, expected: bool) -> None:
    facts = {} if fact_val is None else {"x": fact_val}
    cond = _leaf("x", op, target)
    assert eval_condition(cond, facts.get) is expected


def test_boolean_combinators_and_not_over_missing() -> None:
    # Empty all = True, empty any = False
    assert eval_condition(AllCondition(all=[]), {}.get) is True
    assert eval_condition(AnyCondition(any=[]), {}.get) is False

    # not over missing neq -> not(False) -> True
    cond = NotCondition(**{"not": _leaf("x", "neq", 5)})
    assert eval_condition(cond, {}.get) is True

    # Nested all / any / not
    nested = AllCondition(
        all=[
            AnyCondition(any=[_leaf("a", "eq", 1), _leaf("b", "eq", 2)]),
            NotCondition(**{"not": _leaf("c", "is_missing")}),
        ]
    )
    assert eval_condition(nested, {"b": 2, "c": "ok"}.get) is True
    assert eval_condition(nested, {"b": 2}.get) is False


def test_ordering_ties_stop_and_facts_read() -> None:
    ruleset = RulesetAST.model_validate({
        "version": "R-test",
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [
            {
                "id": "R-B",
                "priority": 10,
                "enabled": True,
                "when": {"fact": "f.b", "op": "eq", "value": 1},
                "then": {"decision": "HOLD", "reason": "MULE_ACTIVITY"},
                "stop": True,
            },
            {
                "id": "R-PRE-UNMATCHED",
                "priority": 5,
                "enabled": True,
                "when": {"fact": "f.unmatched", "op": "eq", "value": 99},
                "then": {"decision": "DECLINE", "reason": "CARD_TESTING"},
                "stop": False,
            },
            {
                "id": "R-A",
                "priority": 10,
                "enabled": True,
                "when": {"fact": "f.a", "op": "eq", "value": 1},
                "then": {"decision": "APPROVE", "reason": "NONE"},
                "stop": False,
            },
            {
                "id": "R-C",
                "priority": 20,
                "enabled": True,
                "when": {"fact": "f.after_stop", "op": "eq", "value": 1},
                "then": {"decision": "DECLINE", "reason": "ACCOUNT_TAKEOVER", "freeze": True},
                "stop": False,
            },
            {
                "id": "R-MISSING",
                "priority": 30,
                "enabled": True,
                "when": {"fact": "f.not_present", "op": "is_missing"},
                "then": {"decision": "APPROVE", "reason": "NONE"},
                "stop": False,
            },
            {
                "id": "R-DISABLED",
                "priority": 1,
                "enabled": False,
                "when": {"fact": "f.disabled_fact", "op": "eq", "value": 1},
                "then": {"decision": "DECLINE", "reason": "CARD_TESTING", "freeze": True},
                "stop": True,
            },
        ],
    })

    # R-A (prio 10) runs before R-B (prio 10) by id codepoint order; R-B matches & stops, so R-C is not matched.
    # Still, f.after_stop MUST be in facts_read, while f.disabled_fact MUST NOT be.
    res = evaluate(
        ruleset,
        {},
        ctx={
            "f.a": 1,
            "f.b": 1,
            "f.after_stop": 1,
            "f.unmatched": 0,
            "f.disabled_fact": 1,
        },
    )
    assert res.decision == "HOLD"
    assert res.matched_rules == ["R-A", "R-B"]
    assert res.reason_codes == ["MULE_ACTIVITY"]  # NONE dropped when real reason exists
    assert res.freeze is False
    assert res.facts_read == {
        "f.a": 1,
        "f.b": 1,
        "f.after_stop": 1,
        "f.unmatched": 0,
        "f.not_present": None,
    }


def test_stop_rule_that_does_not_match_does_not_stop() -> None:
    ruleset = RulesetAST.model_validate({
        "version": "R-stop",
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [
            {
                "id": "R-1",
                "priority": 1,
                "enabled": True,
                "when": {"fact": "f.x", "op": "eq", "value": 999},
                "then": {"decision": "DECLINE", "reason": "ACCOUNT_TAKEOVER", "freeze": True},
                "stop": True,
            },
            {
                "id": "R-2",
                "priority": 2,
                "enabled": True,
                "when": {"fact": "event.amount", "op": "gte", "value": 100},
                "then": {"decision": "HOLD", "reason": "CARD_TESTING"},
                "stop": False,
            },
        ],
    })
    res = evaluate(ruleset, {}, ctx={"f.x": 1, "event.amount": 500})
    assert res.decision == "HOLD"
    assert res.matched_rules == ["R-2"]
    assert res.reason_codes == ["CARD_TESTING"]
    assert res.freeze is False
    assert res.facts_read == {"f.x": 1}  # event.amount excluded


def test_unknown_facts_are_missing_through_fact_resolution() -> None:
    ruleset = RulesetAST.model_validate({
        "version": "R-unknown",
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [
            {
                "id": "R-NEQ",
                "priority": 1,
                "enabled": True,
                "when": {"fact": "unknown.risk_score", "op": "neq", "value": 0},
                "then": {"decision": "DECLINE", "reason": "ACCOUNT_TAKEOVER"},
                "stop": False,
            },
            {
                "id": "R-NOT-NEQ",
                "priority": 2,
                "enabled": True,
                "when": {
                    "not": {
                        "fact": "unknown.risk_score",
                        "op": "neq",
                        "value": 0,
                    }
                },
                "then": {"decision": "HOLD", "reason": "MULE_ACTIVITY"},
                "stop": False,
            },
            {
                "id": "R-MISSING",
                "priority": 3,
                "enabled": True,
                "when": {"fact": "unknown.risk_score", "op": "is_missing"},
                "then": {"decision": "APPROVE", "reason": "NONE"},
                "stop": False,
            },
        ],
    })
    event = {"type": "TRANSFER", "ts": "2026-12-10T22:00:00+06:00"}

    res = evaluate(ruleset, event, FactContext(History()))

    assert res.facts_read == {"unknown.risk_score": None}
    assert res.matched_rules == ["R-NOT-NEQ", "R-MISSING"]
    assert res.decision == "HOLD"


def test_resolve_combinations_and_no_match() -> None:
    ruleset = RulesetAST.model_validate({
        "version": "R-res",
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [
            {
                "id": "R-HOLD",
                "priority": 1,
                "enabled": True,
                "when": {"fact": "f.h", "op": "eq", "value": 1},
                "then": {"decision": "HOLD", "reason": "MULE_ACTIVITY"},
                "stop": False,
            },
            {
                "id": "R-DECLINE",
                "priority": 2,
                "enabled": True,
                "when": {"fact": "f.d", "op": "eq", "value": 1},
                "then": {"decision": "DECLINE", "reason": "ACCOUNT_TAKEOVER", "freeze": True},
                "stop": False,
            },
            {
                "id": "R-DUP-REASON",
                "priority": 3,
                "enabled": True,
                "when": {"fact": "f.d2", "op": "eq", "value": 1},
                "then": {"decision": "HOLD", "reason": "MULE_ACTIVITY"},
                "stop": False,
            },
        ],
    })

    # No match -> default
    res_none = evaluate(ruleset, {}, ctx={})
    assert res_none.decision == "APPROVE"
    assert res_none.reason_codes == ["NONE"]
    assert res_none.matched_rules == []
    assert res_none.freeze is False

    # Multiple matches -> DECLINE > HOLD, distinct reasons in eval order, freeze=True
    res_multi = evaluate(ruleset, {}, ctx={"f.h": 1, "f.d": 1, "f.d2": 1})
    assert res_multi.decision == "DECLINE"
    assert res_multi.reason_codes == ["MULE_ACTIVITY", "ACCOUNT_TAKEOVER"]
    assert res_multi.matched_rules == ["R-HOLD", "R-DECLINE", "R-DUP-REASON"]
    assert res_multi.freeze is True
