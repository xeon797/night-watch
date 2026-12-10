"""Tests for compiler protocol, HandwrittenCompiler, and ruleset_from_compiled."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from nightwatch.compiler import HandwrittenCompiler, get_compiler, ruleset_from_compiled


@pytest.mark.anyio
async def test_handwritten_compiler_night0() -> None:
    night0 = json.loads(Path("tests/data/Night_Watch_Night_0.json").read_text(encoding="utf-8"))
    r1_raw = night0["deliveries"][0]["event"]["config"]["rules"]
    r2_raw = night0["deliveries"][4]["event"]["rules"]

    compiler = get_compiler()
    assert isinstance(compiler, HandwrittenCompiler)

    ast1 = await compiler.compile_ruleset(r1_raw)
    assert ast1.version == "R-1"
    assert len(ast1.rules) == 1
    assert ast1.rules[0].id == "R-ATO-02"
    assert ast1.rules[0].then.freeze is True
    assert ast1.rules[0].stop is True

    ast2 = await compiler.compile_ruleset(r2_raw)
    assert ast2.version == "R-2"
    assert [r.id for r in ast2.rules] == ["R-ATO-02", "R-ATO-03"]


@pytest.mark.anyio
async def test_unknown_rule_degrades_to_placeholder() -> None:
    compiler = HandwrittenCompiler()
    ast = await compiler.compile_ruleset({
        "version": "R-unk",
        "default": {"decision": "HOLD", "reason": "MULE_ACTIVITY"},
        "rules": [
            {"id": "R-X", "priority": 5, "enabled": True, "text": "Some unknown text."}
        ],
    })
    assert ast.version == "R-unk"
    assert ast.default.decision == "HOLD"
    assert len(ast.rules) == 1
    assert ast.rules[0].id == "R-X"
    assert ast.rules[0].priority == 5
    assert ast.rules[0].stop is False


def test_loader_rejects_excess_nesting_and_invalid_ops() -> None:
    # Depth 6: not -> not -> not -> not -> not -> leaf
    deep: dict = {"fact": "event.amount", "op": "gt", "value": 10}
    for _ in range(5):
        deep = {"not": deep}
    with pytest.raises(ValueError, match="nesting depth"):
        ruleset_from_compiled(
            "R-1",
            {"decision": "APPROVE", "reason": "NONE"},
            [
                {
                    "id": "R-1",
                    "priority": 1,
                    "enabled": True,
                    "when": deep,
                    "then": {"decision": "HOLD", "reason": "CARD_TESTING"},
                    "stop": False,
                }
            ],
        )

    with pytest.raises(ValueError, match="invalid operator"):
        ruleset_from_compiled(
            "R-1",
            {"decision": "APPROVE", "reason": "NONE"},
            [
                {
                    "id": "R-1",
                    "priority": 1,
                    "enabled": True,
                    "when": {"fact": "event.amount", "op": "regex", "value": ".*"},
                    "then": {"decision": "HOLD", "reason": "CARD_TESTING"},
                    "stop": False,
                }
            ],
        )

    with pytest.raises(ValueError, match="freeze=true"):
        ruleset_from_compiled(
            "R-1",
            {"decision": "APPROVE", "reason": "NONE"},
            [
                {
                    "id": "R-1",
                    "priority": 1,
                    "enabled": True,
                    "when": {"any": []},
                    "then": {"decision": "HOLD", "reason": "CARD_TESTING", "freeze": True},
                    "stop": False,
                }
            ],
        )
