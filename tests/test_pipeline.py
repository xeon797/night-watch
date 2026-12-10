"""Comprehensive tests for the decision pipeline (PS §10.1-10.5, D11-D14)."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

import pytest

from nightwatch.compiler import get_compiler, ruleset_from_compiled, set_compiler
from nightwatch.compiler.gemini import GeminiError
from nightwatch.pipeline import process
from nightwatch.rules.ast import RulesetAST
from nightwatch.rules.features import compute_feature
from nightwatch.session import Session
from nightwatch.validation import DHAKA_TZ


def _ts(mins: int = 0) -> str:
    dt = datetime(2026, 12, 10, 22, 0, 0, tzinfo=DHAKA_TZ) + timedelta(minutes=mins)
    return dt.strftime("%Y-%m-%dT%H:%M:%S+06:00")


def _cust(cid: str = "C-1") -> dict[str, Any]:
    return {
        "id": cid,
        "segment": "SALARIED",
        "age_band": "26-35",
        "account_age_days": 500,
        "last_active_days": 1,
        "avg_monthly_out": 10000,
        "home_geo": "Dhaka",
    }


class StaticCompiler:
    def __init__(self, ast_obj: RulesetAST) -> None:
        self._ast = ast_obj

    async def compile_ruleset(
        self,
        raw: dict[str, Any],
        on_late: Any = None,
        budget_s: float | None = None,
    ) -> RulesetAST:
        return self._ast

    def prefetch(self, raw: dict[str, Any]) -> None:
        return None


async def _make_session(
    ast_obj: RulesetAST,
    *,
    accounts: list[dict[str, Any]] | None = None,
    hold_cap: int = 2,
) -> Session:
    if accounts is None:
        accounts = [
            {"account_id": "A-1", "customer_id": "C-1", "balance": 10000},
            {"account_id": "A-2", "customer_id": "C-2", "balance": 5000},
        ]
    cfg = {
        "night_start": _ts(0),
        "night_end": _ts(300),
        "hold_capacity_per_hour": hold_cap,
        "gap_timeout_ms": 100,
        "accounts": accounts,
        "rules": {"version": ast_obj.version, "default": ast_obj.default.model_dump(), "rules": []},
    }
    sess = Session(id="S-PIPE", config=cfg, accounts={a["account_id"]: a["customer_id"] for a in accounts})
    orig = get_compiler()
    set_compiler(StaticCompiler(ast_obj))
    try:
        st, body = await process(
            sess,
            {"session_id": "S-PIPE", "seq": 1, "type": "SESSION_START", "ts": _ts(0), "received_at": _ts(0), "config": cfg},
        )
        assert st == 200 and body["decision"] == "ACK"
    finally:
        set_compiler(orig)
    return sess


@pytest.mark.anyio
@pytest.mark.parametrize("status", [429, 503])
async def test_quota_and_demand_compile_errors_never_return_http_500(status: int) -> None:
    class FailingCompiler:
        async def compile_ruleset(
            self,
            raw: dict[str, Any],
            on_late: Any = None,
            budget_s: float | None = None,
        ) -> RulesetAST:
            raise GeminiError(f"provider returned {status}", status=status)

        def prefetch(self, raw: dict[str, Any]) -> None:
            return None

    ast_obj = ruleset_from_compiled("R-1", {"decision": "APPROVE", "reason": "NONE"}, [])
    sess = await _make_session(ast_obj)
    original = get_compiler()
    set_compiler(FailingCompiler())
    try:
        code, body = await process(
            sess,
            {
                "session_id": sess.id,
                "seq": 2,
                "type": "RULES_UPDATE",
                "ts": _ts(1),
                "received_at": _ts(1),
                "rules": {
                    "version": "R-2",
                    "default": {"decision": "APPROVE", "reason": "NONE"},
                    "rules": [],
                },
            },
        )
    finally:
        set_compiler(original)
    assert code == 200
    assert body["decision"] == "ACK"
    assert sess.ruleset is ast_obj


def _transfer(seq: int, *, mins: int = 1, amt: int = 1000, rail: str = "NPSB", cp: str = "X-1", acct: str = "A-1") -> dict[str, Any]:
    return {
        "session_id": "S-PIPE",
        "seq": seq,
        "type": "TRANSFER",
        "ts": _ts(mins),
        "received_at": _ts(mins),
        "customer": _cust(),
        "account_id": acct,
        "amount": amt,
        "rail": rail,
        "device_id": "D-1",
        "geo": "Dhaka",
        "counterparty": {"account_id": cp, "bank": "EBL", "name": "Payee", "first_seen": None},
    }


@pytest.mark.anyio
async def test_frozen_insufficient_funds_and_money_in_into_frozen() -> None:
    ast_obj = ruleset_from_compiled(
        "R-1",
        {"decision": "APPROVE", "reason": "NONE"},
        [
            {
                "id": "R-FREEZE",
                "priority": 1,
                "enabled": True,
                "when": {"fact": "event.amount", "op": "gte", "value": 10000},
                "then": {"decision": "DECLINE", "reason": "ACCOUNT_TAKEOVER", "freeze": True},
                "stop": True,
            }
        ],
    )
    sess = await _make_session(ast_obj)

    # Equality boundary: 10000 available, amount 10000 -> reaches engine -> DECLINE + freeze
    st, b2 = await process(sess, _transfer(2, amt=10000))
    assert st == 200
    assert b2["decision"] == "DECLINE"
    assert b2["actions"] == [{"type": "FREEZE", "account_id": "A-1"}]
    assert b2["balance_after"] == 10000
    assert "facts" in b2

    # Next money-out on frozen account -> step 2 ACCOUNT_FROZEN, facts {}
    st, b3 = await process(sess, _transfer(3, amt=100))
    assert b3["decision"] == "DECLINE"
    assert b3["reason_codes"] == ["ACCOUNT_FROZEN"]
    assert b3["matched_rules"] == []
    assert b3["actions"] == []
    assert b3["balance_after"] == 10000
    assert b3["facts"] == {}

    # Money-in into frozen account IS credited!
    st, b4 = await process(
        sess,
        {"session_id": "S-PIPE", "seq": 4, "type": "SALARY_CREDIT", "ts": _ts(2), "received_at": _ts(2), "customer": _cust(), "account_id": "A-1", "amount": 2000, "source": "Co"},
    )
    assert b4["decision"] == "APPROVE"
    assert b4["balance_after"] == 12000
    assert b4["facts"] == {}
    assert "balance_after" in b4 and "facts" in b4

    # Insufficient funds on A-2 (balance 5000, amount 5001)
    st, b5 = await process(sess, _transfer(5, acct="A-2", amt=5001))
    assert b5["decision"] == "DECLINE"
    assert b5["reason_codes"] == ["INSUFFICIENT_FUNDS"]
    assert b5["matched_rules"] == []
    assert b5["actions"] == []
    assert b5["balance_after"] == 5000
    assert b5["facts"] == {}

    # Equality boundary on A-2 (amount 5000) -> APPROVE
    st, b6 = await process(sess, _transfer(6, acct="A-2", amt=5000))
    assert b6["decision"] == "APPROVE"
    assert b6["balance_after"] == 0


@pytest.mark.anyio
async def test_declined_money_out_events_remain_in_history_and_later_features() -> None:
    ast_obj = ruleset_from_compiled(
        "R-history-declines",
        {"decision": "APPROVE", "reason": "NONE"},
        [
            {
                "id": "R-FREEZE",
                "priority": 1,
                "enabled": True,
                "when": {"fact": "event.amount", "op": "eq", "value": 10000},
                "then": {"decision": "DECLINE", "reason": "ACCOUNT_TAKEOVER", "freeze": True},
                "stop": True,
            },
            {
                "id": "R-DECLINE",
                "priority": 2,
                "enabled": True,
                "when": {"fact": "event.amount", "op": "eq", "value": 2500},
                "then": {"decision": "DECLINE", "reason": "CARD_TESTING"},
                "stop": True,
            },
            {
                "id": "R-READ-FEATURES",
                "priority": 3,
                "enabled": True,
                "when": {
                    "all": [
                        {"fact": "f.out_count_10m", "op": "eq", "value": -1},
                        {"fact": "f.out_sum_30m", "op": "eq", "value": -1},
                        {"fact": "f.mins_since_out", "op": "eq", "value": -1},
                        {"fact": "f.tr_max_60m", "op": "eq", "value": -1},
                    ]
                },
                "then": {"decision": "HOLD", "reason": "MULE_ACTIVITY"},
                "stop": False,
            },
        ],
    )
    sess = await _make_session(ast_obj)

    _, declined = await process(sess, _transfer(2, mins=1, amt=10000, cp="X-FROZEN"))
    _, frozen = await process(sess, _transfer(3, mins=2, amt=1, cp="X-FROZEN-2"))
    assert declined["decision"] == "DECLINE"
    assert frozen["reason_codes"] == ["ACCOUNT_FROZEN"]

    # Later feature calculation sees both the rule decline and frozen decline.
    later_a1 = _transfer(4, mins=3, amt=1)
    assert compute_feature("f.out_count_10m", later_a1, sess.history) == 2
    assert compute_feature("f.out_sum_30m", later_a1, sess.history) == 10001
    assert compute_feature("f.mins_since_out", later_a1, sess.history) == 1
    assert compute_feature("f.tr_max_60m", later_a1, sess.history) == 10000

    # A-2 first incurs a system insufficient-funds decline, then a rule-engine
    # decline; both appear in the facts of its next money-out event.
    _, insufficient = await process(sess, _transfer(4, mins=4, amt=5001, acct="A-2"))
    assert insufficient["reason_codes"] == ["INSUFFICIENT_FUNDS"]
    _, credited = await process(
        sess,
        {
            "session_id": "S-PIPE",
            "seq": 5,
            "type": "SALARY_CREDIT",
            "ts": _ts(5),
            "received_at": _ts(5),
            "customer": _cust("C-2"),
            "account_id": "A-2",
            "amount": 1000,
            "source": "Co",
        },
    )
    assert credited["balance_after"] == 6000

    approved_event = _transfer(6, mins=6, amt=1, acct="A-2")
    approved_event["customer"] = _cust("C-2")
    _, approved = await process(sess, approved_event)
    assert approved["facts"] == {
        "f.out_count_10m": 1,
        "f.out_sum_30m": 5001,
        "f.mins_since_out": 2,
        "f.tr_max_60m": 5001,
    }

    rule_declined_event = _transfer(7, mins=7, amt=2500, acct="A-2")
    rule_declined_event["customer"] = _cust("C-2")
    _, rule_declined = await process(sess, rule_declined_event)
    assert rule_declined["decision"] == "DECLINE"

    later_a2 = _transfer(8, mins=9, amt=1, acct="A-2")
    assert compute_feature("f.out_count_10m", later_a2, sess.history) == 3
    assert compute_feature("f.out_sum_30m", later_a2, sess.history) == 7502
    assert compute_feature("f.mins_since_out", later_a2, sess.history) == 2
    assert compute_feature("f.tr_max_60m", later_a2, sess.history) == 5001


@pytest.mark.anyio
async def test_fraud_verdict_marks_approved_declined_and_frozen_transfers() -> None:
    ast_obj = ruleset_from_compiled(
        "R-fraud-verdicts",
        {"decision": "APPROVE", "reason": "NONE"},
        [
            {
                "id": "R-DECLINE",
                "priority": 1,
                "enabled": True,
                "when": {"fact": "event.amount", "op": "eq", "value": 2000},
                "then": {"decision": "DECLINE", "reason": "CARD_TESTING"},
                "stop": False,
            },
            {
                "id": "R-FREEZE",
                "priority": 2,
                "enabled": True,
                "when": {"fact": "event.amount", "op": "eq", "value": 3000},
                "then": {"decision": "DECLINE", "reason": "ACCOUNT_TAKEOVER", "freeze": True},
                "stop": False,
            },
        ],
    )
    sess = await _make_session(ast_obj)

    _, approved = await process(sess, _transfer(2, amt=1000, cp="X-APPROVED"))
    _, declined = await process(sess, _transfer(3, mins=2, amt=2000, cp="X-DECLINED"))
    _, frozen_rule = await process(sess, _transfer(4, mins=3, amt=3000, cp="X-FROZEN-RULE"))
    _, frozen_system = await process(sess, _transfer(5, mins=4, amt=500, cp="X-FROZEN-SYSTEM"))
    assert [approved["decision"], declined["decision"], frozen_rule["decision"], frozen_system["reason_codes"]] == [
        "APPROVE", "DECLINE", "DECLINE", ["ACCOUNT_FROZEN"]
    ]

    # A transfer hold may already have been resolved before its FRAUD verdict.
    await process(sess, {
        "session_id": sess.id, "seq": 6, "type": "ANALYST_VERDICT",
        "ts": _ts(5), "received_at": _ts(5), "ref_seq": 2, "verdict": "FRAUD",
    })
    for seq, ref_seq in ((7, 3), (8, 4), (9, 5)):
        status, body = await process(sess, {
            "session_id": sess.id, "seq": seq, "type": "ANALYST_VERDICT",
            "ts": _ts(seq), "received_at": _ts(seq), "ref_seq": ref_seq, "verdict": "FRAUD",
        })
        assert status == 200 and body == {
            "decision": "ACK", "reason_codes": ["NONE"], "matched_rules": [], "actions": []
        }

    _, login = await process(sess, {
        "session_id": sess.id, "seq": 10, "type": "LOGIN",
        "ts": _ts(10), "received_at": _ts(10), "customer": _cust(),
        "device_id": "D-1", "geo": "Dhaka", "success": True,
    })
    assert login["decision"] == "ACK"
    for seq, ref_seq in ((11, 10), (12, 12), (13, 99)):
        _, body = await process(sess, {
            "session_id": sess.id, "seq": seq, "type": "ANALYST_VERDICT",
            "ts": _ts(seq), "received_at": _ts(seq), "ref_seq": ref_seq, "verdict": "FRAUD",
        })
        assert body["decision"] == "ACK"
    sess.given_up.add(14)
    _, given_up_verdict = await process(sess, {
        "session_id": sess.id, "seq": 15, "type": "ANALYST_VERDICT",
        "ts": _ts(15), "received_at": _ts(15), "ref_seq": 14, "verdict": "FRAUD",
    })
    assert given_up_verdict["decision"] == "ACK"
    assert sess.ledger is not None
    assert sess.ledger.available("A-1") == 9000
    assert all(
        sess.history.is_confirmed_fraud(payee)
        for payee in ("X-APPROVED", "X-DECLINED", "X-FROZEN-RULE", "X-FROZEN-SYSTEM")
    )
    assert not sess.history.is_confirmed_fraud("X-UNPROCESSED")


@pytest.mark.anyio
async def test_session_end_is_ack_and_later_events_do_not_crash() -> None:
    ast_obj = ruleset_from_compiled(
        "R-end", {"decision": "APPROVE", "reason": "NONE"}, []
    )
    sess = await _make_session(ast_obj)
    status, ended = await process(sess, {
        "session_id": sess.id, "seq": 2, "type": "SESSION_END",
        "ts": _ts(1), "received_at": _ts(1),
    })
    assert status == 200
    assert ended == {
        "decision": "ACK", "reason_codes": ["NONE"], "matched_rules": [], "actions": []
    }
    assert "balance_after" not in ended and "facts" not in ended
    _, later = await process(sess, _transfer(3, mins=2, amt=1000))
    assert later["decision"] == "APPROVE"
    assert later["balance_after"] == 9000


@pytest.mark.anyio
async def test_hold_capacity_and_verdicts_and_confirmed_fraud() -> None:
    ast_obj = ruleset_from_compiled(
        "R-cap",
        {"decision": "APPROVE", "reason": "NONE"},
        [
            {
                "id": "R-H",
                "priority": 1,
                "enabled": True,
                "when": {"fact": "counterparty.confirmed_fraud", "op": "eq", "value": False},
                "then": {"decision": "HOLD", "reason": "MULE_ACTIVITY"},
                "stop": False,
            },
            {
                "id": "R-CF",
                "priority": 2,
                "enabled": True,
                "when": {"fact": "counterparty.confirmed_fraud", "op": "eq", "value": True},
                "then": {"decision": "DECLINE", "reason": "MULE_ACTIVITY", "freeze": False},
                "stop": True,
            },
        ],
    )
    sess = await _make_session(ast_obj, hold_cap=2)

    # Hold 1 (INTERNAL) at 22:01 -> HOLD
    _, h1 = await process(sess, _transfer(2, mins=1, amt=1000, rail="INTERNAL", cp="A-2"))
    assert h1["decision"] == "HOLD" and h1["balance_after"] == 9000
    assert h1["facts"]["counterparty.confirmed_fraud"] is False

    # Hold 2 at 22:02 -> HOLD
    _, h2 = await process(sess, _transfer(3, mins=2, amt=1000, cp="X-2"))
    assert h2["decision"] == "HOLD" and h2["balance_after"] == 8000

    # 3rd hold in same hour -> APPROVE with HOLD_CAPACITY_EXCEEDED, matched_rules kept
    _, h3 = await process(sess, _transfer(4, mins=3, amt=1000, rail="INTERNAL", cp="A-2"))
    assert h3["decision"] == "APPROVE"
    assert h3["reason_codes"] == ["HOLD_CAPACITY_EXCEEDED"]
    assert h3["matched_rules"] == ["R-H"]
    assert h3["balance_after"] == 7000
    assert sess.ledger is not None
    assert sum(sess.ledger.hour_counts.values()) == 2
    assert sess.ledger.available("A-2") == 6000  # INTERNAL approve credited instantly!

    # Verdict LEGIT on seq 2 (INTERNAL hold) -> credits A-2, capacity NOT returned
    await process(sess, {"session_id": "S-PIPE", "seq": 5, "type": "ANALYST_VERDICT", "ts": _ts(4), "received_at": _ts(4), "ref_seq": 2, "verdict": "LEGIT"})
    assert sess.ledger.available("A-2") == 7000

    # Verdict FRAUD on seq 3 -> releases 1000 back to A-1 AND marks X-2 confirmed_fraud
    await process(sess, {"session_id": "S-PIPE", "seq": 6, "type": "ANALYST_VERDICT", "ts": _ts(5), "received_at": _ts(5), "ref_seq": 3, "verdict": "FRAUD"})
    assert sess.ledger.available("A-1") == 8000

    # Repeated verdict / non-hold / future ref_seq / non-existent ref_seq -> no-op
    await process(sess, {"session_id": "S-PIPE", "seq": 7, "type": "ANALYST_VERDICT", "ts": _ts(6), "received_at": _ts(6), "ref_seq": 3, "verdict": "LEGIT"})
    await process(sess, {"session_id": "S-PIPE", "seq": 8, "type": "ANALYST_VERDICT", "ts": _ts(7), "received_at": _ts(7), "ref_seq": 999, "verdict": "FRAUD"})
    assert sess.ledger.available("A-1") == 8000

    # Transfer to X-2 now sees counterparty.confirmed_fraud == True -> DECLINE without freeze
    _, d_cf = await process(sess, _transfer(9, mins=8, amt=500, cp="X-2"))
    assert d_cf["decision"] == "DECLINE"
    assert d_cf["actions"] == []
    assert d_cf["facts"]["counterparty.confirmed_fraud"] is True

    # Next hour (mins=65 -> 23:05) resets capacity!
    _, h_next = await process(sess, _transfer(10, mins=65, amt=500, cp="X-3"))
    assert h_next["decision"] == "HOLD"
    sess.ledger.check_invariants()
