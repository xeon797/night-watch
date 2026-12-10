"""Rule AST evaluator (RL §1.2-1.4)."""

from __future__ import annotations

import unicodedata
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from nightwatch.rules.ast import (
    AllCondition,
    AnyCondition,
    CompiledRule,
    Condition,
    LeafCondition,
    NotCondition,
    RulesetAST,
    collect_non_event_facts,
)
from nightwatch.rules.resolve import resolve_outcomes


@dataclass(frozen=True, slots=True)
class EvalResult:
    """Result of evaluating a ruleset against an event (RL §1.2, PS §8.2)."""

    decision: str
    reason_codes: list[str]
    matched_rules: list[str]
    freeze: bool
    facts_read: dict[str, Any]


def _json_type(val: Any) -> str:
    """Return strict JSON type name; bool is never int (RL §1.4)."""
    if val is None:
        return "null"
    if isinstance(val, bool):
        return "bool"
    if isinstance(val, int):
        return "int"
    if isinstance(val, float):
        return "float"
    if isinstance(val, str):
        return "str"
    if isinstance(val, list):
        return "list"
    if isinstance(val, dict):
        return "dict"
    return type(val).__name__


def _is_strict_int(val: Any) -> bool:
    return isinstance(val, int) and not isinstance(val, bool)


def _strict_eq(a: Any, b: Any) -> bool:
    return _json_type(a) == _json_type(b) and a == b


def _eval_leaf(fact_val: Any, op: str, target: Any) -> bool:
    """Evaluate a single leaf condition per RL §1.4."""
    if op == "is_missing":
        return fact_val is None

    # RL §1.4: For EVERY operator except is_missing, missing/null fact is False.
    if fact_val is None:
        return False

    if op == "eq":
        return _strict_eq(fact_val, target)
    if op == "neq":
        return _json_type(fact_val) == _json_type(target) and fact_val != target
    if op in ("gt", "gte", "lt", "lte"):
        if not _is_strict_int(fact_val) or not _is_strict_int(target):
            return False
        if op == "gt":
            return fact_val > target
        if op == "gte":
            return fact_val >= target
        if op == "lt":
            return fact_val < target
        return fact_val <= target
    if op == "in":
        if not isinstance(target, list):
            return False
        return any(_strict_eq(fact_val, elem) for elem in target)
    if op == "not_in":
        if not isinstance(target, list):
            return False
        return not any(_strict_eq(fact_val, elem) for elem in target)
    if op == "contains_any":
        if not isinstance(fact_val, str) or not isinstance(target, list):
            return False
        if not target:
            return False
        fact_norm = unicodedata.normalize("NFC", fact_val).casefold()
        for elem in target:
            if isinstance(elem, str):
                elem_norm = unicodedata.normalize("NFC", elem).casefold()
                if elem_norm in fact_norm:
                    return True
        return False

    return False


def eval_condition(
    cond: Condition,
    get_fact: Callable[[str], Any],
) -> bool:
    """Recursively evaluate a condition AST (RL §1.3-1.4)."""
    if isinstance(cond, LeafCondition):
        return _eval_leaf(get_fact(cond.fact), cond.op, cond.value)
    if isinstance(cond, AllCondition):
        return all(eval_condition(c, get_fact) for c in cond.all)
    if isinstance(cond, AnyCondition):
        return any(eval_condition(c, get_fact) for c in cond.any)
    if isinstance(cond, NotCondition):
        return not eval_condition(cond.not_, get_fact)
    return False


def _default_fact_lookup(name: str, event: dict[str, Any], ctx: Any) -> Any:
    """Resolve fact using ctx dict (in unit tests) or facts.compute_fact."""
    if isinstance(ctx, dict):
        return ctx.get(name)
    from nightwatch.rules.facts import compute_fact

    return compute_fact(name, event, ctx)


def evaluate(
    ruleset_ast: RulesetAST,
    event: dict[str, Any],
    ctx: Any = None,
) -> EvalResult:
    """Evaluate a compiled ruleset against an event (RL §1.2-1.4, PS §8.2, D2)."""
    enabled_rules = [r for r in ruleset_ast.rules if r.enabled]
    # RL §1.2: Lower priority first; ties broken by id in ascending codepoint order.
    sorted_rules = sorted(enabled_rules, key=lambda r: (r.priority, r.id))

    # PS §8.2: Collect ALL non-event.* facts referenced by ALL enabled rules
    all_non_event_facts: list[str] = []
    for rule in sorted_rules:
        collect_non_event_facts(rule.when, all_non_event_facts)

    cache: dict[str, Any] = {}

    def get_fact(name: str) -> Any:
        if name not in cache:
            cache[name] = _default_fact_lookup(name, event, ctx)
        return cache[name]

    # Pre-compute all referenced non-event.* facts so response.facts has them all
    facts_read: dict[str, Any] = {name: get_fact(name) for name in all_non_event_facts}

    matched: list[CompiledRule] = []
    for rule in sorted_rules:
        if eval_condition(rule.when, get_fact):
            matched.append(rule)
            if rule.stop:
                break

    decision, reason_codes, matched_rules, freeze = resolve_outcomes(matched, ruleset_ast.default)
    return EvalResult(
        decision=decision,
        reason_codes=reason_codes,
        matched_rules=matched_rules,
        freeze=freeze,
        facts_read=facts_read,
    )
