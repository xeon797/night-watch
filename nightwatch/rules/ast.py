"""Pydantic models for the Night Watch Rule AST (RL §1.1-1.3)."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

DecisionType = Literal["APPROVE", "HOLD", "DECLINE"]
OperatorType = Literal[
    "eq",
    "neq",
    "gt",
    "gte",
    "lt",
    "lte",
    "in",
    "not_in",
    "contains_any",
    "is_missing",
]


class LeafCondition(BaseModel):
    """Leaf comparison condition (RL §1.1, §1.4)."""

    fact: str
    op: OperatorType
    value: Any = None


class AllCondition(BaseModel):
    """Conjunction of child conditions; empty all is True (RL §1.3)."""

    all: list[Condition]


class AnyCondition(BaseModel):
    """Disjunction of child conditions; empty any is False (RL §1.3)."""

    any: list[Condition]


class NotCondition(BaseModel):
    """Negation of a child condition (RL §1.3)."""

    model_config = ConfigDict(populate_by_name=True)

    not_: Condition = Field(alias="not")


Condition = LeafCondition | AllCondition | AnyCondition | NotCondition

AllCondition.model_rebuild()
AnyCondition.model_rebuild()
NotCondition.model_rebuild()


class RuleThen(BaseModel):
    """Rule outcome (RL §1.2)."""

    decision: DecisionType
    reason: str
    freeze: bool = False


class CompiledRule(BaseModel):
    """A compiled rule within a ruleset (RL §1.1-1.2)."""

    id: str
    priority: int = 0
    enabled: bool = True
    when: Condition
    then: RuleThen
    stop: bool = False


class RulesetDefault(BaseModel):
    """Default outcome when no rule matches (RL §1.2)."""

    decision: DecisionType
    reason: str


class RulesetAST(BaseModel):
    """Complete compiled ruleset (RL §1.1)."""

    version: str
    default: RulesetDefault
    rules: list[CompiledRule]


def collect_non_event_facts(cond: Condition, out: list[str] | None = None) -> list[str]:
    """Collect distinct non-event.* fact names referenced in a condition tree, in order."""
    if out is None:
        out = []
    if isinstance(cond, LeafCondition):
        if not cond.fact.startswith("event.") and cond.fact not in out:
            out.append(cond.fact)
    elif isinstance(cond, AllCondition):
        for child in cond.all:
            collect_non_event_facts(child, out)
    elif isinstance(cond, AnyCondition):
        for child in cond.any:
            collect_non_event_facts(child, out)
    elif isinstance(cond, NotCondition):
        collect_non_event_facts(cond.not_, out)
    return out
