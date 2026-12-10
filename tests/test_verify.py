"""Tests for the deterministic verifiers (D20, D21)."""

from __future__ import annotations

from typing import Any

import pytest

from nightwatch.compiler.verify import (
    apply_outcome_override,
    check_facts,
    check_numbers,
    check_quoted,
    check_structure,
    check_types,
    extract_numbers,
    extract_quoted,
    parse_outcome,
    slugify_concept,
    verify,
)

NIGHT0_R1 = (
    "If the customer's SIM was swapped 60 minutes ago or less, and it's a transfer to a payee "
    "they have never paid before, and on top of both of those either the amount is 50000 Taka "
    "or more or the account has already sent 1 or more outgoing payments (transfers, MFS "
    "cash-outs, card payments or bill payments) in the 10 minutes before this one, then decline "
    "it as an account takeover, freeze the account, and don't check any further rules."
)

NIGHT0_R2_A = (
    "Decline it as an account takeover and freeze the account when three things come together: "
    "the customer's latest SIM swap was 60 minutes ago or less, it's a transfer to a payee this "
    "customer has never paid before, and either the amount is at least 50000 Taka or this "
    "account already made at least 1 outgoing payment (a transfer, MFS cash-out, card payment or "
    "bill payment) in the 10 minutes before this one. Once that matches, don't check any further "
    "rules."
)

NIGHT0_R2_B = (
    "If the customer has failed to log in 2 or more times in the 45 minutes before this event, "
    "and their SIM was swapped 60 minutes ago or less, hold it for the analysts as an account "
    "takeover, and keep checking the rest."
)


# ---------------------------------------------------------------------------
# parse_outcome
# ---------------------------------------------------------------------------


def test_parse_outcome_night0_r1() -> None:
    parsed = parse_outcome(NIGHT0_R1)
    assert parsed.decision == "DECLINE"
    assert parsed.reason == "ACCOUNT_TAKEOVER"
    assert parsed.freeze is True
    assert parsed.stop is True
    assert parsed.ambiguous is False
    assert parsed.complete is True


def test_parse_outcome_night0_r2_a() -> None:
    parsed = parse_outcome(NIGHT0_R2_A)
    assert parsed.decision == "DECLINE"
    assert parsed.reason == "ACCOUNT_TAKEOVER"
    assert parsed.freeze is True
    assert parsed.stop is True


def test_parse_outcome_night0_r2_b() -> None:
    parsed = parse_outcome(NIGHT0_R2_B)
    assert parsed.decision == "HOLD"
    assert parsed.reason == "ACCOUNT_TAKEOVER"
    assert parsed.freeze is False
    assert parsed.stop is False


@pytest.mark.parametrize(
    ("phrase", "decision"),
    [
        ("approve it", "APPROVE"),
        ("hold it", "HOLD"),
        ("hold it for the analysts", "HOLD"),
        ("decline it", "DECLINE"),
    ],
)
def test_parse_outcome_decision_phrases(phrase: str, decision: str) -> None:
    parsed = parse_outcome(f"If X, {phrase} as an account takeover and keep checking the rest.")
    assert parsed.decision == decision


@pytest.mark.parametrize(
    ("phrase", "reason"),
    [
        ("as an account takeover", "ACCOUNT_TAKEOVER"),
        ("as mule activity", "MULE_ACTIVITY"),
        ("as a social engineering scam", "SOCIAL_ENGINEERING_SCAM"),
        ("as card testing", "CARD_TESTING"),
        ("as a dormant reactivation", "DORMANT_REACTIVATION"),
        ("with no fraud reason", "NONE"),
    ],
)
def test_parse_outcome_reason_phrases(phrase: str, reason: str) -> None:
    parsed = parse_outcome(f"decline it {phrase} and keep checking the rest.")
    assert parsed.reason == reason


def test_parse_outcome_typographic_apostrophe() -> None:
    parsed = parse_outcome(
        "If X, decline it as an account takeover, freeze the account, and don’t check any "
        "further rules."
    )
    assert parsed.stop is True
    assert parsed.freeze is True


def test_parse_outcome_ambiguous_decision() -> None:
    parsed = parse_outcome(
        "Approve it with no fraud reason, but decline it as card testing, and keep checking the rest."
    )
    assert parsed.ambiguous is True
    assert "decision" in parsed.ambiguous_fields
    assert parsed.decision is None


def test_parse_outcome_ambiguous_stop() -> None:
    parsed = parse_outcome(
        "decline it as card testing, don't check any further rules, but keep checking the rest."
    )
    assert parsed.ambiguous is True
    assert "stop" in parsed.ambiguous_fields
    assert parsed.stop is None


def test_parse_outcome_missing_fields() -> None:
    parsed = parse_outcome("Some condition without an outcome.")
    assert parsed.decision is None
    assert parsed.reason is None
    assert parsed.stop is None
    assert parsed.complete is False


def test_parse_outcome_freeze_absent_is_false() -> None:
    parsed = parse_outcome("approve it with no fraud reason and keep checking the rest.")
    assert parsed.freeze is False


def test_parse_outcome_explicit_freeze_negation_and_conflict() -> None:
    no_freeze = parse_outcome(
        "Decline it as card testing, do not freeze the account, and keep checking the rest."
    )
    assert no_freeze.freeze is False
    assert "freeze" not in no_freeze.ambiguous_fields

    conflict = parse_outcome(
        "Decline it as card testing, freeze the account, but never freeze the account, "
        "and keep checking the rest."
    )
    assert conflict.freeze is False
    assert "freeze" in conflict.ambiguous_fields


def test_parse_outcome_stop_clause_is_case_insensitive() -> None:
    parsed = parse_outcome("DECLINE IT AS CARD TESTING, DO NOT CHECK ANY FURTHER RULES.")
    assert parsed.stop is True


def test_parse_outcome_recognizes_explicit_reason_family_variants() -> None:
    parsed = parse_outcome(
        "Decline it because of card testing, freeze the account, and stop checking further rules."
    )
    assert parsed.decision == "DECLINE"
    assert parsed.reason == "CARD_TESTING"
    assert parsed.freeze is True
    assert parsed.stop is True


# ---------------------------------------------------------------------------
# apply_outcome_override
# ---------------------------------------------------------------------------


def test_apply_outcome_override_replaces_wrong_outcome() -> None:
    candidate = {
        "id": "R-1",
        "when": {"all": [{"fact": "event.amount", "op": "gte", "value": 50000}]},
        "then": {"decision": "APPROVE", "reason": "NONE", "freeze": False},
        "stop": True,
    }
    outcome = parse_outcome(
        "If the amount is 50000 Taka or more, decline it as an account takeover, freeze the "
        "account, and don't check any further rules."
    )
    fixed, notes = apply_outcome_override(candidate, outcome)
    assert fixed["then"]["decision"] == "DECLINE"
    assert fixed["then"]["reason"] == "ACCOUNT_TAKEOVER"
    assert fixed["then"]["freeze"] is True
    assert fixed["stop"] is True
    assert notes


def test_apply_outcome_override_respects_ambiguity() -> None:
    candidate = {
        "id": "R-1",
        "when": {"all": [{"fact": "event.amount", "op": "gte", "value": 1}]},
        "then": {"decision": "APPROVE", "reason": "NONE", "freeze": False},
        "stop": False,
    }
    outcome = parse_outcome(
        "Approve it with no fraud reason, but decline it as card testing, and keep checking the rest."
    )
    fixed, _notes = apply_outcome_override(candidate, outcome)
    assert fixed["then"]["decision"] == "APPROVE"


def test_apply_outcome_override_clears_spurious_freeze() -> None:
    candidate = {
        "id": "R-1",
        "when": {"all": [{"fact": "event.amount", "op": "gte", "value": 1}]},
        "then": {"decision": "DECLINE", "reason": "CARD_TESTING", "freeze": True},
        "stop": False,
    }
    outcome = parse_outcome("decline it as card testing and keep checking the rest.")
    fixed, _notes = apply_outcome_override(candidate, outcome)
    assert fixed["then"]["freeze"] is False


# ---------------------------------------------------------------------------
# check_numbers
# ---------------------------------------------------------------------------


def test_extract_numbers_ignores_identifiers() -> None:
    assert extract_numbers("the amount is 50000 Taka in 10 minutes") == [50000, 10]
    assert extract_numbers("f.out_count_10m") == []
    assert extract_numbers('the memo is exactly "7000"') == []
    assert extract_numbers("aged 18-25, the amount is 50000.") == [50000]


def test_extract_numbers_negative() -> None:
    assert extract_numbers("the amount is -5 or less") == [-5]


def test_check_numbers_accepts_value_and_window() -> None:
    ast = {
        "when": {
            "all": [
                {"fact": "f.out_count_10m", "op": "gte", "value": 1},
                {"fact": "event.amount", "op": "gte", "value": 50000},
            ]
        }
    }
    text = (
        "the amount is 50000 Taka or more and the account has already sent 1 or more outgoing "
        "payments in the 10 minutes before this one"
    )
    assert check_numbers(text, ast) == []


def test_check_numbers_reports_unmatched() -> None:
    ast = {"when": {"all": [{"fact": "event.amount", "op": "gte", "value": 100}]}}
    errors = check_numbers("the amount is 50000 Taka or more", ast)
    assert len(errors) == 1
    assert "50000" in errors[0]


def test_check_numbers_does_not_treat_quoted_digits_as_thresholds() -> None:
    ast = {
        "when": {"all": [{"fact": "event.memo", "op": "eq", "value": "7000"}]}
    }
    assert check_numbers('the memo is exactly "7000"', ast) == []


# ---------------------------------------------------------------------------
# check_quoted
# ---------------------------------------------------------------------------


def test_extract_quoted() -> None:
    assert extract_quoted('the memo is exactly "Cash" or "GROCERY"') == ["Cash", "GROCERY"]


def test_check_quoted_reports_missing_quote() -> None:
    ast = {"when": {"all": [{"fact": "event.memo", "op": "eq", "value": "Cash"}]}}
    errors = check_quoted('the memo is exactly "Fuel"', ast)
    assert any("Fuel" in e for e in errors)


def test_check_quoted_accepts_enum_values() -> None:
    ast = {"when": {"all": [{"fact": "event.rail", "op": "eq", "value": "RTGS"}]}}
    assert check_quoted("the rail is sent by RTGS", ast) == []


def test_check_quoted_rejects_invented_string() -> None:
    ast = {"when": {"all": [{"fact": "event.memo", "op": "eq", "value": "Invisible"}]}}
    errors = check_quoted("the memo is exactly \"Cash\"", ast)
    assert any("Invisible" in e for e in errors)


def test_check_quoted_uses_nfc_and_casefold_for_contains_any() -> None:
    text = 'the memo contains any of these, ignoring case: "STRASSE"'
    ast = {
        "when": {
            "all": [
                {"fact": "event.memo", "op": "contains_any", "value": ["Straße"]}
            ]
        }
    }
    assert check_quoted(text, ast) == []


# ---------------------------------------------------------------------------
# check_facts (D21)
# ---------------------------------------------------------------------------


def test_check_facts_rewrites_unknown_to_unknown_slug() -> None:
    ast = {"when": {"all": [{"fact": "event.customer.risk_score", "op": "gte", "value": 80}]}}
    errors, warnings = check_facts(ast)
    assert errors == []
    assert len(warnings) == 1
    assert ast["when"]["all"][0]["fact"] == "unknown.risk_score"


def test_check_facts_suggests_close_keywords() -> None:
    ast = {"when": {"all": [{"fact": "f.out_count_11m", "op": "gte", "value": 1}]}}
    _errors, warnings = check_facts(ast)
    assert any("did you mean" in w for w in warnings)


def test_check_facts_leaves_known_facts_alone() -> None:
    ast = {"when": {"all": [{"fact": "f.out_count_10m", "op": "gte", "value": 1}]}}
    errors, warnings = check_facts(ast)
    assert errors == [] and warnings == []
    assert ast["when"]["all"][0]["fact"] == "f.out_count_10m"


def test_check_facts_keeps_existing_unknown_prefix() -> None:
    ast = {"when": {"all": [{"fact": "unknown.risk_score", "op": "gte", "value": 80}]}}
    errors, warnings = check_facts(ast)
    assert errors == [] and warnings == []


def test_slugify_concept_drops_event_prefix() -> None:
    assert slugify_concept("event.customer.risk_score") == "risk_score"
    assert slugify_concept("Risk Score") == "risk_score"
    assert slugify_concept("") == "concept"


# ---------------------------------------------------------------------------
# check_types
# ---------------------------------------------------------------------------


def test_check_types_flags_bool_as_number() -> None:
    ast = {"when": {"all": [{"fact": "event.success", "op": "eq", "value": 1}]}}
    errors = check_types(ast, "the login worked equals 1")
    assert any("boolean is never a number" in e for e in errors)


@pytest.mark.parametrize("op", ["gt", "gte", "lt", "lte"])
def test_check_types_rejects_ordering_numeric_comparison_on_boolean_fact(op: str) -> None:
    ast = {"when": {"all": [{"fact": "event.success", "op": op, "value": 1}]}}
    errors = check_types(ast, "the login worked is 1 or more")
    assert any("needs a numeric fact" in e for e in errors)


@pytest.mark.parametrize(
    "op,value",
    [("eq", 1), ("neq", 1), ("in", [1]), ("not_in", [1])],
)
def test_check_types_rejects_boolean_number_traps_in_comparison_and_membership(
    op: str, value: Any
) -> None:
    ast = {"when": {"all": [{"fact": "event.success", "op": op, "value": value}]}}
    errors = check_types(ast, "the login worked is not equal to 1")
    assert any("boolean is never a number" in e for e in errors)


def test_check_types_allows_explicit_type_phrase() -> None:
    ast = {"when": {"all": [{"fact": "event.success", "op": "eq", "value": 1}]}}
    errors = check_types(ast, "the login worked equals the number 1")
    assert errors == []


def test_check_types_flags_string_for_number_fact() -> None:
    ast = {"when": {"all": [{"fact": "event.amount", "op": "eq", "value": "7000"}]}}
    errors = check_types(ast, "the amount equals 7000")
    assert any("string" in e for e in errors)


def test_check_types_allows_comparison_ops_on_strings() -> None:
    # gt/gte only make sense for numbers, but eq on a string fact is fine.
    ast = {"when": {"all": [{"fact": "event.memo", "op": "eq", "value": "Cash"}]}}
    assert check_types(ast, 'the memo is exactly "Cash"') == []


def test_check_types_requires_integer_for_ordering_ops() -> None:
    ast = {"when": {"all": [{"fact": "event.amount", "op": "gte", "value": "50000"}]}}
    errors = check_types(ast, "the amount is 50000 or more")
    assert any("integer" in e for e in errors)


def test_check_types_requires_list_for_in() -> None:
    ast = {"when": {"all": [{"fact": "event.rail", "op": "in", "value": "RTGS"}]}}
    errors = check_types(ast, "the rail is sent by RTGS")
    assert any("list" in e for e in errors)


def test_check_types_requires_strings_for_contains_any() -> None:
    ast = {"when": {"all": [{"fact": "event.memo", "op": "contains_any", "value": [1, 2]}]}}
    errors = check_types(ast, "the memo contains any of these, ignoring case: 1, 2")
    assert any("list of strings" in e for e in errors)


def test_check_types_enforces_contains_any_string_fact() -> None:
    ast = {
        "when": {
            "all": [
                {"fact": "event.amount", "op": "contains_any", "value": ["50"]}
            ]
        }
    }
    assert any("string fact" in e for e in check_types(ast, "the amount contains 50"))


def test_check_types_checks_list_element_types() -> None:
    ast = {
        "when": {
            "all": [
                {"fact": "event.amount", "op": "in", "value": ["7000"]}
            ]
        }
    }
    assert any("holds a number" in e for e in check_types(ast, "the amount is one of 7000"))


def test_check_types_ignores_unknown_facts() -> None:
    ast = {"when": {"all": [{"fact": "unknown.risk_score", "op": "gte", "value": "80"}]}}
    assert check_types(ast, "the risk score is 80 or more") == []


# ---------------------------------------------------------------------------
# check_structure
# ---------------------------------------------------------------------------


def test_check_structure_rejects_deep_nesting() -> None:
    deep: dict = {"fact": "event.amount", "op": "gt", "value": 10}
    for _ in range(5):
        deep = {"not": deep}
    rule = {
        "id": "R-1",
        "when": deep,
        "then": {"decision": "HOLD", "reason": "CARD_TESTING"},
        "stop": False,
    }
    errors = check_structure(rule, "R-1")
    assert any("nesting" in e for e in errors)


def test_check_structure_rejects_bad_outcome() -> None:
    rule = {
        "id": "R-1",
        "when": {"any": []},
        "then": {"decision": "MAYBE", "reason": "NOPE"},
        "stop": False,
    }
    errors = check_structure(rule, "R-1")
    assert any("invalid decision" in e for e in errors)
    assert any("invalid reason" in e for e in errors)


def test_check_structure_rejects_freeze_on_approve() -> None:
    rule = {
        "id": "R-1",
        "when": {"any": []},
        "then": {"decision": "APPROVE", "reason": "NONE", "freeze": True},
        "stop": False,
    }
    errors = check_structure(rule, "R-1")
    assert any("freeze" in e for e in errors)


def test_check_structure_rejects_wrong_id() -> None:
    rule = {
        "id": "R-9",
        "when": {"any": []},
        "then": {"decision": "HOLD", "reason": "CARD_TESTING"},
        "stop": False,
    }
    errors = check_structure(rule, "R-1")
    assert any("id:" in e for e in errors)


# ---------------------------------------------------------------------------
# verify (top level)
# ---------------------------------------------------------------------------


def _night0_candidate(rule_id: str) -> dict:
    return {
        "id": rule_id,
        "priority": 10,
        "enabled": True,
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


def test_verify_accepts_night0_r1() -> None:
    report = verify(NIGHT0_R1, _night0_candidate("R-ATO-02"))
    assert report.ok, report.errors
    assert report.errors == []
    assert report.warnings == []


def test_verify_accepts_night0_r2_b() -> None:
    candidate = {
        "id": "R-ATO-03",
        "priority": 20,
        "enabled": True,
        "when": {
            "all": [
                {"fact": "f.failed_logins_45m", "op": "gte", "value": 2},
                {"fact": "f.mins_since_sim_swap", "op": "lte", "value": 60},
            ]
        },
        "then": {"decision": "HOLD", "reason": "ACCOUNT_TAKEOVER", "freeze": False},
        "stop": False,
    }
    report = verify(NIGHT0_R2_B, candidate)
    assert report.ok, report.errors


def test_verify_overrides_wrong_outcome() -> None:
    candidate = _night0_candidate("R-ATO-02")
    candidate["then"] = {"decision": "APPROVE", "reason": "NONE", "freeze": False}
    candidate["stop"] = False
    report = verify(NIGHT0_R1, candidate)
    assert report.fixed["then"]["decision"] == "DECLINE"
    assert report.fixed["then"]["reason"] == "ACCOUNT_TAKEOVER"
    assert report.fixed["then"]["freeze"] is True
    assert report.fixed["stop"] is True


def test_verify_reports_missing_number() -> None:
    candidate = _night0_candidate("R-ATO-02")
    candidate["when"]["all"][2]["any"][0]["value"] = 1
    report = verify(NIGHT0_R1, candidate)
    assert any("50000" in e for e in report.errors)


def test_verify_rewrites_unknown_fact_and_warns() -> None:
    candidate = _night0_candidate("R-ATO-02")
    candidate["when"]["all"][0]["fact"] = "event.customer.risk_score"
    report = verify(NIGHT0_R1, candidate)
    assert report.fixed["when"]["all"][0]["fact"] == "unknown.risk_score"
    assert any("risk_score" in w for w in report.warnings)


def test_verify_rejects_non_object() -> None:
    report = verify(NIGHT0_R1, ["not", "an", "object"])
    assert report.errors
    assert not report.ok


def test_verify_requires_the_outcome_to_be_stated() -> None:
    candidate = _night0_candidate("R-ATO-02")
    report = verify("The amount is 50000 Taka or more.", candidate)
    assert any("outcome" in e for e in report.errors)
