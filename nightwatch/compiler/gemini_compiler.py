"""Gemini-backed rule compiler with caching, single-flight and hard budgets.

Implements D15-D21:
  D15 auto mode: cache -> Gemini chain -> pattern fallback -> placeholder
  D16 the unit of work is one rule text; key = sha256(PROMPT_VERSION + text)
  D17 compile budget (4.5 s SESSION_START, 3.5 s RULES_UPDATE)
  D18 no provider work or late patch past the compile deadline
  D19 prefetch starts compiles as soon as a RULES_UPDATE is buffered
  D20 the model's output is a candidate; deterministic verifiers decide
  D21 unknown concepts become `unknown.<slug>` leaves
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import math
import os
import time
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from nightwatch.compiler.fallback_parser import parse_rule
from nightwatch.compiler.gemini import GeminiClient, GeminiError
from nightwatch.compiler.loader import placeholder_compiled_rule, ruleset_from_compiled
from nightwatch.compiler.prompt import (
    PROMPT_VERSION,
    build_chunk_user_prompt,
    build_retry_prompt,
    build_system_prompt,
    build_user_prompt,
)
from nightwatch.compiler.verify import VerifyReport, verify
from nightwatch.rules.ast import RulesetAST

logger = logging.getLogger(__name__)

DEFAULT_CACHE_PATH = ".cache/compiled.jsonl"
MAX_RULES_PER_CHUNK = 3
HEDGE_AFTER_S = 2.0
FALLBACK_RESERVE_S = 0.1  # PS §12: leave time to return deterministic fallback before the deadline.

#: Compile budgets per event type; env overrides are clamped to these hard caps (D23).
def _budget_env(name: str, cap: float) -> float:
    raw = os.environ.get(name) or os.environ.get("COMPILE_BUDGET_S")
    if not raw:
        return cap
    try:
        value = float(raw)
    except ValueError:
        logger.warning("Invalid %s value; using %.1fs", name, cap)
        return cap
    if not math.isfinite(value):
        logger.warning("Invalid %s value; using %.1fs", name, cap)
        return cap
    return max(0.0, min(value, cap))


BUDGET_SESSION_START_S = _budget_env("COMPILE_BUDGET_SESSION_START_S", 4.5)
BUDGET_RULES_UPDATE_S = _budget_env("COMPILE_BUDGET_RULES_UPDATE_S", 3.5)


def cache_key(text: str) -> str:
    """The cache key of one rule text (D16)."""
    normalized = unicodedata.normalize("NFC", text).strip()
    payload = f"{PROMPT_VERSION}\n{normalized}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


@dataclass(slots=True)
class CompileStats:
    """Counters for /debug/compiler-stats."""

    cache_hits: int = 0
    cache_misses: int = 0
    model_calls: int = 0
    model_errors: int = 0
    retries: int = 0
    hedges: int = 0
    late_patches: int = 0
    placeholders: int = 0
    pattern_fallbacks: int = 0
    per_model_errors: dict[str, int] = field(default_factory=dict)
    latencies_ms: list[int] = field(default_factory=list)

    def record_latency(self, ms: int) -> None:
        self.latencies_ms.append(ms)

    def percentile(self, pct: float) -> int:
        if not self.latencies_ms:
            return 0
        ordered = sorted(self.latencies_ms)
        idx = min(len(ordered) - 1, round((pct / 100.0) * (len(ordered) - 1)))
        return ordered[idx]

    def snapshot(self) -> dict[str, Any]:
        total = self.cache_hits + self.cache_misses
        return {
            "cache_size": len(self.latencies_ms) and self.cache_hits + self.cache_misses,
            "cache_hits": self.cache_hits,
            "cache_misses": self.cache_misses,
            "hit_rate": round(self.cache_hits / total, 4) if total else 0.0,
            "model_calls": self.model_calls,
            "model_errors": self.model_errors,
            "retries": self.retries,
            "hedges": self.hedges,
            "late_patches": self.late_patches,
            "placeholders": self.placeholders,
            "pattern_fallbacks": self.pattern_fallbacks,
            "per_model_errors": dict(self.per_model_errors),
            "p50_latency_ms": self.percentile(50),
            "p95_latency_ms": self.percentile(95),
            "samples": len(self.latencies_ms),
        }


@dataclass(slots=True)
class RuleTask:
    """One rule text being compiled (single-flight, D16/D19)."""

    rule_id: str
    text: str
    key: str
    task: asyncio.Task[dict[str, Any] | None] | None = None
    result: dict[str, Any] | None = None


class GeminiCompiler:
    """Compiles rule texts into compiled rules using the Gemini model chain."""

    def __init__(
        self,
        client: GeminiClient | None = None,
        *,
        cache_path: str | os.PathLike[str] | None = None,
        use_cache: bool = True,
        max_retries: int = 1,
        hedge_after_s: float = HEDGE_AFTER_S,
        system_prompt: str | None = None,
        use_pattern_fallback: bool = True,
    ) -> None:
        self.client = client or GeminiClient()
        self.use_cache = use_cache
        self.cache_path = Path(cache_path or os.environ.get("CACHE_PATH", DEFAULT_CACHE_PATH))
        self.max_retries = max_retries
        self.hedge_after_s = hedge_after_s
        self.use_pattern_fallback = use_pattern_fallback
        self.system_prompt = system_prompt if system_prompt is not None else build_system_prompt()
        self.stats = CompileStats()

        #: cache key -> compiled rule dict (the "when"/"then"/"stop" part)
        self._cache: dict[str, dict[str, Any]] = {}
        #: cache key -> in-flight compile task (single-flight, D19)
        self._inflight: dict[str, asyncio.Task[dict[str, Any] | None]] = {}
        #: strong references to background tasks we must not garbage-collect
        self._background: set[asyncio.Task[Any]] = set()
        if self.use_cache:
            self._load_cache()

    # -- cache ------------------------------------------------------------

    def _load_cache(self) -> None:
        """Load the persistent cache; ignore a corrupt file rather than crash."""
        if not self.cache_path.exists():
            return
        count = 0
        try:
            with self.cache_path.open("r", encoding="utf-8") as fh:
                for line in fh:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        entry = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    key = entry.get("key")
                    compiled = entry.get("compiled")
                    if isinstance(key, str) and isinstance(compiled, dict):
                        self._cache[key] = compiled
                        count += 1
        except OSError as exc:
            logger.warning("Could not read the compile cache %s: %s", self.cache_path, exc)
            return
        logger.info("Loaded %d compiled rule(s) from %s", count, self.cache_path)

    def _write_cache(self, key: str, compiled: dict[str, Any]) -> None:
        """Append a fully verified result to the persistent cache."""
        if not self.use_cache:
            return
        try:
            self.cache_path.parent.mkdir(parents=True, exist_ok=True)
            entry = {"key": key, "version": PROMPT_VERSION, "compiled": compiled}
            with self.cache_path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(entry, sort_keys=True, ensure_ascii=False) + "\n")
        except OSError as exc:
            logger.warning("Could not write to the compile cache %s: %s", self.cache_path, exc)

    def seed_cache(self, entries: dict[str, dict[str, Any]]) -> None:
        """Pre-seed the cache (used for the three Night 0 texts, D15)."""
        if not self.use_cache:
            return
        for key, compiled in entries.items():
            if key not in self._cache:
                self._cache[key] = compiled
                self._write_cache(key, compiled)

    # -- single-flight ----------------------------------------------------

    async def _compile_one(
        self, rule_id: str, text: str, key: str, deadline: float | None = None
    ) -> dict[str, Any] | None:
        """Compile one rule text. Returns the compiled dict, or None on failure."""
        if deadline is None:
            deadline = time.monotonic() + BUDGET_SESSION_START_S
        cached = self._cache.get(key) if self.use_cache else None
        if cached is not None:
            self.stats.cache_hits += 1
            logger.info(
                "compile rule id=%s key=%s cache_hit=true", rule_id, key[:8]
            )
            return cached

        self.stats.cache_misses += 1
        models = self.client.usable_models
        if not models or not self.client.available:
            logger.warning(
                "Gemini unavailable for rule id=%s; trying deterministic fallback",
                rule_id,
            )
            return self._pattern_fallback(rule_id, text, key)
        best: tuple[dict[str, Any], VerifyReport] | None = None

        for attempt in range(self.max_retries + 1):
            provider_deadline = deadline - FALLBACK_RESERVE_S
            remaining = provider_deadline - time.monotonic()
            if remaining <= 0:
                break
            if attempt > 0:
                self.stats.retries += 1
            prompt = (
                build_user_prompt(rule_id, text)
                if attempt == 0
                else build_retry_prompt(rule_id, text, list(best[1].errors) if best else [])
            )
            try:
                async with asyncio.timeout(remaining):
                    candidate = await self._call_chain(rule_id, prompt, provider_deadline)
            except TimeoutError:
                self.stats.model_errors += 1
                logger.warning(
                    "compile budget expired for rule id=%s; using deterministic fallback",
                    rule_id,
                )
                break
            except GeminiError as exc:
                if exc.status in (429, 503) or "budget exhausted" in str(exc) or "timed out" in str(exc):
                    break
                logger.warning("compile chain failed for rule id=%s: %s", rule_id, exc)
                break
            if candidate is None:
                continue
            report = verify(text, candidate)
            if best is None or len(report.errors) < len(best[1].errors):
                best = (candidate, report)
            if report.ok:
                if self.use_cache:
                    self._cache[key] = report.fixed
                    self._write_cache(key, report.fixed)
                self._log_rule(rule_id, key, models[0], report, attempts=attempt + 1, cache_hit=False)
                return report.fixed
            logger.info(
                "compile rule id=%s key=%s verification failed (attempt %d): %s",
                rule_id,
                key[:8],
                attempt + 1,
                "; ".join(report.errors[:4]),
            )

        if best is None:
            # No model answered at all: fall back to the deterministic pattern
            # parser (D15). It only fires when every clause is understood.
            return self._pattern_fallback(rule_id, text, key)
        candidate, report = best
        # D20: any remaining *error* makes the candidate unsafe to use. The
        # verifier already separates hard errors from soft warnings, so a
        # candidate that still has errors after the retries is rejected.
        if report.errors:
            logger.error(
                "compile rule id=%s key=%s rejected: %s",
                rule_id,
                key[:8],
                "; ".join(report.errors[:4]),
            )
            self._log_rule(rule_id, key, models[0], report, attempts=self.max_retries + 1, cache_hit=False)
            return self._pattern_fallback(rule_id, text, key)
        # Warnings remain: usable but never cached.
        logger.warning(
            "compile rule id=%s key=%s accepted with warnings: %s",
            rule_id,
            key[:8],
            "; ".join(report.warnings[:4]),
        )
        self._log_rule(rule_id, key, models[0], report, attempts=self.max_retries + 1, cache_hit=False)
        return report.fixed

    def _pattern_fallback(self, rule_id: str, text: str, key: str) -> dict[str, Any] | None:
        """Try the deterministic pattern parser (D15, last resort).

        The parser never guesses: it returns None unless every clause of the
        text is understood. A None result means the rule becomes a
        never-matching placeholder, which is the safe outcome.
        """
        if not self.use_pattern_fallback:
            return None
        try:
            parsed = parse_rule(rule_id, text)
        except Exception:
            logger.exception("pattern fallback failed for rule id=%s", rule_id)
            return None
        if parsed is None:
            logger.warning(
                "compile rule id=%s key=%s: no model answer and no pattern match; "
                "using a placeholder",
                rule_id,
                key[:8],
            )
            return None
        report = verify(text, parsed)
        if report.errors:
            logger.error(
                "compile rule id=%s key=%s: pattern fallback produced errors: %s",
                rule_id,
                key[:8],
                "; ".join(report.errors[:4]),
            )
            return None
        logger.warning(
            "compile rule id=%s key=%s: compiled by the pattern fallback",
            rule_id,
            key[:8],
        )
        self.stats.pattern_fallbacks += 1
        # A pattern-fallback result is never cached: the cache holds verified
        # model output, and the fallback is the weaker path.
        return report.fixed

    async def _call_chain(
        self, rule_id: str, user_prompt: str, deadline: float
    ) -> dict[str, Any] | None:
        """Call the model chain, with hedging across models.

        Returns the first candidate that verifies cleanly, else the candidate
        with the fewest errors.
        """
        models = self.client.usable_models
        if not models:
            return None

        primary = models[0]
        self.stats.model_calls += 1
        started = time.monotonic()
        try:
            result = await self.client.generate_json(
                self.system_prompt, user_prompt, model=primary, deadline=deadline
            )
        except GeminiError as exc:
            self.stats.model_errors += 1
            self.stats.per_model_errors[primary] = (
                self.stats.per_model_errors.get(primary, 0) + 1
            )
            logger.warning("Gemini call failed for rule id=%s model=%s: %s", rule_id, primary, exc)
            if (
                exc.status in (429, 503)
                or "budget exhausted" in str(exc)
                or "timed out" in str(exc)
            ):
                raise
            if exc.invalid_model:
                models = self.client.usable_models
            if not models:
                return None
            # Fall through to the next model in the chain.
            return await self._call_next_model(rule_id, user_prompt, deadline, models)

        self.stats.record_latency(result.latency_ms)
        candidate = self._extract_rule(result.text, rule_id)
        if candidate is None:
            return None
        report = verify(self._text_of(rule_id, user_prompt), candidate)
        if report.ok:
            return candidate

        # Hedging: if a second model exists, race it while the primary's
        # retry is pending. Only worthwhile when the primary is slow.
        remaining = deadline - time.monotonic()
        if len(models) > 1 and remaining > 0.1 and (time.monotonic() - started) < self.hedge_after_s:
            self.stats.hedges += 1
            secondary = models[1]
            hedge_task = asyncio.create_task(
                self.client.generate_json(
                    self.system_prompt, user_prompt, model=secondary, deadline=deadline
                )
            )
            try:
                hedge_result = await asyncio.wait_for(
                    hedge_task, timeout=min(self.hedge_after_s, remaining)
                )
            except TimeoutError:
                hedge_task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await hedge_task
            except GeminiError as exc:
                hedge_task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await hedge_task
                if exc.status in (429, 503):
                    raise
            else:
                self.stats.record_latency(hedge_result.latency_ms)
                hedge_candidate = self._extract_rule(hedge_result.text, rule_id)
                if hedge_candidate is not None:
                    hedge_report = verify(self._text_of(rule_id, user_prompt), hedge_candidate)
                    if hedge_report.ok:
                        return hedge_candidate

        return candidate

    async def _call_next_model(
        self, rule_id: str, user_prompt: str, deadline: float, models: list[str]
    ) -> dict[str, Any] | None:
        """Try the next model in the chain (after the primary failed)."""
        for model in models[1:]:
            self.stats.model_calls += 1
            try:
                result = await self.client.generate_json(
                    self.system_prompt, user_prompt, model=model, deadline=deadline
                )
            except GeminiError as exc:
                self.stats.model_errors += 1
                self.stats.per_model_errors[model] = self.stats.per_model_errors.get(model, 0) + 1
                logger.warning(
                    "Gemini fallback failed for rule id=%s model=%s: %s", rule_id, model, exc
                )
                if (
                    exc.status in (429, 503)
                    or "budget exhausted" in str(exc)
                    or "timed out" in str(exc)
                ):
                    if exc.status in (429, 503):
                        raise
                    return None
                continue
            self.stats.record_latency(result.latency_ms)
            candidate = self._extract_rule(result.text, rule_id)
            if candidate is not None:
                return candidate
        return None

    @staticmethod
    def _text_of(rule_id: str, user_prompt: str) -> str:
        """Extract the original rule text from a user prompt (for verification)."""
        start = user_prompt.find(">\n")
        if start == -1:
            return ""
        body = user_prompt[start + 2 :]
        end = body.find("\n</rule>")
        if end == -1:
            return ""
        return body[:end]

    @staticmethod
    def _extract_rule(text: str, rule_id: str) -> dict[str, Any] | None:
        """Pull one compiled rule out of a model response."""
        from nightwatch.compiler.gemini import parse_model_json

        try:
            data = parse_model_json(text)
        except GeminiError:
            return None
        rules = data.get("rules")
        if not isinstance(rules, list):
            return None
        for rule in rules:
            if isinstance(rule, dict) and rule.get("id") == rule_id:
                return rule
        if len(rules) == 1 and isinstance(rules[0], dict):
            only = rules[0]
            if "id" not in only:
                only = {**only, "id": rule_id}
            return only
        return None

    def _log_rule(
        self,
        rule_id: str,
        key: str,
        model: str,
        report: VerifyReport,
        *,
        attempts: int,
        cache_hit: bool,
    ) -> None:
        """One structured log line per compiled rule."""
        logger.info(
            "compiled rule id=%s key=%s cache_hit=%s model=%s attempts=%d "
            "outcome_overridden=%s warnings=%d errors=%d",
            rule_id,
            key[:8],
            str(cache_hit).lower(),
            model,
            attempts,
            str(bool(report.notes)).lower(),
            len(report.warnings),
            len(report.errors),
        )

    # -- public API -------------------------------------------------------

    def prefetch(self, raw_rules: dict[str, Any]) -> None:
        """Start compiling every enabled rule text without awaiting (D19)."""
        try:
            deadline = time.monotonic() + BUDGET_RULES_UPDATE_S
            for rule in raw_rules.get("rules", []):
                if not isinstance(rule, dict):
                    continue
                if not rule.get("enabled", True):
                    continue
                text = rule.get("text")
                rule_id = rule.get("id")
                if not isinstance(text, str) or not isinstance(rule_id, str):
                    continue
                key = cache_key(text)
                if not self.use_cache or self._cache.get(key) is None:
                    self._start_task(rule_id, text, key, deadline)
        except Exception:
            logger.exception("prefetch failed")

    def _start_task(
        self, rule_id: str, text: str, key: str, deadline: float
    ) -> asyncio.Task[dict[str, Any] | None]:
        """Start (or reuse) the single-flight compile task for one rule text."""
        existing = self._inflight.get(key)
        if existing is not None:
            return existing
        task = asyncio.create_task(self._compile_one(rule_id, text, key, deadline))
        self._inflight[key] = task

        def _done(t: asyncio.Task[dict[str, Any] | None]) -> None:
            self._inflight.pop(key, None)
            if t.cancelled():
                return
            exc = t.exception()
            if exc is not None:
                logger.warning(
                    "background compile for rule id=%s failed: %s", rule_id, exc
                )

        task.add_done_callback(_done)
        self._background.add(task)
        task.add_done_callback(self._background.discard)
        return task

    async def compile_ruleset(
        self,
        raw: dict[str, Any],
        on_late: Callable[[str, dict[str, Any]], None] | None = None,
        budget_s: float | None = None,
    ) -> RulesetAST:
        """Compile a whole ruleset.

        Rules that miss the budget become never-matching placeholders (D17);
        Gemini calls, retries, and hedges stop before the deadline so the
        deterministic fallback can finish within the remaining budget (D18).
        """
        version = raw.get("version", "unknown")
        default = raw.get("default") or {"decision": "APPROVE", "reason": "NONE"}
        budget = budget_s if budget_s is not None else BUDGET_SESSION_START_S
        budget = max(0.0, min(budget, BUDGET_SESSION_START_S))
        deadline = time.monotonic() + budget

        rules = raw.get("rules", [])
        compiled_rules: list[dict[str, Any]] = []
        pending: list[tuple[dict[str, Any], asyncio.Task[dict[str, Any] | None]]] = []

        for rule in rules:
            if not isinstance(rule, dict):
                continue
            meta = {
                "id": rule.get("id", "unknown"),
                "priority": rule.get("priority", 0),
                "enabled": rule.get("enabled", True),
            }
            text = rule.get("text")
            if not isinstance(text, str):
                compiled_rules.append(placeholder_compiled_rule(meta))
                self.stats.placeholders += 1
                continue
            if not rule.get("enabled", True):
                # D16: disabled rules are not compiled.
                compiled_rules.append(placeholder_compiled_rule(meta))
                self.stats.placeholders += 1
                continue

            key = cache_key(text)
            cached = self._cache.get(key) if self.use_cache else None
            if cached is not None:
                self.stats.cache_hits += 1
                compiled_rules.append({**meta, **cached})
                continue

            task = self._start_task(meta["id"], text, key, deadline)
            pending.append((meta, task))

        if pending:
            done, not_done = await asyncio.wait(
                [t for _, t in pending], timeout=max(0.0, deadline - time.monotonic())
            )
            by_task = {t: meta for meta, t in pending}
            for task in done:
                meta = by_task[task]
                result = None
                if not task.cancelled() and task.exception() is None:
                    result = task.result()
                if result is not None:
                    compiled_rules.append({**meta, **result})
                else:
                    compiled_rules.append(placeholder_compiled_rule(meta))
                    self.stats.placeholders += 1
            for task in not_done:
                meta = by_task[task]
                # PS §12: never patch a session after its bounded compile wait.
                compiled_rules.append(placeholder_compiled_rule(meta))
                self.stats.placeholders += 1

        compiled_rules.sort(key=lambda r: (r.get("priority", 0), str(r.get("id", ""))))
        try:
            return ruleset_from_compiled(version, default, compiled_rules)
        except Exception:
            logger.exception("Compiled ruleset failed strict validation; using a default ruleset")
            return ruleset_from_compiled(
                version,
                default,
                [placeholder_compiled_rule({"id": "fallback", "priority": 0, "enabled": True})],
            )

    async def compile_chunk(
        self, rules: list[tuple[str, str]], deadline: float
    ) -> dict[str, dict[str, Any]]:
        """Compile up to `MAX_RULES_PER_CHUNK` rule texts in one model call."""
        if not rules:
            return {}
        if len(rules) > MAX_RULES_PER_CHUNK:
            raise ValueError(f"chunk of {len(rules)} exceeds {MAX_RULES_PER_CHUNK}")

        prompt = build_chunk_user_prompt(rules)
        models = self.client.usable_models
        if not models or not self.client.available:
            return {}

        for attempt in range(self.max_retries + 1):
            if attempt > 0:
                self.stats.retries += 1
                problems = "; ".join(
                    f"rule {rid}: verify failed" for rid, _ in rules
                )
                prompt = build_chunk_user_prompt(rules) + "\n\n" + problems
            self.stats.model_calls += 1
            try:
                result = await self.client.generate_json(
                    self.system_prompt, prompt, model=models[0], deadline=deadline
                )
            except GeminiError as exc:
                self.stats.model_errors += 1
                self.stats.per_model_errors[models[0]] = (
                    self.stats.per_model_errors.get(models[0], 0) + 1
                )
                logger.warning("chunk compile failed: %s", exc)
                return {}
            self.stats.record_latency(result.latency_ms)

            from nightwatch.compiler.gemini import parse_model_json

            try:
                data = parse_model_json(result.text)
            except GeminiError:
                return {}
            compiled = data.get("rules")
            if not isinstance(compiled, list):
                return {}
            out: dict[str, dict[str, Any]] = {}
            for rule_id, text in rules:
                for entry in compiled:
                    if isinstance(entry, dict) and entry.get("id") == rule_id:
                        out[rule_id] = entry
                        break
            return out
        return {}


__all__ = [
    "BUDGET_RULES_UPDATE_S",
    "BUDGET_SESSION_START_S",
    "HEDGE_AFTER_S",
    "MAX_RULES_PER_CHUNK",
    "CompileStats",
    "GeminiCompiler",
    "cache_key",
]
