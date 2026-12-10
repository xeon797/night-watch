"""Rule compiler protocol, registry, and AST loader (D11)."""

from __future__ import annotations

from typing import Any, Protocol

from nightwatch.compiler.handwritten import HandwrittenCompiler
from nightwatch.compiler.loader import placeholder_compiled_rule, ruleset_from_compiled
from nightwatch.rules.ast import RulesetAST


class RuleCompiler(Protocol):
    """Protocol for translating raw English rulesets into RulesetAST."""

    async def compile_ruleset(self, raw: dict[str, Any]) -> RulesetAST: ...


_compiler: RuleCompiler = HandwrittenCompiler()


def get_compiler() -> RuleCompiler:
    """Return the active module-level RuleCompiler."""
    return _compiler


def set_compiler(compiler: RuleCompiler) -> None:
    """Replace the active module-level RuleCompiler."""
    global _compiler
    _compiler = compiler


__all__ = [
    "HandwrittenCompiler",
    "RuleCompiler",
    "get_compiler",
    "placeholder_compiled_rule",
    "ruleset_from_compiled",
    "set_compiler",
]
