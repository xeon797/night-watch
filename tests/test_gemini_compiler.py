"""Tests for the Gemini compiler orchestration (offline; scripted fake model).

Covers caching, single-flight, chunking, retry-with-feedback, model fallback,
hedging, hard compile budgets, deterministic fallback and verifier overrides.
"""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from typing import Any

import pytest

from nightwatch.compiler import _night0_cache_seed
from nightwatch.compiler.gemini import GeminiError, GeminiResult
from nightwatch.compiler.gemini_compiler import (
    MAX_RULES_PER_CHUNK,
    GeminiCompiler,
    cache_key,
)
from nightwatch.compiler.handwritten import _NIGHT0_TEXT_R1_ATO_02
from nightwatch.rules.ast import AnyCondition, LeafCondition

# ---------------------------------------------------------------------------
# A scripted fake Gemini client
# ---------------------------------------------------------------------------


class FakeClient:
    """A GeminiClient stand-in that replays scripted responses."""

    def __init__(
        self,
        responses: list[Any] | None = None,
        *,
        models: list[str] | None = None,
        delay_s: float = 0.0,
    ) -> None:
        self.models = models or ["model-a"]
        self._invalid: set[str] = set()
        self.responses = list(responses or [])
        self.calls: list[dict[str, Any]] = []
        self.delay_s = delay_s
        self.api_key = "fake-key"

    # -- GeminiClient surface --------------------------------------------

    @property
    def available(self) -> bool:
        return bool(self.api_key)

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
        self.calls.append(
            {"model": model, "user_prompt": user_prompt, "system_prompt": system_prompt}
        )
        if self.delay_s:
            await asyncio.sleep(self.delay_s)
        if not self.responses:
            raise GeminiError("no scripted response left", status=500)
        nxt = self.responses.pop(0)
        if isinstance(nxt, Exception):
            raise nxt
        if callable(nxt):
            nxt = nxt(user_prompt)
        return GeminiResult(text=nxt, model=model, latency_ms=1)


# ---------------------------------------------------------------------------
# Fixtures / helpers
# ---------------------------------------------------------------------------

R1_TEXT = (
    "If the customer's SIM was swapped 60 minutes ago or less, and it's a transfer to a payee "
    "they have never paid before, and on top of both of those either the amount is 50000 Taka "
    "or more or the account has already sent 1 or more outgoing payments (transfers, MFS "
    "cash-outs, card payments or bill payments) in the 10 minutes before this one, then decline "
    "it as an account takeover, freeze the account, and don't check any further rules."
)

R1_AST: dict[str, Any] = {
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


def _model_json(*rules: dict[str, Any]) -> str:
    """A model response carrying the given compiled rules."""
    return json.dumps({"rules": list(rules)})


def _raw(rules: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "version": "v-test",
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": rules,
    }


def _compiler(client: FakeClient, tmp_path: Path, **kwargs: Any) -> GeminiCompiler:
    kwargs.setdefault("cache_path", tmp_path / "cache.jsonl")
    kwargs.setdefault("system_prompt", "SYSTEM")
    return GeminiCompiler(client, **kwargs)  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# Cache
# ---------------------------------------------------------------------------


@pytest.mark.anyio
async def test_cache_hit_avoids_the_network(tmp_path: Path) -> None:
    client = FakeClient([_model_json(R1_AST)])
    compiler = _compiler(client, tmp_path)

    ruleset = await compiler.compile_ruleset(
        _raw([{"id": "R-ATO-02", "text": R1_TEXT, "priority": 10}])
    )
    assert len(client.calls) == 1
    assert ruleset.rules[0].then.decision == "DECLINE"

    # Second compile of the same text must be served from the cache.
    ruleset2 = await compiler.compile_ruleset(
        _raw([{"id": "R-ATO-02", "text": R1_TEXT, "priority": 10}])
    )
    assert len(client.calls) == 1
    assert ruleset2.rules[0].then.decision == "DECLINE"
    assert compiler.stats.cache_hits >= 1


@pytest.mark.anyio
async def test_cache_is_persisted_and_reloaded(tmp_path: Path) -> None:
    cache = tmp_path / "cache.jsonl"
    client = FakeClient([_model_json(R1_AST)])
    compiler = _compiler(client, tmp_path, cache_path=cache)
    await compiler.compile_ruleset(_raw([{"id": "R-ATO-02", "text": R1_TEXT}]))

    assert cache.exists()
    lines = [ln for ln in cache.read_text(encoding="utf-8").splitlines() if ln.strip()]
    assert len(lines) == 1
    entry = json.loads(lines[0])
    assert entry["key"] == cache_key(R1_TEXT)

    # A fresh compiler on the same cache file must not call the model.
    client2 = FakeClient([])
    compiler2 = _compiler(client2, tmp_path, cache_path=cache)
    ruleset = await compiler2.compile_ruleset(
        _raw([{"id": "R-ATO-02", "text": R1_TEXT}])
    )
    assert len(client2.calls) == 0
    assert ruleset.rules[0].then.reason == "ACCOUNT_TAKEOVER"


@pytest.mark.anyio
async def test_no_cache_bypasses_reads_and_writes(tmp_path: Path) -> None:
    cache = tmp_path / "cache.jsonl"
    first = _compiler(FakeClient([_model_json(R1_AST)]), tmp_path, cache_path=cache)
    await first.compile_ruleset(_raw([{"id": "R-ATO-02", "text": R1_TEXT}]))
    original = cache.read_text(encoding="utf-8")

    client = FakeClient([_model_json(R1_AST), _model_json(R1_AST)])
    bypass = _compiler(client, tmp_path, cache_path=cache, use_cache=False)
    raw = _raw([{"id": "R-ATO-02", "text": R1_TEXT}])
    await bypass.compile_ruleset(raw)
    await bypass.compile_ruleset(raw)
    assert len(client.calls) == 2
    assert cache.read_text(encoding="utf-8") == original


@pytest.mark.anyio
async def test_night0_seed_is_persisted_and_reused(tmp_path: Path) -> None:
    cache = tmp_path / "cache.jsonl"
    compiler = _compiler(FakeClient([]), tmp_path, cache_path=cache)
    seed = _night0_cache_seed()
    assert cache_key(_NIGHT0_TEXT_R1_ATO_02) in seed
    compiler.seed_cache(seed)
    assert cache.exists()

    client = FakeClient([])
    fresh = _compiler(client, tmp_path, cache_path=cache)
    ruleset = await fresh.compile_ruleset(
        _raw([{"id": "R-ATO-02", "text": _NIGHT0_TEXT_R1_ATO_02}])
    )
    assert not client.calls
    assert ruleset.rules[0].then.decision == "DECLINE"


@pytest.mark.anyio
async def test_unverified_results_are_not_cached(tmp_path: Path) -> None:
    """A bad model candidate is replaced by the exact fallback, never cached."""
    # The text says 50000; the AST says 1. check_numbers reports that as an error.
    broken = {
        "id": "R-1",
        "when": {"all": [{"fact": "event.amount", "op": "gte", "value": 1}]},
        "then": {"decision": "APPROVE", "reason": "NONE", "freeze": False},
        "stop": False,
    }
    text = R1_TEXT
    client = FakeClient([_model_json(broken), _model_json(broken)])
    compiler = _compiler(client, tmp_path)

    ruleset = await compiler.compile_ruleset(_raw([{"id": "R-1", "text": text}]))
    assert ruleset.rules[0].then.decision == "DECLINE"
    assert compiler.stats.pattern_fallbacks == 1
    cache = tmp_path / "cache.jsonl"
    assert not cache.exists() or cache.read_text(encoding="utf-8").strip() == ""


@pytest.mark.anyio
async def test_a_warning_only_result_is_used_but_never_cached(tmp_path: Path) -> None:
    """An unknown fact is rewritten to `unknown.<slug>` (D21): usable, not cached."""
    candidate = {
        "id": "R-1",
        "when": {"all": [{"fact": "f.does_not_exist", "op": "gte", "value": 1}]},
        "then": {"decision": "DECLINE", "reason": "CARD_TESTING", "freeze": False},
        "stop": False,
    }
    client = FakeClient([_model_json(candidate)])
    compiler = _compiler(client, tmp_path)

    ruleset = await compiler.compile_ruleset(
        _raw(
            [
                {
                    "id": "R-1",
                    "text": (
                        "If the score is 1 or more, decline it as card testing and keep "
                        "checking the rest."
                    ),
                }
            ]
        )
    )
    leaf = ruleset.rules[0].when.all[0]
    assert isinstance(leaf, LeafCondition)
    assert leaf.fact == "unknown.does_not_exist"
    # Warnings mean "usable but unverified": never written to the cache.
    cache = tmp_path / "cache.jsonl"
    assert not cache.exists() or cache.read_text(encoding="utf-8").strip() == ""


# ---------------------------------------------------------------------------
# Single-flight
# ---------------------------------------------------------------------------


@pytest.mark.anyio
async def test_single_flight_two_concurrent_compiles_make_one_call(tmp_path: Path) -> None:
    client = FakeClient([_model_json(R1_AST)], delay_s=0.05)
    compiler = _compiler(client, tmp_path)

    raw = _raw([{"id": "R-ATO-02", "text": R1_TEXT}])
    await asyncio.gather(
        compiler.compile_ruleset(raw),
        compiler.compile_ruleset(raw),
    )
    assert len(client.calls) == 1


@pytest.mark.anyio
async def test_prefetch_then_compile_reuses_the_inflight_task(tmp_path: Path) -> None:
    client = FakeClient([_model_json(R1_AST)], delay_s=0.05)
    compiler = _compiler(client, tmp_path)

    raw = _raw([{"id": "R-ATO-02", "text": R1_TEXT}])
    compiler.prefetch(raw)
    await asyncio.sleep(0.01)
    ruleset = await compiler.compile_ruleset(raw)
    assert len(client.calls) == 1
    assert ruleset.rules[0].then.decision == "DECLINE"


# ---------------------------------------------------------------------------
# Retry with feedback / model fallback / hedging
# ---------------------------------------------------------------------------


@pytest.mark.anyio
async def test_retry_with_feedback_on_a_bad_candidate(tmp_path: Path) -> None:
    """The first answer fails verification; the retry prompt carries the errors."""
    bad = {
        "id": "R-ATO-02",
        "when": {"all": [{"fact": "f.mins_since_sim_swap", "op": "lte", "value": 1}]},
        "then": {"decision": "DECLINE", "reason": "ACCOUNT_TAKEOVER", "freeze": True},
        "stop": True,
    }
    client = FakeClient([_model_json(bad), _model_json(R1_AST)])
    compiler = _compiler(client, tmp_path)

    ruleset = await compiler.compile_ruleset(
        _raw([{"id": "R-ATO-02", "text": R1_TEXT}])
    )
    assert len(client.calls) == 2
    assert compiler.stats.retries == 1
    # The retry prompt must mention what went wrong.
    assert "50000" in client.calls[1]["user_prompt"]
    assert ruleset.rules[0].then.decision == "DECLINE"


@pytest.mark.anyio
async def test_falls_back_to_the_second_model(tmp_path: Path) -> None:
    client = FakeClient(
        [
            GeminiError("primary exploded", status=500),
            _model_json(R1_AST),
        ],
        models=["model-a", "model-b"],
    )
    compiler = _compiler(client, tmp_path)

    ruleset = await compiler.compile_ruleset(
        _raw([{"id": "R-ATO-02", "text": R1_TEXT}])
    )
    assert [c["model"] for c in client.calls] == ["model-a", "model-b"]
    assert ruleset.rules[0].then.decision == "DECLINE"
    assert compiler.stats.model_errors == 1


@pytest.mark.anyio
async def test_hedge_path_uses_the_second_model(tmp_path: Path) -> None:
    """When the primary verifies badly and a second model exists, hedge it."""
    bad = {
        "id": "R-ATO-02",
        "when": {"all": [{"fact": "f.mins_since_sim_swap", "op": "lte", "value": 1}]},
        "then": {"decision": "DECLINE", "reason": "ACCOUNT_TAKEOVER", "freeze": True},
        "stop": True,
    }
    client = FakeClient(
        [_model_json(bad), _model_json(R1_AST)],
        models=["model-a", "model-b"],
    )
    compiler = _compiler(client, tmp_path)

    ruleset = await compiler.compile_ruleset(
        _raw([{"id": "R-ATO-02", "text": R1_TEXT}])
    )
    assert compiler.stats.hedges >= 1
    assert "model-b" in [c["model"] for c in client.calls]
    assert ruleset.rules[0].then.decision == "DECLINE"


# ---------------------------------------------------------------------------
# Budgets, placeholders and deterministic fallback
# ---------------------------------------------------------------------------


@pytest.mark.anyio
async def test_budget_expiry_uses_pattern_fallback_without_late_patch(tmp_path: Path) -> None:
    client = FakeClient([_model_json(R1_AST)], delay_s=0.3)
    compiler = _compiler(client, tmp_path)

    patches: list[tuple[str, dict[str, Any]]] = []
    ruleset = await compiler.compile_ruleset(
        _raw([{"id": "R-ATO-02", "text": R1_TEXT}]),
        on_late=lambda rid, compiled: patches.append((rid, compiled)),
        budget_s=0.2,
    )
    await asyncio.sleep(0.5)
    assert ruleset.rules[0].then.decision == "DECLINE"
    assert compiler.stats.pattern_fallbacks == 1
    assert patches == []
    assert compiler.stats.late_patches == 0


@pytest.mark.anyio
async def test_timeout_does_not_leave_provider_work_running(tmp_path: Path) -> None:
    client = FakeClient([_model_json(R1_AST)], delay_s=0.4)
    compiler = _compiler(client, tmp_path)

    patches: list[str] = []
    await compiler.compile_ruleset(
        _raw([{"id": "R-ATO-02", "text": R1_TEXT}]),
        on_late=lambda rid, compiled: patches.append(rid),
        budget_s=0.2,
    )
    await asyncio.sleep(0.3)
    assert patches == []
    assert compiler.stats.late_patches == 0


@pytest.mark.anyio
async def test_429_and_503_fail_over_to_pattern_fallback_once(tmp_path: Path) -> None:
    for status in (429, 503):
        client = FakeClient(
            [GeminiError(f"HTTP {status}", status=status)],
            models=["model-a", "model-b"],
        )
        compiler = _compiler(client, tmp_path / str(status))
        ruleset = await compiler.compile_ruleset(
            _raw([{"id": "R-ATO-02", "text": R1_TEXT}])
        )
        assert len(client.calls) == 1
        assert ruleset.rules[0].then.decision == "DECLINE"
        assert compiler.stats.pattern_fallbacks == 1


@pytest.mark.anyio
@pytest.mark.parametrize("status", [429, 503])
async def test_quota_error_during_model_hedge_does_not_retry(
    tmp_path: Path, status: int
) -> None:
    bad = {
        **R1_AST,
        "when": {"all": [{"fact": "event.amount", "op": "gte", "value": 1}]},
    }
    client = FakeClient(
        [_model_json(bad), GeminiError(f"HTTP {status}", status=status)],
        models=["model-a", "model-b"],
    )
    compiler = _compiler(client, tmp_path, hedge_after_s=1.0)
    ruleset = await compiler.compile_ruleset(
        _raw([{"id": "R-ATO-02", "text": R1_TEXT}])
    )
    assert [call["model"] for call in client.calls] == ["model-a", "model-b"]
    assert ruleset.rules[0].then.decision == "DECLINE"
    assert compiler.stats.retries == 0


@pytest.mark.anyio
@pytest.mark.parametrize("status", [429, 503])
async def test_quota_error_from_next_model_does_not_retry(
    tmp_path: Path, status: int
) -> None:
    client = FakeClient(
        [
            GeminiError("ordinary provider error", status=500),
            GeminiError(f"HTTP {status}", status=status),
        ],
        models=["model-a", "model-b"],
    )
    compiler = _compiler(client, tmp_path)
    ruleset = await compiler.compile_ruleset(
        _raw([{"id": "R-ATO-02", "text": R1_TEXT}])
    )
    assert [call["model"] for call in client.calls] == ["model-a", "model-b"]
    assert ruleset.rules[0].then.decision == "DECLINE"
    assert compiler.stats.retries == 0


@pytest.mark.anyio
async def test_zero_budget_falls_back_without_model_call(tmp_path: Path) -> None:
    client = FakeClient([_model_json(R1_AST)])
    compiler = _compiler(client, tmp_path)
    ruleset = await compiler.compile_ruleset(
        _raw([{"id": "R-ATO-02", "text": R1_TEXT}]), budget_s=0
    )
    assert ruleset.rules[0].then.decision == "DECLINE"
    assert not client.calls


# ---------------------------------------------------------------------------
# Chunks
# ---------------------------------------------------------------------------


@pytest.mark.anyio
async def test_chunk_compiles_at_most_three_rules_per_call(tmp_path: Path) -> None:
    compiler = _compiler(FakeClient([]), tmp_path)
    rules = [(f"R-{i}", f"rule text {i}") for i in range(MAX_RULES_PER_CHUNK + 1)]
    with pytest.raises(ValueError):
        await compiler.compile_chunk(rules, deadline=time.monotonic() + 5)


@pytest.mark.anyio
async def test_chunk_returns_the_compiled_rules(tmp_path: Path) -> None:
    body = _model_json(
        {"id": "R-1", "when": {"all": []}, "then": {"decision": "APPROVE", "reason": "NONE"}},
        {"id": "R-2", "when": {"all": []}, "then": {"decision": "HOLD", "reason": "CARD_TESTING"}},
    )
    client = FakeClient([body])
    compiler = _compiler(client, tmp_path)
    out = await compiler.compile_chunk(
        [("R-1", "text one"), ("R-2", "text two")], deadline=time.monotonic() + 5
    )
    assert set(out) == {"R-1", "R-2"}
    assert len(client.calls) == 1


# ---------------------------------------------------------------------------
# Verifier interaction (D20)
# ---------------------------------------------------------------------------


@pytest.mark.anyio
async def test_regex_outcome_beats_the_model(tmp_path: Path) -> None:
    """The model says APPROVE, the rule text says decline: the text wins."""
    wrong = {
        "id": "R-ATO-02",
        "when": R1_AST["when"],
        "then": {"decision": "APPROVE", "reason": "NONE", "freeze": False},
        "stop": False,
    }
    client = FakeClient([_model_json(wrong)])
    compiler = _compiler(client, tmp_path)

    ruleset = await compiler.compile_ruleset(
        _raw([{"id": "R-ATO-02", "text": R1_TEXT}])
    )
    then = ruleset.rules[0].then
    assert then.decision == "DECLINE"
    assert then.reason == "ACCOUNT_TAKEOVER"
    assert then.freeze is True
    assert ruleset.rules[0].stop is True


@pytest.mark.anyio
async def test_unknown_fact_is_rewritten_and_warned(tmp_path: Path) -> None:
    candidate = {
        "id": "R-1",
        "when": {"all": [{"fact": "event.customer.risk_score", "op": "gte", "value": 80}]},
        "then": {"decision": "DECLINE", "reason": "CARD_TESTING", "freeze": False},
        "stop": False,
    }
    client = FakeClient([_model_json(candidate)])
    compiler = _compiler(client, tmp_path)

    ruleset = await compiler.compile_ruleset(
        _raw(
            [
                {
                    "id": "R-1",
                    "text": (
                        "If the risk score is 80 or more, decline it as card testing and "
                        "keep checking the rest."
                    ),
                }
            ]
        )
    )
    leaf = ruleset.rules[0].when.all[0]
    assert isinstance(leaf, LeafCondition)
    assert leaf.fact == "unknown.risk_score"


# ---------------------------------------------------------------------------
# Disabled rules, degraded mode
# ---------------------------------------------------------------------------


@pytest.mark.anyio
async def test_disabled_rules_are_not_compiled(tmp_path: Path) -> None:
    client = FakeClient([_model_json(R1_AST)])
    compiler = _compiler(client, tmp_path)

    await compiler.compile_ruleset(
        _raw([{"id": "R-ATO-02", "text": R1_TEXT, "enabled": False}])
    )
    assert len(client.calls) == 0


@pytest.mark.anyio
async def test_missing_api_key_uses_deterministic_fallback(tmp_path: Path) -> None:
    client = FakeClient([_model_json(R1_AST)])
    client.api_key = ""
    compiler = _compiler(client, tmp_path)

    ruleset = await compiler.compile_ruleset(
        _raw([{"id": "R-ATO-02", "text": R1_TEXT}])
    )
    assert ruleset.rules[0].then.decision == "DECLINE"
    assert len(client.calls) == 0


# ---------------------------------------------------------------------------
# The pattern fallback (D15)
# ---------------------------------------------------------------------------


@pytest.mark.anyio
async def test_the_pattern_fallback_compiles_when_every_model_fails(tmp_path: Path) -> None:
    """No model answered, so the deterministic parser takes over."""
    client = FakeClient([GeminiError("model exploded", status=500)])
    compiler = _compiler(client, tmp_path)

    ruleset = await compiler.compile_ruleset(
        _raw([{"id": "R-ATO-02", "text": R1_TEXT}])
    )
    rule = ruleset.rules[0]
    assert rule.then.decision == "DECLINE"
    assert rule.then.reason == "ACCOUNT_TAKEOVER"
    assert rule.then.freeze is True
    assert compiler.stats.pattern_fallbacks == 1


@pytest.mark.anyio
async def test_the_pattern_fallback_compiles_after_a_rejected_candidate(tmp_path: Path) -> None:
    """A candidate that fails verification is rejected; the parser then takes over."""
    bad = {
        "id": "R-ATO-02",
        "when": {"all": [{"fact": "f.mins_since_sim_swap", "op": "lte", "value": 1}]},
        "then": {"decision": "DECLINE", "reason": "ACCOUNT_TAKEOVER", "freeze": True},
        "stop": True,
    }
    client = FakeClient([_model_json(bad)])
    compiler = _compiler(client, tmp_path)

    ruleset = await compiler.compile_ruleset(
        _raw([{"id": "R-ATO-02", "text": R1_TEXT}])
    )
    rule = ruleset.rules[0]
    assert rule.then.decision == "DECLINE"
    assert rule.then.freeze is True
    assert compiler.stats.pattern_fallbacks == 1


@pytest.mark.anyio
async def test_the_pattern_fallback_is_never_cached(tmp_path: Path) -> None:
    """The cache holds verified model output, not the weaker fallback."""
    client = FakeClient([GeminiError("model exploded", status=500)])
    compiler = _compiler(client, tmp_path)

    await compiler.compile_ruleset(_raw([{"id": "R-ATO-02", "text": R1_TEXT}]))
    cache = tmp_path / "cache.jsonl"
    assert not cache.exists() or cache.read_text(encoding="utf-8").strip() == ""


@pytest.mark.anyio
async def test_undefined_window_compiles_to_unknown_fact_not_placeholder(
    tmp_path: Path,
) -> None:
    """The unsupported window stays missing and never maps to a nearby feature."""
    client = FakeClient([GeminiError("model exploded", status=500)])
    compiler = _compiler(client, tmp_path)

    text = (
        "If the number of failed logins of the same customer in the 90 minutes before this one "
        "is 2 or more, decline it as an account takeover and keep checking the rest."
    )
    ruleset = await compiler.compile_ruleset(_raw([{"id": "R-1", "text": text}]))
    leaf = ruleset.rules[0].when.all[0]
    assert isinstance(leaf, LeafCondition)
    assert leaf.fact == "unknown.failed_logins_90m"
    assert compiler.stats.pattern_fallbacks == 1


@pytest.mark.anyio
async def test_the_pattern_fallback_can_be_switched_off(tmp_path: Path) -> None:
    client = FakeClient([GeminiError("model exploded", status=500)])
    compiler = _compiler(client, tmp_path, use_pattern_fallback=False)

    ruleset = await compiler.compile_ruleset(
        _raw([{"id": "R-ATO-02", "text": R1_TEXT}])
    )
    assert isinstance(ruleset.rules[0].when, AnyCondition)
    assert ruleset.rules[0].when.any == []
    assert compiler.stats.pattern_fallbacks == 0
