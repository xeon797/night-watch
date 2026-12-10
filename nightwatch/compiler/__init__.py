"""Rule compiler protocol, registry, and AST loader (D11, D15-D21)."""

from __future__ import annotations

import hashlib
import logging
import os
from collections.abc import Callable
from typing import Any, Protocol

from nightwatch.compiler.handwritten import HandwrittenCompiler
from nightwatch.compiler.loader import placeholder_compiled_rule, ruleset_from_compiled
from nightwatch.rules.ast import RulesetAST

logger = logging.getLogger(__name__)

#: Signature of the late-patch callback (D18).
LatePatchCallback = Callable[[str, dict[str, Any]], None]


class RuleCompiler(Protocol):
    """Protocol for translating raw English rulesets into RulesetAST."""

    async def compile_ruleset(
        self,
        raw: dict[str, Any],
        on_late: LatePatchCallback | None = None,
        budget_s: float | None = None,
    ) -> RulesetAST: ...

    def prefetch(self, raw: dict[str, Any]) -> None:
        """Start compiling rule texts without awaiting them (D19)."""
        ...


_compiler: RuleCompiler = HandwrittenCompiler()


def get_compiler() -> RuleCompiler:
    """Return the active module-level RuleCompiler."""
    return _compiler


def set_compiler(compiler: RuleCompiler) -> None:
    """Replace the active module-level RuleCompiler."""
    global _compiler
    _compiler = compiler


def build_compiler(mode: str | None = None) -> RuleCompiler:
    """Build the compiler for the configured mode (D15).

    `auto`     - persistent cache -> Gemini chain -> pattern fallback -> placeholder
    `gemini`   - persistent cache -> Gemini chain -> placeholder
    `handwritten` - the Night 0 stub only (no network, for tests and offline runs)
    """
    resolved = (mode or os.environ.get("COMPILER_MODE") or "auto").strip().lower()
    if resolved == "handwritten":
        return HandwrittenCompiler()
    if resolved in ("auto", "gemini"):
        from nightwatch.compiler.gemini import GeminiClient
        from nightwatch.compiler.gemini_compiler import GeminiCompiler

        client = GeminiClient()
        if not client.available:
            logger.warning(
                "COMPILER_MODE=%s but GEMINI_API_KEY is not set; running in degraded mode "
                "(cache and pattern fallback only)",
                resolved,
            )
        compiler = GeminiCompiler(client)
        compiler.seed_cache(_night0_cache_seed())
        return compiler
    logger.warning("Unknown COMPILER_MODE %r; falling back to 'auto'", resolved)
    return build_compiler("auto")


def _night0_cache_seed() -> dict[str, dict[str, Any]]:
    """Pre-seed the cache with the three Night 0 texts (D15)."""
    from nightwatch.compiler.gemini_compiler import cache_key
    from nightwatch.compiler.handwritten import (
        _NIGHT0_TEXT_R1_ATO_02,
        _NIGHT0_TEXT_R2_ATO_02,
        _NIGHT0_TEXT_R2_ATO_03,
        NIGHT0_BY_SHA256,
    )

    seed: dict[str, dict[str, Any]] = {}
    for text in (_NIGHT0_TEXT_R1_ATO_02, _NIGHT0_TEXT_R2_ATO_02, _NIGHT0_TEXT_R2_ATO_03):
        digest = hashlib.sha256(text.strip().encode("utf-8")).hexdigest()
        compiled = NIGHT0_BY_SHA256.get(digest)
        if compiled is not None:
            seed[cache_key(text)] = compiled
    return seed


__all__ = [
    "HandwrittenCompiler",
    "LatePatchCallback",
    "RuleCompiler",
    "build_compiler",
    "get_compiler",
    "placeholder_compiled_rule",
    "ruleset_from_compiled",
    "set_compiler",
]
