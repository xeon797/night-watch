"""Seeded ASGI-versus-oracle differential checks."""

from __future__ import annotations

import copy
import logging
import os
from typing import Any

import httpx
import pytest

from nightwatch.app import app, store
from nightwatch.compiler import (
    get_compiler,
    ruleset_from_compiled,
    set_compiler,
)
from tools.fuzz_night import generate_night
from tools.oracle import run as oracle_run

DIFF_FIELDS = (
    "decision",
    "reason_codes",
    "matched_rules",
    "actions",
    "balance_after",
    "facts",
)


class TableCompiler:
    def __init__(self, registry: dict[str, dict[str, Any]]) -> None:
        self.registry = registry

    async def compile_ruleset(
        self,
        raw: dict[str, Any],
        on_late: Any = None,
        budget_s: float | None = None,
    ):
        compiled = []
        for rule in raw.get("rules", []):
            source = self.registry[rule["text"]]
            compiled.append(
                {
                    "id": rule["id"],
                    "priority": rule["priority"],
                    "enabled": rule["enabled"],
                    "when": copy.deepcopy(source["when"]),
                    "then": copy.deepcopy(source["then"]),
                    "stop": source["stop"],
                }
            )
        return ruleset_from_compiled(raw["version"], raw["default"], compiled)

    def prefetch(self, raw: dict[str, Any]) -> None:
        return None


def _compare_seed(
    seed: int,
    events: list[dict[str, Any]],
    actual: dict[int, tuple[int, dict[str, Any]]],
    given_up: set[int],
    processed: list[int],
) -> None:
    by_seq = {event["seq"]: event for event in events}
    ordered_events = [by_seq[seq] for seq in processed]
    expected_bodies = oracle_run(ordered_events, given_up)
    for seq, expected in zip(processed, expected_bodies, strict=True):
        status, body = actual[seq]
        if status != 200:
            pytest.fail(
                f"seed={seed} seq={seq} status={status}\n"
                f"event={by_seq[seq]!r}\n"
                f"oracle={expected!r}\nactual={body!r}\n"
                f"repro: python tools/fuzz_night.py --seed {seed} --dump"
            )
        for field in DIFF_FIELDS:
            if body.get(field) != expected.get(field):
                event = by_seq[seq]
                rule = event.get("rules")
                if event["type"] == "SESSION_START":
                    rule = event["config"]["rules"]
                pytest.fail(
                    f"seed={seed} seq={seq} field={field}\n"
                    f"event={event!r}\nrule={rule!r}\n"
                    f"oracle={expected!r}\nactual={body!r}\n"
                    f"repro: python tools/fuzz_night.py --seed {seed} --dump"
                )


@pytest.mark.anyio
async def test_seeded_nights_match_independent_oracle() -> None:
    fuzz_n = max(1, int(os.environ.get("FUZZ_N", "300")))
    api_logger = logging.getLogger("nightwatch.api")
    old_level = api_logger.level
    api_logger.setLevel(logging.WARNING)
    original_compiler = get_compiler()
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://test",
        ) as client:
            for seed in range(fuzz_n):
                events, registry = generate_night(seed)
                set_compiler(TableCompiler(registry))
                sid = f"S-FUZZ-{seed}"
                actual: dict[int, tuple[int, dict[str, Any]]] = {}
                for event in events:
                    payload = copy.deepcopy(event)
                    payload["session_id"] = sid
                    response = await client.post("/decide", json=payload, timeout=8.0)
                    actual_body = response.json()
                    if response.status_code != 200:
                        pytest.fail(
                            f"seed={seed} seq={event['seq']} status={response.status_code}\n"
                            f"event={event!r}\nactual={actual_body!r}\n"
                            f"repro: python tools/fuzz_night.py --seed {seed} --dump"
                        )
                    actual[event["seq"]] = (response.status_code, actual_body)

                session = store.sessions[sid]
                processed = [seq for kind, seq in session.proc_log if kind == "processed"]
                given_up = {seq for kind, seq in session.proc_log if kind == "given_up"}
                _compare_seed(seed, events, actual, given_up, processed)
    finally:
        set_compiler(original_compiler)
        api_logger.setLevel(old_level)
