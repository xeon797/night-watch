"""Strict loader and validator for compiled rule AST JSON (RL §1.1)."""

from __future__ import annotations

from typing import Any

from nightwatch.rules.ast import RulesetAST
from nightwatch.rules.keywords import DECISION_WORDS, REASON_CODES

MAX_NESTING_DEPTH = 5
VALID_OPS = frozenset({
    "eq",
    "neq",
    "gt",
    "gte",
    "lt",
    "lte",
    "in",
    "not_in",
    "contains_any",
    "is_missing",
})


def _is_strict_int(val: Any) -> bool:
    return isinstance(val, int) and not isinstance(val, bool)


def _validate_condition(cond: Any, depth: int, path: str) -> None:
    if depth > MAX_NESTING_DEPTH:
        raise ValueError(f"{path}: condition nesting depth {depth} exceeds max {MAX_NESTING_DEPTH}")
    if not isinstance(cond, dict):
        raise TypeError(f"{path}: condition must be an object, got {type(cond).__name__}")

    keys = set(cond.keys())
    if "all" in keys:
        if keys != {"all"}:
            raise ValueError(f"{path}: 'all' node has unexpected keys {sorted(keys)}")
        children = cond["all"]
        if not isinstance(children, list):
            raise ValueError(f"{path}.all: must be a list")
        for i, child in enumerate(children):
            _validate_condition(child, depth + 1, f"{path}.all[{i}]")
        return

    if "any" in keys:
        if keys != {"any"}:
            raise ValueError(f"{path}: 'any' node has unexpected keys {sorted(keys)}")
        children = cond["any"]
        if not isinstance(children, list):
            raise ValueError(f"{path}.any: must be a list")
        for i, child in enumerate(children):
            _validate_condition(child, depth + 1, f"{path}.any[{i}]")
        return

    if "not" in keys:
        if keys != {"not"}:
            raise ValueError(f"{path}: 'not' node has unexpected keys {sorted(keys)}")
        _validate_condition(cond["not"], depth + 1, f"{path}.not")
        return

    if "fact" in keys and "op" in keys:
        extra = keys - {"fact", "op", "value"}
        if extra:
            raise ValueError(f"{path}: leaf node has unexpected keys {sorted(extra)}")
        fact = cond["fact"]
        op = cond["op"]
        if not isinstance(fact, str) or not fact:
            raise ValueError(f"{path}.fact: must be a non-empty string")
        if op not in VALID_OPS:
            raise ValueError(f"{path}.op: invalid operator {op!r}")

        val = cond.get("value")
        if op in ("gt", "gte", "lt", "lte") and not _is_strict_int(val):
            raise ValueError(f"{path}.value: operator {op!r} requires an integer value, got {val!r}")
        if op in ("in", "not_in") and not isinstance(val, list):
            raise ValueError(f"{path}.value: operator {op!r} requires a list, got {type(val).__name__}")
        if op == "contains_any" and (
            not isinstance(val, list) or not all(isinstance(x, str) for x in val)
        ):
            raise ValueError(f"{path}.value: operator 'contains_any' requires a list of strings")
        return

    raise ValueError(f"{path}: invalid condition shape with keys {sorted(keys)}")


def _validate_then(then: Any, path: str) -> None:
    if not isinstance(then, dict):
        raise TypeError(f"{path}: 'then' must be an object")
    decision = then.get("decision")
    reason = then.get("reason")
    freeze = then.get("freeze", False)
    if decision not in DECISION_WORDS:
        raise ValueError(f"{path}.decision: invalid decision {decision!r}")
    if reason not in REASON_CODES:
        raise ValueError(f"{path}.reason: invalid reason {reason!r}")
    if not isinstance(freeze, bool):
        raise TypeError(f"{path}.freeze: must be a boolean")
    if freeze and decision != "DECLINE":
        raise ValueError(f"{path}.freeze: freeze=true is only allowed on DECLINE rules")


def ruleset_from_compiled(
    version: str,
    default: dict[str, Any],
    rules_with_compiled: list[dict[str, Any]],
) -> RulesetAST:
    """Validate compiled ruleset JSON (RL §1.1) and return a RulesetAST."""
    if not isinstance(version, str):
        raise TypeError("version must be a string")
    if not isinstance(default, dict):
        raise TypeError("default must be an object")
    if default.get("decision") not in DECISION_WORDS:
        raise ValueError(f"default.decision invalid: {default.get('decision')!r}")
    if default.get("reason") not in REASON_CODES:
        raise ValueError(f"default.reason invalid: {default.get('reason')!r}")
    if not isinstance(rules_with_compiled, list):
        raise TypeError("rules_with_compiled must be a list")

    for i, rule in enumerate(rules_with_compiled):
        rpath = f"rules[{i}]"
        if not isinstance(rule, dict):
            raise TypeError(f"{rpath}: rule must be an object")
        if not isinstance(rule.get("id"), str) or not rule["id"]:
            raise ValueError(f"{rpath}.id: must be a non-empty string")
        if not _is_strict_int(rule.get("priority", 0)):
            raise ValueError(f"{rpath}.priority: must be an integer")
        if not isinstance(rule.get("enabled", True), bool):
            raise TypeError(f"{rpath}.enabled: must be a boolean")
        if not isinstance(rule.get("stop", False), bool):
            raise TypeError(f"{rpath}.stop: must be a boolean")
        _validate_condition(rule.get("when"), 1, f"{rpath}.when")
        _validate_then(rule.get("then"), f"{rpath}.then")

    return RulesetAST.model_validate({
        "version": version,
        "default": default,
        "rules": rules_with_compiled,
    })


def placeholder_compiled_rule(rule_meta: dict[str, Any]) -> dict[str, Any]:
    """Build a never-matching compiled rule preserving id/priority/enabled (D11)."""
    return {
        "id": rule_meta["id"],
        "priority": rule_meta.get("priority", 0),
        "enabled": rule_meta.get("enabled", True),
        "when": {"any": []},  # RL §1.3: empty any is always false
        "then": {"decision": "APPROVE", "reason": "NONE", "freeze": False},
        "stop": False,
    }
