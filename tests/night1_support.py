"""Shared test-only Night 1 compiler and ASGI replay helpers."""

from __future__ import annotations

import asyncio
import copy
import json
from pathlib import Path
from typing import Any

import httpx

from nightwatch.app import app
from nightwatch.compiler import (
    ruleset_from_compiled,
)
from nightwatch.rules.ast import RulesetAST

NIGHT1_PATH = Path("tests/data/Night_Watch_Night_1.json")
RULE_TEXTS = {
    "If the amount is 50000 Taka or more and it's a transfer to a payee this customer has never paid before, decline it as an account takeover and freeze the account, and don't check any further rules.": {
        "when": {
            "all": [
                {"fact": "event.amount", "op": "gte", "value": 50000},
                {"fact": "counterparty.is_new", "op": "eq", "value": True},
            ]
        },
        "then": {"decision": "DECLINE", "reason": "ACCOUNT_TAKEOVER", "freeze": True},
        "stop": True,
    },
    "If the number of outgoing payments (transfers, MFS cash-outs, card payments or bill payments) from the same account in the 10 minutes before this one is 2 or more, hold it for the analysts as mule activity, and keep checking the rest.": {
        "when": {"fact": "f.out_count_10m", "op": "gte", "value": 2},
        "then": {"decision": "HOLD", "reason": "MULE_ACTIVITY", "freeze": False},
        "stop": False,
    },
    "If the amount is more than 20000 Taka, hold it for the analysts as a social engineering scam, and keep checking the rest.": {
        "when": {"fact": "event.amount", "op": "gt", "value": 20000},
        "then": {
            "decision": "HOLD",
            "reason": "SOCIAL_ENGINEERING_SCAM",
            "freeze": False,
        },
        "stop": False,
    },
}


class TableCompiler:
    """Test-only text-to-AST table for the three hand-derived Night 1 rules."""

    async def compile_ruleset(
        self,
        raw: dict[str, Any],
        on_late: Any = None,
        budget_s: float | None = None,
    ) -> RulesetAST:
        compiled: list[dict[str, Any]] = []
        for rule in raw.get("rules", []):
            part = copy.deepcopy(RULE_TEXTS[rule["text"]])
            compiled.append(
                {
                    "id": rule["id"],
                    "priority": rule.get("priority", 0),
                    "enabled": rule.get("enabled", True),
                    **part,
                }
            )
        return ruleset_from_compiled(raw["version"], raw["default"], compiled)

    def prefetch(self, raw: dict[str, Any]) -> None:
        return None


def night_data() -> dict[str, Any]:
    return json.loads(NIGHT1_PATH.read_text(encoding="utf-8"))


def expected_by_seq(data: dict[str, Any]) -> dict[int, dict[str, Any]]:
    return {
        delivery["event"]["seq"]: delivery
        for delivery in data["deliveries"]
    }


def assert_matches_expected(
    results: dict[int, tuple[int, dict[str, Any]]],
    expected: dict[int, dict[str, Any]],
    seqs: list[int] | None = None,
) -> None:
    for seq in seqs or sorted(expected):
        status, body = results[seq]
        delivery = expected[seq]
        assert status == delivery["status"], f"seq={seq}: {body}"
        scored_body = {key: value for key, value in body.items() if key != "explanation"}
        assert scored_body == delivery["body"], f"seq={seq}: {scored_body}"


async def send(
    client: httpx.AsyncClient,
    event: dict[str, Any],
    suffix: str,
) -> tuple[int, dict[str, Any]]:
    payload = copy.deepcopy(event)
    payload["session_id"] = f'{payload["session_id"]}-{suffix}'
    response = await client.post("/decide", json=payload, timeout=8.0)
    return response.status_code, response.json()


async def run_schedule(
    suffix: str,
    schedule: list[int | list[int]],
    *,
    invalid_before: set[int] | None = None,
    late_after: tuple[int, int] | None = None,
) -> tuple[
    dict[int, tuple[int, dict[str, Any]]],
    dict[int, tuple[int, dict[str, Any]]],
    tuple[int, dict[str, Any]] | None,
]:
    data = night_data()
    events = {seq: item["event"] for seq, item in expected_by_seq(data).items()}
    results: dict[int, tuple[int, dict[str, Any]]] = {}
    invalid_results: dict[int, tuple[int, dict[str, Any]]] = {}
    late_result: tuple[int, dict[str, Any]] | None = None
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        for step in schedule:
            if isinstance(step, int):
                if invalid_before and step in invalid_before:
                    invalid = copy.deepcopy(events[step])
                    invalid["amount"] = "abc"
                    invalid_results[step] = await send(client, invalid, suffix)
                results[step] = await send(client, events[step], suffix)
                if late_after is not None and step == late_after[0]:
                    missing_seq = late_after[1]
                    await asyncio.sleep(0.11)
                    late_result = await send(client, events[missing_seq], suffix)
                continue

            tasks = []
            for seq in step:
                tasks.append(asyncio.create_task(send(client, events[seq], suffix)))
                await asyncio.sleep(0.01)
            for seq, result in zip(step, await asyncio.gather(*tasks), strict=True):
                results[seq] = result
    return results, invalid_results, late_result
