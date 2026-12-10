"""Async decision pipeline for Night Watch events (PS §8.2, §10.2, D11-D14)."""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from nightwatch.compiler import get_compiler
from nightwatch.compiler.gemini_compiler import (
    BUDGET_RULES_UPDATE_S,
    BUDGET_SESSION_START_S,
)
from nightwatch.ledger import Ledger
from nightwatch.rules.ast import CompiledRule, RulesetAST, RulesetDefault
from nightwatch.rules.evaluator import EvalResult, evaluate
from nightwatch.rules.facts import FactContext
from nightwatch.rules.keywords import MONEY_IN_TYPES, MONEY_OUT_TYPES
from nightwatch.validation import parse_dhaka_ts

logger = logging.getLogger(__name__)

ACK_BODY: dict[str, Any] = {
    "decision": "ACK",
    "reason_codes": ["NONE"],
    "matched_rules": [],
    "actions": [],
}


@dataclass(frozen=True, slots=True)
class Record:
    """Processed event record stored in session.records for ANALYST_VERDICT lookup."""

    seq: int
    type: str
    account_id: str | None
    amount: int | None
    decision: str
    rail: str | None
    counterparty_id: str | None
    receiver: str | None


def _format_facts(facts: dict[str, Any]) -> str:
    if not facts:
        return ""
    parts = [f"{k}={json.dumps(v)}" for k, v in facts.items()]
    return "; facts: " + ", ".join(parts)


def _format_explanation(
    decision: str,
    matched_rules: list[str],
    reason_codes: list[str],
    facts: dict[str, Any],
    *,
    system: bool = False,
) -> str:
    reasons = ", ".join(reason_codes)
    if system:
        return f"{decision} by system ({reasons})."
    if matched_rules:
        rules_str = ", ".join(matched_rules)
        return f"{decision} by {rules_str} ({reasons}){_format_facts(facts)}."
    return f"{decision} by default ({reasons}){_format_facts(facts)}."


def _fallback_ruleset(raw_rules: dict[str, Any]) -> RulesetAST:
    default_raw = raw_rules.get("default") or {}
    decision = default_raw.get("decision", "APPROVE")
    reason = default_raw.get("reason", "NONE")
    if decision not in ("APPROVE", "HOLD", "DECLINE"):
        decision = "APPROVE"
    if not isinstance(reason, str):
        reason = "NONE"
    return RulesetAST(
        version=str(raw_rules.get("version", "fallback")),
        default=RulesetDefault(decision=decision, reason=reason),
        rules=[],
    )


def _next_generation(sess: Any) -> int:
    """Bump the session's ruleset generation token (D18)."""
    generation = int(getattr(sess, "ruleset_generation", 0)) + 1
    sess.ruleset_generation = generation
    return generation


def _late_patch_factory(sess: Any) -> Callable[[str, dict[str, Any]], None]:
    """Build the late-patch callback for one compile (D18).

    The patch is applied only when the session's current ruleset is still the
    one this compile produced. The whole replacement happens in a single
    non-awaiting block, so no event can observe a half-patched ruleset.
    """
    generation = int(getattr(sess, "ruleset_generation", 0))

    def _patch(rule_id: str, compiled: dict[str, Any]) -> None:
        if int(getattr(sess, "ruleset_generation", 0)) != generation:
            logger.info(
                "late patch for rule id=%s skipped: the ruleset changed since the compile "
                "(generation %s is now %s)",
                rule_id,
                generation,
                getattr(sess, "ruleset_generation", 0),
            )
            return
        ruleset = sess.ruleset
        if ruleset is None:
            return
        existing = ruleset.rules
        replaced = False
        new_rules = []
        for rule in existing:
            if rule.id == rule_id:
                replaced = True
                try:
                    new_rules.append(
                        CompiledRule(
                            id=rule.id,
                            priority=rule.priority,
                            enabled=rule.enabled,
                            when=compiled["when"],
                            then=compiled["then"],
                            stop=compiled.get("stop", False),
                        )
                    )
                except Exception:
                    logger.exception("late patch for rule id=%s produced an invalid rule", rule_id)
                    new_rules.append(rule)
            else:
                new_rules.append(rule)
        if not replaced:
            return
        # Single non-awaiting block: swap the whole ruleset at once.
        sess.ruleset = ruleset.model_copy(update={"rules": new_rules})
        logger.info("late patch applied to rule id=%s (generation %s)", rule_id, generation)

    return _patch


async def _process_money_out(sess: Any, event: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    seq: int = event["seq"]
    ev_type: str = event["type"]
    acct: str = event["account_id"]
    amt: int = event["amount"]
    rail: str | None = event.get("rail")
    cp_id: str | None = event["counterparty"]["account_id"] if ev_type == "TRANSFER" else None
    receiver: str | None = cp_id if (ev_type == "TRANSFER" and rail == "INTERNAL") else None

    ts_epoch = parse_dhaka_ts(event["ts"])
    assert ts_epoch is not None
    hour_key = ts_epoch // 3600  # D14: Dhaka-clock hour bucket

    # --- Compute phase (zero state mutations, D12) ---
    ledger: Ledger = sess.ledger
    consumed_capacity = False
    do_freeze = False

    if ledger.is_frozen(acct):
        # PS §10.2 step 2
        decision = "DECLINE"
        reason_codes = ["ACCOUNT_FROZEN"]
        matched_rules: list[str] = []
        actions: list[dict[str, str]] = []
        facts: dict[str, Any] = {}
        explanation = _format_explanation(decision, matched_rules, reason_codes, facts, system=True)
    elif ledger.available(acct) < amt:
        # PS §10.2 step 3
        decision = "DECLINE"
        reason_codes = ["INSUFFICIENT_FUNDS"]
        matched_rules = []
        actions = []
        facts = {}
        explanation = _format_explanation(decision, matched_rules, reason_codes, facts, system=True)
    else:
        # PS §10.2 step 4: evaluate with current event NOT yet in history
        ruleset: RulesetAST = sess.ruleset
        try:
            eval_res = evaluate(
                ruleset,
                event,
                FactContext(sess.history, get_balance=ledger.available),
            )
        except Exception:
            logger.exception("Unexpected error evaluating rules for session=%s seq=%s", sess.id, seq)
            eval_res = EvalResult(
                decision=ruleset.default.decision,
                reason_codes=[ruleset.default.reason],
                matched_rules=[],
                freeze=False,
                facts_read={},
            )

        decision = eval_res.decision
        reason_codes = list(eval_res.reason_codes)
        matched_rules = list(eval_res.matched_rules)
        facts = eval_res.facts_read

        # PS §10.2 step 5: hold capacity
        if decision == "HOLD":
            if not ledger.can_hold(hour_key):
                decision = "APPROVE"
                reason_codes = ["HOLD_CAPACITY_EXCEEDED"]
            else:
                consumed_capacity = True

        # PS §10.2 step 6: freeze
        do_freeze = decision == "DECLINE" and eval_res.freeze
        actions = [{"type": "FREEZE", "account_id": acct}] if do_freeze else []
        explanation = _format_explanation(decision, matched_rules, reason_codes, facts, system=False)

    # --- Commit phase (single non-awaiting block, D12) ---
    if consumed_capacity:
        ledger.use_capacity(hour_key)
    if do_freeze:
        ledger.freeze(acct)

    if decision == "APPROVE":
        ledger.debit_approved(acct, amt, receiver=receiver)
    elif decision == "HOLD":
        ledger.reserve(seq, acct, amt, receiver=receiver)

    bal_after = ledger.available(acct)
    sess.records[seq] = Record(
        seq=seq,
        type=ev_type,
        account_id=acct,
        amount=amt,
        decision=decision,
        rail=rail,
        counterparty_id=cp_id,
        receiver=receiver,
    )
    sess.history.add(event)

    return 200, {
        "decision": decision,
        "reason_codes": reason_codes,
        "matched_rules": matched_rules,
        "actions": actions,
        "balance_after": bal_after,
        "facts": facts,
        "explanation": explanation,
    }


async def process(sess: Any, event: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    """Process a single validated, in-order event for `sess` (never raises, D12)."""
    ev_type: str = event["type"]
    seq: int = event["seq"]

    try:
        if ev_type == "SESSION_START":
            cfg = event["config"]
            sess.config = cfg
            sess.accounts = {a["account_id"]: a["customer_id"] for a in cfg["accounts"]}
            opening = {a["account_id"]: a["balance"] for a in cfg["accounts"]}
            sess.ledger = Ledger(opening, cfg["hold_capacity_per_hour"])
            sess.ruleset_generation = _next_generation(sess)
            try:
                sess.ruleset = await get_compiler().compile_ruleset(
                    cfg["rules"],
                    on_late=_late_patch_factory(sess),
                    budget_s=BUDGET_SESSION_START_S,
                )
            except Exception:
                logger.exception("Total compilation failure on SESSION_START session=%s", sess.id)
                sess.ruleset = _fallback_ruleset(cfg["rules"])
            return 200, dict(ACK_BODY)

        if ev_type == "RULES_UPDATE":
            sess.ruleset_generation = _next_generation(sess)
            try:
                sess.ruleset = await get_compiler().compile_ruleset(
                    event["rules"],
                    on_late=_late_patch_factory(sess),
                    budget_s=BUDGET_RULES_UPDATE_S,
                )
            except Exception:
                logger.exception(
                    "Total compilation failure on RULES_UPDATE session=%s seq=%s; keeping old ruleset",
                    sess.id,
                    seq,
                )
            return 200, dict(ACK_BODY)

        if ev_type == "SESSION_END":
            sess.ended = True
            return 200, dict(ACK_BODY)

        if ev_type in ("LOGIN", "DEVICE_CHANGE", "SIM_SWAP", "PASSWORD_RESET", "BENEFICIARY_ADD"):
            sess.history.add(event)
            return 200, dict(ACK_BODY)

        if ev_type == "ANALYST_VERDICT":
            ref_seq: int = event["ref_seq"]
            verdict: str = event["verdict"]
            rec: Record | None = sess.records.get(ref_seq)
            if rec is not None and rec.decision == "HOLD" and sess.ledger.has_open_hold(ref_seq):
                if verdict == "FRAUD":
                    sess.ledger.release(ref_seq)
                else:
                    sess.ledger.capture(ref_seq)
            # D4: FRAUD verdict marks payee as confirmed_fraud if ref_seq is a processed TRANSFER
            if verdict == "FRAUD" and rec is not None and rec.type == "TRANSFER" and rec.counterparty_id:
                sess.history.mark_confirmed_fraud(rec.counterparty_id)
            sess.history.add(event)
            return 200, dict(ACK_BODY)

        if ev_type in MONEY_IN_TYPES:
            # PS §10.2 step 1: money coming in always credited, even if frozen
            acct: str = event["account_id"]
            amt: int = event["amount"]
            sess.ledger.credit_in(acct, amt)
            bal_after = sess.ledger.available(acct)
            sess.records[seq] = Record(
                seq=seq,
                type=ev_type,
                account_id=acct,
                amount=amt,
                decision="APPROVE",
                rail=None,
                counterparty_id=None,
                receiver=None,
            )
            sess.history.add(event)
            return 200, {
                "decision": "APPROVE",
                "reason_codes": ["NONE"],
                "matched_rules": [],
                "actions": [],
                "balance_after": bal_after,
                "facts": {},
                "explanation": f"APPROVE {ev_type} of {amt} into {acct} (NONE).",
            }

        if ev_type in MONEY_OUT_TYPES:
            return await _process_money_out(sess, event)

        return 200, dict(ACK_BODY)

    except Exception:
        logger.exception("Unhandled error in pipeline.process session=%s seq=%s type=%s", sess.id, seq, ev_type)
        return 200, dict(ACK_BODY)
