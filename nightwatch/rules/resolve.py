"""Swappable rule outcome resolution (SPEC_DECISIONS D2)."""

from __future__ import annotations

from nightwatch.rules.ast import CompiledRule, RulesetDefault

_SEVERITY: dict[str, int] = {
    "APPROVE": 1,
    "HOLD": 2,
    "DECLINE": 3,
}


def resolve_outcomes(
    matched: list[CompiledRule],
    default: RulesetDefault,
) -> tuple[str, list[str], list[str], bool]:
    """Combine matched rules into (decision, reason_codes, matched_rules, freeze) per D2."""
    if not matched:
        return default.decision, [default.reason], [], False

    decision = max(matched, key=lambda r: _SEVERITY[r.then.decision]).then.decision

    seen_reasons: list[str] = []
    for rule in matched:
        reason = rule.then.reason
        if reason not in seen_reasons:
            seen_reasons.append(reason)

    real_reasons = [r for r in seen_reasons if r != "NONE"]
    reason_codes = real_reasons if real_reasons else ["NONE"]

    matched_rules = [r.id for r in matched]

    freeze = decision == "DECLINE" and any(
        r.then.decision == "DECLINE" and r.then.freeze for r in matched
    )

    return decision, reason_codes, matched_rules, freeze
