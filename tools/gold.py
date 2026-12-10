"""Build the gold set: (rule text, expected AST) pairs for measuring the compiler.

Two sources:

1. **Generated** - a seeded random generator builds a random AST over the real
   keyword table, then `tools/desk_speaker.py` renders it as the kind of
   English the desk speaks. The AST is the expected answer by construction.
2. **Adversarial** - hand-written items taken from the spec's traps (bool vs
   number, the string "7000", empty lists, "it is not the case that" over a
   nested group, contains_any ignoring case, negative numbers, Bangla quoted
   text, and every decoy feature family).

`ast_equal` defines exact equality: same-type nested all/all and any/any are
flattened, and all/any children are sorted by their canonical JSON - but the
order of an `in`/`not_in` list is significant, because the desk says every
element in order.
"""

from __future__ import annotations

import json
import random
from pathlib import Path
from typing import Any

from nightwatch.compiler.loader import MAX_NESTING_DEPTH
from nightwatch.rules.keywords import (
    EVENT_FIELDS,
    FACT_TYPES,
    FEATURE_SPECS,
)

GOLD_PATH = Path("tests/data/gold_rules.jsonl")

#: Facts a random leaf may use, with a value of the right type.
_LEAF_POOL: list[tuple[str, Any]] = [
    ("event.amount", 5000),
    ("event.customer.segment", "ELDERLY"),
    ("event.customer.age_band", "60+"),
    ("event.rail", "RTGS"),
    ("event.entry_mode", "ONLINE"),
    ("event.merchant.category", "GROCERY"),
    ("event.geo", "Dhaka"),
    ("event.memo", "Cash"),
    ("event.success", False),
    ("account.balance", 20000),
    ("txn.hour", 22),
    ("txn.geo_is_home", True),
    ("txn.amount_pct_of_monthly_avg", 150),
    ("counterparty.is_new", True),
    ("counterparty.first_seen_days", 30),
    ("counterparty.confirmed_fraud", False),
    ("counterparty.mins_since_beneficiary_add", 5),
]

#: Features grouped by the kind of comparison they take.
_INT_FEATURES = [
    name for name, spec in sorted(FEATURE_SPECS.items()) if FACT_TYPES.get(name) == "int"
]
_BOOL_FEATURES = [
    name for name, spec in sorted(FEATURE_SPECS.items()) if FACT_TYPES.get(name) == "bool"
]
_STR_FEATURES = [
    name for name, spec in sorted(FEATURE_SPECS.items()) if FACT_TYPES.get(name) == "str"
]

_ENUM_LEAF_POOL = [
    ("event.customer.segment", "STUDENT"),
    ("event.customer.segment", "SALARIED"),
    ("event.customer.segment", "BUSINESS"),
    ("event.customer.segment", "ELDERLY"),
    ("event.customer.segment", "EXPAT_FAMILY"),
    ("event.customer.segment", "GENERAL"),
    ("event.customer.age_band", "18-25"),
    ("event.customer.age_band", "26-35"),
    ("event.customer.age_band", "36-45"),
    ("event.customer.age_band", "46-59"),
    ("event.customer.age_band", "60+"),
    ("event.rail", "NPSB"),
    ("event.rail", "BEFTN"),
    ("event.rail", "RTGS"),
    ("event.rail", "INTERNAL"),
    ("event.entry_mode", "ONLINE"),
    ("event.entry_mode", "POS"),
    ("event.verdict", "FRAUD"),
    ("event.verdict", "LEGIT"),
    ("event.method", "SMS_OTP"),
    ("event.method", "CALL_CENTER"),
]


def canonical(node: Any) -> Any:
    """Canonical form of a condition tree for comparison.

    - all/all and any/any nesting is flattened.
    - all/any children are sorted by their canonical JSON.
    - a group holding a single child is the same as that child.
    - `in`/`not_in` list order is significant and is preserved.
    """
    if isinstance(node, list):
        return sorted((canonical(c) for c in node), key=_sort_key)
    if not isinstance(node, dict):
        return node
    if "fact" in node and "op" in node:
        out: dict[str, Any] = {"fact": node["fact"], "op": node["op"]}
        if "value" in node:
            out["value"] = canonical_value(node["value"])
        return out
    if "all" in node:
        children = _flatten(node["all"], "all")
        if not children:
            return {"all": []}
        if len(children) == 1:
            return canonical(children[0])
        return {"all": sorted((canonical(c) for c in children), key=_sort_key)}
    if "any" in node:
        children = _flatten(node["any"], "any")
        if not children:
            return {"any": []}
        if len(children) == 1:
            return canonical(children[0])
        return {"any": sorted((canonical(c) for c in children), key=_sort_key)}
    if "not" in node:
        return {"not": canonical(node["not"])}
    return node


def canonical_rule(node: Any) -> Any:
    """Canonical form of a condition tree, with a bare leaf widened to `all`.

    A single condition may be written as a bare leaf or as an `all` holding
    one child. The two mean exactly the same thing, so they are canonicalised
    to the same shape before comparison.
    """
    out = canonical(node)
    if isinstance(out, dict) and "fact" in out and "op" in out:
        return {"all": [out]}
    return out


def canonical_value(value: Any) -> Any:
    """Canonical form of a leaf value (lists keep their order)."""
    if isinstance(value, list):
        return [canonical_value(v) for v in value]
    return value


def _flatten(children: list[Any], key: str) -> list[Any]:
    """Flatten same-type nested groups (all inside all, any inside any)."""
    out: list[Any] = []
    for child in children:
        if isinstance(child, dict) and set(child.keys()) == {key}:
            out.extend(_flatten(child[key], key))
        else:
            out.append(child)
    return out


def _sort_key(node: Any) -> str:
    return json.dumps(node, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def ast_equal(a: Any, b: Any) -> bool:
    """Exact equality of two compiled rules (or condition trees)."""
    return _sort_key(canonical_rule(a)) == _sort_key(canonical_rule(b))


# ---------------------------------------------------------------------------
# Random AST generation
# ---------------------------------------------------------------------------


def _random_int_leaf(rng: random.Random) -> dict[str, Any]:
    """A leaf comparing a numeric fact."""
    if rng.random() < 0.55:
        fact = rng.choice(_INT_FEATURES)
    else:
        fact = rng.choice([f for f, _ in _LEAF_POOL if FACT_TYPES.get(f) == "int"])
    op = rng.choice(["gt", "gte", "lt", "lte", "eq", "neq"])
    value = rng.choice([1, 2, 3, 5, 10, 15, 20, 25, 30, 45, 60, 90, 100, 500, 1000, 5000, 10000, 50000])
    if op in ("gt", "gte") and value < 1:
        value = 1
    return {"fact": fact, "op": op, "value": value}


def _random_bool_leaf(rng: random.Random) -> dict[str, Any]:
    """A leaf comparing a boolean fact."""
    fact = rng.choice(_BOOL_FEATURES + [f for f, _ in _LEAF_POOL if FACT_TYPES.get(f) == "bool"])
    op = rng.choice(["eq", "neq"])
    return {"fact": fact, "op": op, "value": rng.choice([True, False])}


def _random_enum_leaf(rng: random.Random) -> dict[str, Any]:
    """A leaf comparing an enum-valued fact."""
    fact, value = rng.choice(_ENUM_LEAF_POOL)
    op = rng.choice(["eq", "neq", "in", "not_in"])
    if op == "eq":
        return {"fact": fact, "op": "eq", "value": value}
    if op == "neq":
        return {"fact": fact, "op": "neq", "value": value}
    pool = [v for f, v in _ENUM_LEAF_POOL if f == fact]
    picked = rng.sample(pool, k=min(len(pool), rng.randint(1, 3)))
    return {"fact": fact, "op": op, "value": picked}


def _random_text_leaf(rng: random.Random) -> dict[str, Any]:
    """A leaf comparing a text fact (quoted or contains_any)."""
    fact = rng.choice(_STR_FEATURES + [f for f, _ in _LEAF_POOL if FACT_TYPES.get(f) == "str"])
    words = ["Cash", "GROCERY", "ELECTRICITY", "BD", "ঢাকা", "Gift", "Fuel"]
    if rng.random() < 0.5:
        word = rng.choice(words)
        return {"fact": fact, "op": "eq", "value": word}
    picked = rng.sample(words, k=rng.randint(1, 3))
    return {"fact": fact, "op": "contains_any", "value": picked}


def _random_missing_leaf(rng: random.Random) -> dict[str, Any]:
    """A leaf testing for a missing value."""
    fact = rng.choice(
        list(_INT_FEATURES)
        + list(_BOOL_FEATURES)
        + list(_STR_FEATURES)
        + sorted(EVENT_FIELDS)
    )
    return {"fact": fact, "op": "is_missing", "value": None}


def _random_leaf(rng: random.Random) -> dict[str, Any]:
    """A random leaf of any kind."""
    roll = rng.random()
    if roll < 0.34:
        return _random_int_leaf(rng)
    if roll < 0.50:
        return _random_enum_leaf(rng)
    if roll < 0.70:
        return _random_text_leaf(rng)
    if roll < 0.85:
        return _random_bool_leaf(rng)
    return _random_missing_leaf(rng)


def _random_condition(rng: random.Random, depth: int = 1) -> dict[str, Any]:
    """Build a random condition within the published loader depth limit."""
    if depth >= 4 or rng.random() < 0.45:
        return _random_leaf(rng)
    kind = rng.choice(["all", "any"])
    size = rng.randint(1, 3)
    children = [_random_condition(rng, depth + 1) for _ in range(size)]
    if rng.random() < 0.22:
        children = [{"not": rng.choice(children)}]
    condition = {kind: children}
    if depth + _condition_depth(condition) - 1 > MAX_NESTING_DEPTH:
        return _random_leaf(rng)
    return condition


def _condition_depth(node: dict[str, Any]) -> int:
    """Return structural condition depth, counting groups and `not` wrappers."""
    if "fact" in node and "op" in node:
        return 1
    if "not" in node:
        return 1 + _condition_depth(node["not"])
    children = node.get("all", node.get("any", []))
    return 1 + max((_condition_depth(child) for child in children), default=0)


_DECISIONS = ["APPROVE", "HOLD", "DECLINE"]
_REASONS = [
    "ACCOUNT_TAKEOVER",
    "MULE_ACTIVITY",
    "SOCIAL_ENGINEERING_SCAM",
    "CARD_TESTING",
    "DORMANT_REACTIVATION",
    "NONE",
]


def random_rule(rng: random.Random) -> dict[str, Any]:
    """A random compiled rule."""
    decision = rng.choice(_DECISIONS)
    reason = "NONE" if decision == "APPROVE" else rng.choice([r for r in _REASONS if r != "NONE"])
    return {
        "id": f"R-{rng.randint(1, 999):03d}",
        "priority": rng.choice([10, 20, 30]),
        "enabled": True,
        "when": _random_condition(rng),
        "then": {
            "decision": decision,
            "reason": reason,
            "freeze": decision == "DECLINE" and rng.random() < 0.5,
        },
        "stop": rng.random() < 0.5,
    }


# ---------------------------------------------------------------------------
# Adversarial hand-written items (the spec's traps)
# ---------------------------------------------------------------------------

ADVERSARIAL: list[dict[str, Any]] = [
    {
        "note": "bool vs number: the desk names the type",
        "text": "If the login worked is the number 1, decline it as card testing and keep checking "
        "the rest.",
        "expected": {
            "id": "R-ADV-01",
            "when": {"all": [{"fact": "event.success", "op": "eq", "value": 1}]},
            "then": {"decision": "DECLINE", "reason": "CARD_TESTING", "freeze": False},
            "stop": False,
        },
    },
    {
        "note": "string vs number: the desk names the type",
        "text": 'If the customer\'s own account at the bank is the string "7000", hold it for the '
        "analysts as a dormant reactivation and keep checking the rest.",
        "expected": {
            "id": "R-ADV-02",
            "when": {"all": [{"fact": "event.account_id", "op": "eq", "value": "7000"}]},
            "then": {"decision": "HOLD", "reason": "DORMANT_REACTIVATION", "freeze": False},
            "stop": False,
        },
    },
    {
        "note": "empty in-list",
        "text": "If the transfer rail is one of an empty list of values, which is never true, "
        "approve it with no fraud reason and keep checking the rest.",
        "expected": {
            "id": "R-ADV-03",
            "when": {"all": [{"fact": "event.rail", "op": "in", "value": []}]},
            "then": {"decision": "APPROVE", "reason": "NONE", "freeze": False},
            "stop": False,
        },
    },
    {
        "note": "not over a nested group",
        "text": "It is not the case that both the amount of this event is more than 100000 Taka and "
        "the number of outgoing payments (transfers, MFS cash-outs, card payments or bill payments) "
        "from the same account in the 30 minutes before this one is 2 or more; decline it as mule "
        "activity and keep checking the rest.",
        "expected": {
            "id": "R-ADV-04",
            "when": {
                "not": {
                    "all": [
                        {"fact": "event.amount", "op": "gt", "value": 100000},
                        {"fact": "f.out_count_30m", "op": "gte", "value": 2},
                    ]
                }
            },
            "then": {"decision": "DECLINE", "reason": "MULE_ACTIVITY", "freeze": False},
            "stop": False,
        },
    },
    {
        "note": "contains_any ignores case",
        "text": 'If the free text the customer wrote contains any of these, ignoring case: "Cash", '
        '"Grocery", hold it for the analysts as mule activity and keep checking the rest.',
        "expected": {
            "id": "R-ADV-05",
            "when": {
                "all": [
                    {
                        "fact": "event.memo",
                        "op": "contains_any",
                        "value": ["Cash", "Grocery"],
                    }
                ]
            },
            "then": {"decision": "HOLD", "reason": "MULE_ACTIVITY", "freeze": False},
            "stop": False,
        },
    },
    {
        "note": "negative number",
        "text": "If the amount of this event is -5 or less, approve it with no fraud reason and "
        "keep checking the rest.",
        "expected": {
            "id": "R-ADV-06",
            "when": {"all": [{"fact": "event.amount", "op": "lte", "value": -5}]},
            "then": {"decision": "APPROVE", "reason": "NONE", "freeze": False},
            "stop": False,
        },
    },
    {
        "note": "Bangla quoted text",
        "text": 'If the free text the customer wrote is exactly "ঢাকা ট্রানজিট", decline it as a '
        "social engineering scam and don't check any further rules.",
        "expected": {
            "id": "R-ADV-07",
            "when": {"all": [{"fact": "event.memo", "op": "eq", "value": "ঢাকা ট্রানজিট"}]},
            "then": {
                "decision": "DECLINE",
                "reason": "SOCIAL_ENGINEERING_SCAM",
                "freeze": False,
            },
            "stop": True,
        },
    },
    {
        "note": "decoy: out_cnt_60m is not out_count_60m",
        "text": "If the number of outgoing payments (transfers, MFS cash-outs, card payments or bill "
        "payments) from the same account in the 60 minutes before this one is 3 or more, decline "
        "it as mule activity and keep checking the rest.",
        "expected": {
            "id": "R-ADV-08",
            "when": {"all": [{"fact": "f.out_cnt_60m", "op": "gte", "value": 3}]},
            "then": {"decision": "DECLINE", "reason": "MULE_ACTIVITY", "freeze": False},
            "stop": False,
        },
    },
    {
        "note": "decoy: failed_25m is not failed_logins_25m",
        "text": "If the number of failed logins of the same customer in the 25 minutes before this "
        "one is 2 or more, decline it as an account takeover and keep checking the rest.",
        "expected": {
            "id": "R-ADV-09",
            "when": {"all": [{"fact": "f.failed_25m", "op": "gte", "value": 2}]},
            "then": {
                "decision": "DECLINE",
                "reason": "ACCOUNT_TAKEOVER",
                "freeze": False,
            },
            "stop": False,
        },
    },
    {
        "note": "decoy: cashouts_10m is account-based, cash_count_60m is customer-based",
        "text": "If the number of MFS cash-outs of the same account in the 10 minutes before this "
        "one is 1 or more, hold it for the analysts as card testing and keep checking the rest.",
        "expected": {
            "id": "R-ADV-10",
            "when": {"all": [{"fact": "f.cashouts_10m", "op": "gte", "value": 1}]},
            "then": {"decision": "HOLD", "reason": "CARD_TESTING", "freeze": False},
            "stop": False,
        },
    },
    {
        "note": "decoy: senders_15m counts the current event",
        "text": "If the number of different accounts that sent money to the same payee account in "
        "the 15 minutes before this one, counting this one too, is 2 or more, decline it as mule "
        "activity and keep checking the rest.",
        "expected": {
            "id": "R-ADV-11",
            "when": {"all": [{"fact": "f.senders_15m", "op": "gte", "value": 2}]},
            "then": {"decision": "DECLINE", "reason": "MULE_ACTIVITY", "freeze": False},
            "stop": False,
        },
    },
    {
        "note": "decoy: payers_60m does NOT count the current event",
        "text": "If the number of different accounts that sent money to the same payee account in "
        "the 60 minutes before this one is 2 or more, decline it as mule activity and keep "
        "checking the rest.",
        "expected": {
            "id": "R-ADV-12",
            "when": {"all": [{"fact": "f.payers_60m", "op": "gte", "value": 2}]},
            "then": {"decision": "DECLINE", "reason": "MULE_ACTIVITY", "freeze": False},
            "stop": False,
        },
    },
    {
        "note": "decoy: out_sum_30m_inc counts the current event",
        "text": "If the total amount of outgoing payments (transfers, MFS cash-outs, card "
        "payments or bill payments) from the same account in the 30 minutes before this one, "
        "counting this one too, is 10000 or more, decline it as mule activity and keep checking "
        "the rest.",
        "expected": {
            "id": "R-ADV-13",
            "when": {"all": [{"fact": "f.out_sum_30m_inc", "op": "gte", "value": 10000}]},
            "then": {"decision": "DECLINE", "reason": "MULE_ACTIVITY", "freeze": False},
            "stop": False,
        },
    },
    {
        "note": "decoy: card_max_120m counts the current event, card_max_30m does not",
        "text": "If the largest card payment amount of the same card in the 120 minutes before "
        "this one, counting this one too, is 5000 or more, hold it for the analysts as card "
        "testing and keep checking the rest.",
        "expected": {
            "id": "R-ADV-14",
            "when": {"all": [{"fact": "f.card_max_120m", "op": "gte", "value": 5000}]},
            "then": {"decision": "HOLD", "reason": "CARD_TESTING", "freeze": False},
            "stop": False,
        },
    },
    {
        "note": "unknown concept and an unknown window",
        "text": "If the number of failed logins of the same customer in the 90 minutes before this "
        "one is 2 or more, decline it as an account takeover and keep checking the rest.",
        "expected": {
            "id": "R-ADV-15",
            "when": {"all": [{"fact": "unknown.failed_logins_90m", "op": "gte", "value": 2}]},
            "then": {
                "decision": "DECLINE",
                "reason": "ACCOUNT_TAKEOVER",
                "freeze": False,
            },
            "stop": False,
        },
    },
]


def build_gold(count: int = 300, seed: int = 20270101) -> list[dict[str, Any]]:
    """Build the gold set: generated items plus the adversarial ones."""
    import sys

    sys.path.insert(0, str(Path(__file__).parent))
    from desk_speaker import speak_rule

    rng = random.Random(seed)
    items: list[dict[str, Any]] = []

    # The adversarial items first, so they are never crowded out.
    for adv in ADVERSARIAL:
        items.append(
            {
                "note": adv["note"],
                "text": adv["text"],
                "expected_ast": adv["expected"],
                "source": "adversarial",
            }
        )

    # Generated items. Every feature must appear at least once.
    features = sorted(FEATURE_SPECS)
    per_feature = max(1, (count - len(items)) // max(1, len(features)))
    for feature in features:
        for _ in range(per_feature):
            rule = _rule_using_feature(feature, rng)
            items.append(
                {
                    "note": f"generated for {feature}",
                    "text": speak_rule(rule, rng),
                    "expected_ast": rule,
                    "source": "generated",
                }
            )

    # Fill the rest with fully random rules.
    while len(items) < count:
        rule = random_rule(rng)
        items.append(
            {
                "note": "generated random",
                "text": speak_rule(rule, rng),
                "expected_ast": rule,
                "source": "generated",
            }
        )

    return items[:count]


def _rule_using_feature(feature: str, rng: random.Random) -> dict[str, Any]:
    """A rule whose condition is a single leaf on the given feature."""
    fact_type = FACT_TYPES.get(feature, "int")
    if fact_type == "int":
        leaf: dict[str, Any] = {
            "fact": feature,
            "op": rng.choice(["gte", "gt", "lte", "lt", "eq"]),
            "value": rng.choice([1, 2, 3, 5, 10, 20, 30, 60, 100]),
        }
    elif fact_type == "bool":
        leaf = {"fact": feature, "op": "eq", "value": True}
    else:
        leaf = {"fact": feature, "op": "eq", "value": rng.choice(["Cash", "GROCERY", "BD"])}

    decision = rng.choice(["HOLD", "DECLINE"])
    reason = rng.choice([r for r in _REASONS if r != "NONE"])
    return {
        "id": f"R-{rng.randint(1, 999):03d}",
        "priority": 10,
        "enabled": True,
        "when": {"all": [leaf]},
        "then": {"decision": decision, "reason": reason, "freeze": False},
        "stop": rng.random() < 0.5,
    }


def write_gold(path: Path = GOLD_PATH, count: int = 300, seed: int = 20270101) -> int:
    """Write the gold set as JSONL. Returns the number of items."""
    items = build_gold(count=count, seed=seed)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as fh:
        for item in items:
            fh.write(json.dumps(item, ensure_ascii=False) + "\n")
    return len(items)


__all__ = [
    "ADVERSARIAL",
    "GOLD_PATH",
    "ast_equal",
    "build_gold",
    "canonical",
    "canonical_rule",
    "random_rule",
    "write_gold",
]
