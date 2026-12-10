"""Night 0 must pass through the handwritten *and* the Gemini compile path.

The Gemini path is exercised with a scripted fake client that returns the
RL §1.7 JSON, so the test is offline and deterministic but still goes through
the real compiler: cache, verification, budget, and deterministic fallback.

The timing tests cover PS §6.2: a RULES_UPDATE held behind a gap plus a slow
compile must still answer inside the 8 s HTTP budget.
"""

from __future__ import annotations

import asyncio
import json
import re
import time
from pathlib import Path
from typing import Any

import httpx
import pytest

from nightwatch.app import app
from nightwatch.compiler.gemini import GeminiResult
from nightwatch.compiler.gemini_compiler import GeminiCompiler
from nightwatch.session import SessionStore

NIGHT0_PATH = Path("tests/data/Night_Watch_Night_0.json")

#: The RL §1.7 compiled form of the Night 0 rules, as a model would answer.
R_ATO_02 = {
    "id": "R-ATO-02",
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

R_ATO_03 = {
    "id": "R-ATO-03",
    "when": {
        "all": [
            {"fact": "f.failed_logins_45m", "op": "gte", "value": 2},
            {"fact": "f.mins_since_sim_swap", "op": "lte", "value": 60},
        ]
    },
    "then": {"decision": "HOLD", "reason": "ACCOUNT_TAKEOVER", "freeze": False},
    "stop": False,
}

_RULE_ID_RE = re.compile(r'<rule id="([^"]+)">')


class ScriptedGemini:
    """A GeminiClient stand-in that answers with the RL §1.7 JSON.

    It answers the rule id found in the prompt, so any rule id works.
    """

    def __init__(self, delay_s: float = 0.0) -> None:
        self.api_key = "fake-key"
        self.models = ["model-a"]
        self.delay_s = delay_s
        self.calls: list[str] = []
        self._invalid: set[str] = set()

    @property
    def available(self) -> bool:
        return True

    @property
    def usable_models(self) -> list[str]:
        return [m for m in self.models if m not in self._invalid]

    def mark_invalid_model(self, model: str) -> None:
        self._invalid.add(model)

    async def aclose(self) -> None:
        return None

    async def generate_json(
        self,
        system_prompt: str,
        user_prompt: str,
        *,
        model: str,
        deadline: float | None = None,
    ) -> GeminiResult:
        self.calls.append(user_prompt)
        if self.delay_s:
            await asyncio.sleep(self.delay_s)
        match = _RULE_ID_RE.search(user_prompt)
        rule_id = match.group(1) if match else "R-UNKNOWN"
        if rule_id == "R-ATO-03":
            rule = R_ATO_03
        elif rule_id == "R-ATO-02":
            rule = R_ATO_02
        else:
            # Any other rule id: answer with a simple, self-consistent rule
            # so the test can tell a patched rule from an unpatched one.
            rule = {
                "id": rule_id,
                "when": {"all": [{"fact": "event.amount", "op": "gte", "value": 50000}]},
                "then": {"decision": "DECLINE", "reason": "CARD_TESTING", "freeze": False},
                "stop": True,
            }
        return GeminiResult(text=json.dumps({"rules": [rule]}), model=model, latency_ms=1)


def _night0_events() -> list[dict[str, Any]]:
    data = json.loads(NIGHT0_PATH.read_text(encoding="utf-8"))
    return [d["event"] for d in data["deliveries"]]


def _session_start_rules(ev: dict[str, Any]) -> dict[str, Any]:
    return ev["config"]["rules"]


def _rules_update_rules(ev: dict[str, Any]) -> dict[str, Any]:
    return ev["rules"]


def _compiler(client: ScriptedGemini, tmp_path: Path) -> GeminiCompiler:
    return GeminiCompiler(
        client,  # type: ignore[arg-type]
        cache_path=tmp_path / "cache.jsonl",
        system_prompt="SYSTEM",
    )


def _install(compiler: GeminiCompiler) -> Any:
    """Point the session and pipeline modules at `compiler`; return a restorer."""
    import nightwatch.pipeline as pipeline_mod
    import nightwatch.session as session_mod

    orig_session = session_mod.get_compiler
    orig_pipeline = pipeline_mod.get_compiler
    session_mod.get_compiler = lambda: compiler  # type: ignore[assignment]
    pipeline_mod.get_compiler = lambda: compiler  # type: ignore[assignment]

    def _restore() -> None:
        session_mod.get_compiler = orig_session  # type: ignore[assignment]
        pipeline_mod.get_compiler = orig_pipeline  # type: ignore[assignment]

    return _restore


# ---------------------------------------------------------------------------
# Gemini path
# ---------------------------------------------------------------------------


@pytest.mark.anyio
async def test_night0_compiles_through_the_gemini_path(tmp_path: Path) -> None:
    """The Gemini path produces the same Night 0 rules as the handwritten one."""
    client = ScriptedGemini()
    compiler = _compiler(client, tmp_path)

    events = _night0_events()
    ruleset = await compiler.compile_ruleset(_session_start_rules(events[0]))
    assert [r.id for r in ruleset.rules] == ["R-ATO-02"]
    ato02 = ruleset.rules[0]
    assert ato02.when.model_dump() == R_ATO_02["when"]
    assert ato02.then.decision == "DECLINE"
    assert ato02.then.reason == "ACCOUNT_TAKEOVER"
    assert ato02.then.freeze is True
    assert ato02.stop is True

    # The RULES_UPDATE carries the second Night 0 rule.
    ruleset2 = await compiler.compile_ruleset(_rules_update_rules(events[4]))
    assert {r.id for r in ruleset2.rules} == {"R-ATO-02", "R-ATO-03"}
    ato03 = next(r for r in ruleset2.rules if r.id == "R-ATO-03")
    assert ato03.when.model_dump() == R_ATO_03["when"]
    assert ato03.then.decision == "HOLD"
    assert ato03.then.reason == "ACCOUNT_TAKEOVER"
    assert ato03.then.freeze is False
    assert ato03.stop is False

    # The model was actually consulted.
    assert len(client.calls) >= 2


@pytest.mark.anyio
async def test_night0_gemini_path_gives_the_same_decisions(tmp_path: Path) -> None:
    """Drive a whole session through the Gemini compiler and check the HOLD."""
    compiler = _compiler(ScriptedGemini(), tmp_path)
    store = SessionStore()
    store.sessions.clear()
    restore = _install(compiler)
    try:
        for ev in _night0_events():
            ev = dict(ev)
            ev["session_id"] = f"{ev['session_id']}-gemini"
            await store.submit(ev)
    finally:
        restore()

    sess = store.sessions["S-014-gemini"]
    body = sess.responses[6][2]
    assert body["decision"] == "HOLD"
    assert body["reason_codes"] == ["ACCOUNT_TAKEOVER"]
    assert body["matched_rules"] == ["R-ATO-03"]
    assert body["balance_after"] == 65000
    assert body["facts"] == {
        "f.mins_since_sim_swap": 15,
        "counterparty.is_new": True,
        "f.out_count_10m": 0,
        "f.failed_logins_45m": 2,
    }


# ---------------------------------------------------------------------------
# Timing (PS §6.2: the HTTP budget is 8 s)
# ---------------------------------------------------------------------------


@pytest.mark.anyio
async def test_rules_update_behind_a_gap_with_a_slow_compile_answers_in_time(
    tmp_path: Path,
) -> None:
    """A gap plus a 3.9 s compile must still answer under 8 s end to end.

    The TRANSFER (seq 6) arrives before the RULES_UPDATE (seq 5), so it waits
    behind the gap. The update then arrives inside the 1.5 s gap window and
    its 3.9 s compile must not push the transfer past the HTTP budget.
    """
    client = ScriptedGemini(delay_s=3.9)
    compiler = _compiler(client, tmp_path)

    restore = _install(compiler)
    try:
        events = _night0_events()

        # Prime the cache with the SESSION_START rule so only the
        # RULES_UPDATE compile is slow.
        start = dict(events[0])
        sid = f"S-TIMING-{time.time_ns()}"
        start["session_id"] = sid

        transfer = dict(events[5])
        transfer["session_id"] = sid
        update = dict(events[4])
        update["session_id"] = sid

        started = time.monotonic()
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://test",
        ) as api:
            start_response = await api.post("/decide", json=start, timeout=8.0)
            assert start_response.status_code == 200, start_response.json()

            async def send_transfer() -> None:
                response = await api.post("/decide", json=transfer, timeout=8.0)
                assert response.status_code == 200, response.json()
                assert response.json()["decision"] in ("HOLD", "APPROVE", "DECLINE")

            async def send_update() -> None:
                # Arrive inside the 1.5 s gap window (gap_timeout_ms = 1500).
                await asyncio.sleep(0.4)
                response = await api.post("/decide", json=update, timeout=8.0)
                assert response.status_code == 200, response.json()

            await asyncio.gather(send_transfer(), send_update())
            elapsed = time.monotonic() - started
    finally:
        restore()

    assert elapsed < 8.0, f"the whole exchange took {elapsed:.2f}s (budget 8 s)"


@pytest.mark.anyio
async def test_session_start_4_5_second_compile_through_asgi_stays_under_http_budget(
    tmp_path: Path,
) -> None:
    compiler = _compiler(ScriptedGemini(delay_s=4.5), tmp_path)
    restore = _install(compiler)
    event = dict(_night0_events()[0])
    event["session_id"] = f"S-START-BUDGET-{time.time_ns()}"
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://test",
        ) as api:
            started = time.monotonic()
            response = await api.post("/decide", json=event, timeout=8.0)
            elapsed = time.monotonic() - started
        assert response.status_code == 200, response.json()
        assert response.json()["decision"] == "ACK"
        assert elapsed < 8.0, f"SESSION_START took {elapsed:.2f}s (budget 8 s)"
        assert compiler.stats.pattern_fallbacks == 1
        assert compiler.stats.late_patches == 0
    finally:
        restore()


@pytest.mark.anyio
async def test_a_very_slow_compile_uses_fallback_without_late_patching(
    tmp_path: Path,
) -> None:
    """A 6 s compile must answer under 8 s with placeholders, then patch later."""
    client = ScriptedGemini(delay_s=6.0)
    compiler = _compiler(client, tmp_path)

    store = SessionStore()
    store.sessions.clear()
    restore = _install(compiler)
    try:
        events = _night0_events()
        start = dict(events[0])
        start["session_id"] = "S-SLOW"
        await store.submit(start)
        sess = store.sessions["S-SLOW"]

        update = dict(events[4])
        update["session_id"] = "S-SLOW"

        started = time.monotonic()
        status, body = await store.submit(update)
        elapsed = time.monotonic() - started
        assert status == 200
        assert body["decision"] == "ACK"

        patched = sess.ruleset.rules
        assert any(
            r.id == "R-ATO-03" and r.then.decision == "HOLD" for r in patched
        ), [r.id for r in patched]
        assert compiler.stats.late_patches == 0
    finally:
        restore()

    assert elapsed < 8.0, f"the RULES_UPDATE took {elapsed:.2f}s (budget 8 s)"


@pytest.mark.anyio
async def test_a_slow_rule_uses_fallback_before_deadline_without_late_patch(
    tmp_path: Path,
) -> None:
    """The provider request is bounded; a readable rule finishes deterministically."""
    client = ScriptedGemini(delay_s=4.5)
    compiler = _compiler(client, tmp_path)

    store = SessionStore()
    store.sessions.clear()
    restore = _install(compiler)
    try:
        events = _night0_events()
        start = dict(events[0])
        start["session_id"] = "S-STALE"
        await store.submit(start)
        sess = store.sessions["S-STALE"]

        # A ruleset whose compile is slow enough to miss its budget.
        slow_rules = {
            "version": "R-slow",
            "default": {"decision": "APPROVE", "reason": "NONE"},
            "rules": [
                {
                    "id": "R-SLOW",
                    "priority": 10,
                    "enabled": True,
                    "text": (
                        "If the amount is 50000 Taka or more, decline it as card testing "
                        "and don't check any further rules."
                    ),
                },
            ],
        }

        async def do_slow() -> None:
            await store.submit(
                {
                    "session_id": "S-STALE",
                    "seq": 2,
                    "type": "RULES_UPDATE",
                    "ts": start["ts"],
                    "received_at": start["received_at"],
                    "rules": slow_rules,
                }
            )

        task = asyncio.create_task(do_slow())
        await asyncio.sleep(0.1)
        await task

        assert any(
            r.id == "R-SLOW" and r.then.reason == "CARD_TESTING"
            for r in sess.ruleset.rules
        ), [r.model_dump() for r in sess.ruleset.rules]
        assert compiler.stats.late_patches == 0
    finally:
        restore()
