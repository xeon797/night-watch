"""Hand-written Night 0 compiler stub (RL §1.7, D11)."""

from __future__ import annotations

import copy
import hashlib
import logging
from collections.abc import Callable
from typing import Any

from nightwatch.compiler.loader import placeholder_compiled_rule, ruleset_from_compiled
from nightwatch.rules.ast import RulesetAST

logger = logging.getLogger(__name__)


def _hash_text(text: str) -> str:
    return hashlib.sha256(text.strip().encode("utf-8")).hexdigest()


# Exact Night 0 texts from Night_Watch_Night_0.json and RL §1.7
_R_ATO_02_COMPILED: dict[str, Any] = {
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

_R_ATO_03_COMPILED: dict[str, Any] = {
    "when": {
        "all": [
            {"fact": "f.failed_logins_45m", "op": "gte", "value": 2},
            {"fact": "f.mins_since_sim_swap", "op": "lte", "value": 60},
        ]
    },
    "then": {"decision": "HOLD", "reason": "ACCOUNT_TAKEOVER", "freeze": False},
    "stop": False,
}

_NIGHT0_TEXT_R1_ATO_02 = (
    "If the customer's SIM was swapped 60 minutes ago or less, and it's a transfer to a payee "
    "they have never paid before, and on top of both of those either the amount is 50000 Taka "
    "or more or the account has already sent 1 or more outgoing payments (transfers, MFS "
    "cash-outs, card payments or bill payments) in the 10 minutes before this one, then decline "
    "it as an account takeover, freeze the account, and don't check any further rules."
)

_NIGHT0_TEXT_R2_ATO_02 = (
    "Decline it as an account takeover and freeze the account when three things come together: "
    "the customer's latest SIM swap was 60 minutes ago or less, it's a transfer to a payee this "
    "customer has never paid before, and either the amount is at least 50000 Taka or this "
    "account already made at least 1 outgoing payment (a transfer, MFS cash-out, card payment or "
    "bill payment) in the 10 minutes before this one. Once that matches, don't check any "
    "further rules."
)

_NIGHT0_TEXT_R2_ATO_03 = (
    "If the customer has failed to log in 2 or more times in the 45 minutes before this event, "
    "and their SIM was swapped 60 minutes ago or less, hold it for the analysts as an account "
    "takeover, and keep checking the rest."
)

NIGHT0_BY_SHA256: dict[str, dict[str, Any]] = {
    _hash_text(_NIGHT0_TEXT_R1_ATO_02): _R_ATO_02_COMPILED,
    _hash_text(_NIGHT0_TEXT_R2_ATO_02): _R_ATO_02_COMPILED,
    _hash_text(_NIGHT0_TEXT_R2_ATO_03): _R_ATO_03_COMPILED,
}


class HandwrittenCompiler:
    """Compiles Night 0 rule texts by exact SHA-256; unknown texts degrade to placeholders (D11)."""

    async def compile_ruleset(
        self,
        raw: dict[str, Any],
        on_late: Callable[[str, dict[str, Any]], None] | None = None,
        budget_s: float | None = None,
    ) -> RulesetAST:
        version = raw["version"]
        default = raw["default"]
        compiled_rules: list[dict[str, Any]] = []
        for rule in raw.get("rules", []):
            text = rule.get("text", "")
            digest = _hash_text(text) if isinstance(text, str) else ""
            template = NIGHT0_BY_SHA256.get(digest)
            if template is None:
                logger.warning(
                    "HandwrittenCompiler: unknown rule text for id=%s (sha256=%s); using placeholder",
                    rule.get("id"),
                    digest[:12],
                )
                compiled_rules.append(placeholder_compiled_rule(rule))
            else:
                part = copy.deepcopy(template)
                compiled_rules.append({
                    "id": rule["id"],
                    "priority": rule.get("priority", 0),
                    "enabled": rule.get("enabled", True),
                    **part,
                })
        return ruleset_from_compiled(version, default, compiled_rules)

    def prefetch(self, raw: dict[str, Any]) -> None:
        """No-op: the handwritten compiler needs no prefetch (D19)."""
