"""Concurrency and 3000-event history micro-benchmark tests."""

from __future__ import annotations

import asyncio
import random
import time
from datetime import datetime, timedelta
from typing import Any

import httpx
import pytest

from nightwatch.app import app
from nightwatch.history import History
from nightwatch.rules.ast import RulesetAST
from nightwatch.rules.evaluator import evaluate
from nightwatch.rules.facts import FactContext
from nightwatch.rules.keywords import FEATURE_NAMES
from nightwatch.validation import DHAKA_TZ


def _ts(offset_sec: int) -> str:
    dt = datetime(2026, 12, 10, 22, 0, 0, tzinfo=DHAKA_TZ) + timedelta(seconds=offset_sec)
    return dt.strftime("%Y-%m-%dT%H:%M:%S+06:00")


def _cust(cid: str = "C-1") -> dict[str, Any]:
    return {
        "id": cid,
        "segment": "SALARIED",
        "age_band": "26-35",
        "account_age_days": 500,
        "last_active_days": 1,
        "avg_monthly_out": 20000,
        "home_geo": "Dhaka",
    }


@pytest.mark.anyio
async def test_30_concurrent_requests_and_5_sessions() -> None:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        sids = [f"S-CONC-{i}" for i in range(5)]
        for sid in sids:
            start = {
                "session_id": sid,
                "seq": 1,
                "type": "SESSION_START",
                "ts": _ts(0),
                "received_at": _ts(0),
                "config": {
                    "night_start": _ts(0),
                    "night_end": _ts(3600),
                    "hold_capacity_per_hour": 10,
                    "gap_timeout_ms": 100,
                    "accounts": [{"account_id": "A-1", "customer_id": "C-1", "balance": 10000}],
                    "rules": {"version": "R-1", "default": {"decision": "APPROVE", "reason": "NONE"}, "rules": []},
                },
            }
            r = await client.post("/decide", json=start)
            assert r.status_code == 200

        # 30 simultaneous requests on S-CONC-0 (each 1000, balance 10000 -> at most 10 approved)
        seqs = list(range(2, 32))
        random.Random(42).shuffle(seqs)

        async def fire(sid: str, seq: int) -> httpx.Response:
            ev = {
                "session_id": sid,
                "seq": seq,
                "type": "BILL_PAY",
                "ts": _ts(seq),
                "received_at": _ts(seq),
                "customer": _cust(),
                "account_id": "A-1",
                "amount": 1000,
                "biller_category": "ELECTRICITY",
            }
            return await client.post("/decide", json=ev)

        t0 = time.perf_counter()
        tasks = [fire("S-CONC-0", s) for s in seqs]
        for sid in sids[1:]:
            tasks.extend(fire(sid, s) for s in range(2, 6))
        resps = await asyncio.gather(*tasks)
        elapsed = time.perf_counter() - t0
        assert elapsed < 2.0

        s0_resps = resps[:30]
        approved = [r for r in s0_resps if r.json()["decision"] == "APPROVE"]
        declined = [r for r in s0_resps if r.json()["decision"] == "DECLINE"]
        assert len(approved) == 10
        assert len(declined) == 20


def test_micro_benchmark_3000_history_events() -> None:
    h = History()
    for s in range(1, 3001):
        h.add({
            "session_id": "S-PERF",
            "seq": s,
            "type": "TRANSFER" if s % 2 == 0 else "LOGIN",
            "ts": _ts(s),
            "received_at": _ts(s),
            "customer": _cust(f"C-{s % 50}"),
            "account_id": f"A-{s % 50}",
            "amount": 1000,
            "device_id": f"D-{s % 20}",
            "success": False,
            "counterparty": {"account_id": f"X-{s % 30}", "bank": "EBL", "name": "P", "first_seen": None},
        })

    ruleset = RulesetAST.model_validate({
        "version": "R-perf",
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [
            {"id": "R-1", "priority": 1, "enabled": True, "when": {"fact": "f.out_count_30m", "op": "gte", "value": 5}, "then": {"decision": "HOLD", "reason": "MULE_ACTIVITY"}, "stop": False},
            {"id": "R-2", "priority": 2, "enabled": True, "when": {"fact": "f.failed_logins_45m", "op": "gte", "value": 3}, "then": {"decision": "HOLD", "reason": "ACCOUNT_TAKEOVER"}, "stop": False},
            {"id": "R-3", "priority": 3, "enabled": True, "when": {"fact": "f.out_sum_60m", "op": "gte", "value": 50000}, "then": {"decision": "DECLINE", "reason": "ACCOUNT_TAKEOVER", "freeze": True}, "stop": True},
            {"id": "R-4", "priority": 4, "enabled": True, "when": {"fact": "f.senders_to_cp_60m", "op": "gte", "value": 4}, "then": {"decision": "HOLD", "reason": "MULE_ACTIVITY"}, "stop": False},
            {"id": "R-5", "priority": 5, "enabled": True, "when": {"fact": "f.mins_since_sim_swap", "op": "lte", "value": 60}, "then": {"decision": "HOLD", "reason": "ACCOUNT_TAKEOVER"}, "stop": False},
        ],
    })

    curr = {
        "session_id": "S-PERF",
        "seq": 3001,
        "type": "TRANSFER",
        "ts": _ts(3001),
        "received_at": _ts(3001),
        "customer": _cust("C-0"),
        "account_id": "A-0",
        "amount": 5000,
        "device_id": "D-0",
        "geo": "Dhaka",
        "counterparty": {"account_id": "X-0", "bank": "EBL", "name": "P", "first_seen": None},
    }
    ctx = FactContext(history=h, get_balance=lambda _a: 100000)

    t0 = time.perf_counter()
    for _ in range(20):
        evaluate(ruleset, curr, ctx)
    per_eval_ms = ((time.perf_counter() - t0) / 20.0) * 1000.0
    assert per_eval_ms < 50.0, f"Too slow: {per_eval_ms:.2f} ms"


def test_all_window_features_with_5000_history_events_under_300ms() -> None:
    history = History()
    for seq in range(1, 5001):
        kind = ("TRANSFER", "LOGIN", "CARD_TXN", "MFS_CASHOUT", "BILL_PAY")[seq % 5]
        event: dict[str, Any] = {
            "session_id": "S-FEATURE-PERF",
            "seq": seq,
            "type": kind,
            "ts": _ts(seq),
            "received_at": _ts(seq),
            "customer": _cust(f"C-{seq % 50}"),
            "account_id": f"A-{seq % 50}",
            "amount": 1000 + seq % 10000,
            "device_id": f"D-{seq % 20}",
            "geo": "Dhaka",
            "success": seq % 2 == 0,
            "card_id": f"CARD-{seq % 10}",
            "agent_id": f"AG-{seq % 7}",
            "memo": "Cash",
            "method": "SMS_OTP",
            "new_device_id": f"D-{seq % 20}",
            "counterparty": {
                "account_id": f"X-{seq % 30}",
                "bank": "EBL",
                "name": "P",
                "first_seen": None,
            },
        }
        history.add(event)

    feature_leaves = [
        {"fact": name, "op": "is_missing", "value": None}
        for name in sorted(FEATURE_NAMES)
    ]
    ruleset = RulesetAST.model_validate({
        "version": "R-all-features-perf",
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [
            {
                "id": f"R-{index:02d}",
                "priority": index,
                "enabled": True,
                "when": {"all": feature_leaves},
                "then": {"decision": "HOLD", "reason": "MULE_ACTIVITY"},
                "stop": False,
            }
            for index in range(1, 21)
        ],
    })
    current = {
        "session_id": "S-FEATURE-PERF",
        "seq": 5001,
        "type": "TRANSFER",
        "ts": _ts(5001),
        "received_at": _ts(5001),
        "customer": _cust("C-1"),
        "account_id": "A-1",
        "amount": 5000,
        "device_id": "D-1",
        "geo": "Dhaka",
        "rail": "NPSB",
        "counterparty": {
            "account_id": "X-1", "bank": "EBL", "name": "P", "first_seen": None,
        },
    }

    started = time.perf_counter()
    result = evaluate(
        ruleset,
        current,
        FactContext(history=history, get_balance=lambda _account: 100000),
    )
    elapsed_ms = (time.perf_counter() - started) * 1000.0
    print(f"all 49 window features over 5000 events: {elapsed_ms:.2f}ms")
    assert set(result.facts_read) == set(FEATURE_NAMES)
    assert elapsed_ms < 300.0, f"All-feature evaluation took {elapsed_ms:.2f} ms"
