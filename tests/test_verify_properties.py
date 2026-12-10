"""Seeded compiler-verifier properties over desk-rendered valid rules."""

from __future__ import annotations

import copy
import random
from collections import Counter
from typing import Any

from nightwatch.compiler.verify import verify
from tools.desk_speaker import speak_rule
from tools.gold import ast_equal, random_rule


def _depth(node: Any) -> int:
    if "fact" in node and "op" in node:
        return 1
    if "not" in node:
        return 1 + _depth(node["not"])
    children = node.get("all", node.get("any", []))
    return 1 + max((_depth(child) for child in children), default=0)


def _case(kind: str, rng: random.Random) -> tuple[dict[str, Any], str, dict[str, Any]]:
    original = random_rule(rng)
    if kind != "outcome":
        while _depth(original["when"]) >= 5:
            original = random_rule(rng)
    if kind == "feature_decoy":
        def has_120_minute_fact(node: Any) -> bool:
            if not isinstance(node, dict):
                return False
            if node.get("fact") == "f.card_max_120m":
                return True
            return any(
                has_120_minute_fact(child)
                for key in ("all", "any")
                for child in node.get(key, [])
            ) or ("not" in node and has_120_minute_fact(node["not"]))

        while has_120_minute_fact(original["when"]):
            original = random_rule(rng)
    if kind == "outcome":
        text = speak_rule(original, rng)
        mutated = copy.deepcopy(original)
        mutated["then"]["decision"] = (
            "APPROVE" if original["then"]["decision"] != "APPROVE" else "DECLINE"
        )
        return original, text, mutated

    targets: dict[str, Any] = {
        "number": {"fact": "event.amount", "op": "gte", "value": 50000},
        "string": {"fact": "event.memo", "op": "eq", "value": "Cash"},
        "feature_decoy": {"fact": "f.card_max_120m", "op": "gte", "value": 3},
        "operator": {"fact": "event.amount", "op": "gte", "value": 50000},
        "group": {
            "all": [
                {"fact": "event.amount", "op": "gt", "value": 100},
                {"fact": "account.balance", "op": "gte", "value": 5000},
            ]
        },
        "not": {"not": {"fact": "event.amount", "op": "gte", "value": 50000}},
    }
    original["when"] = {"all": [original["when"], targets[kind]]}
    text = speak_rule(original, rng)
    mutated = copy.deepcopy(original)
    target = mutated["when"]["all"][-1]
    if kind == "number":
        target["value"] += 1
    elif kind == "string":
        target["value"] = "Gash"
    elif kind == "feature_decoy":
        target["fact"] = "f.card_max_30m"
    elif kind == "operator":
        target["op"] = "gt"
    elif kind == "group":
        target["any"] = target.pop("all")
    elif kind == "not":
        mutated["when"]["all"][-1] = target["not"]
    return original, text, mutated


def test_500_correct_generated_rules_have_no_verifier_errors() -> None:
    rng = random.Random(20271227)
    for index in range(500):
        rule = random_rule(rng)
        text = speak_rule(rule, rng)
        report = verify(text, rule)
        assert report.errors == [], f"seeded rule {index}: {report.errors}; text={text!r}"


def test_500_mutations_are_rejected_or_corrected_by_verifier() -> None:
    kinds = (
        ["number"] * 72
        + ["string"] * 72
        + ["feature_decoy"] * 72
        + ["operator"] * 71
        + ["group"] * 71
        + ["not"] * 71
        + ["outcome"] * 71
    )
    rng = random.Random(20271228)
    rng.shuffle(kinds)
    caught: Counter[str] = Counter()
    totals: Counter[str] = Counter()

    for index, kind in enumerate(kinds):
        original, text, mutated = _case(kind, rng)
        clean = verify(text, original)
        assert clean.errors == [], f"base rule {index} ({kind}): {clean.errors}; {text!r}"
        report = verify(text, mutated)
        corrected = ast_equal(report.fixed, original)
        equivalent = ast_equal(mutated, original)
        assert report.errors or equivalent or corrected, (
            f"uncaught {kind} mutation at case {index}: "
            f"errors={report.errors}; text={text!r}; mutation={mutated!r}"
        )
        caught[kind] += bool(report.errors or corrected or equivalent)
        totals[kind] += 1

    for kind in sorted(totals):
        print(f"verifier mutation {kind}: {caught[kind]}/{totals[kind]} (100.0%)")
