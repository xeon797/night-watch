"""Tests for History, features engine, built-in facts, and Night 0 reconstruction (RL §1.5-1.6)."""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from nightwatch.history import History
from nightwatch.rules.ast import RulesetAST
from nightwatch.rules.evaluator import evaluate
from nightwatch.rules.facts import FactContext, compute_fact
from nightwatch.rules.keywords import FEATURE_SPECS
from nightwatch.validation import DHAKA_TZ


def _ts(offset_sec: int, base: str = "2026-12-10T23:00:00+06:00") -> str:
    dt = datetime.fromisoformat(base) + timedelta(seconds=offset_sec)
    return dt.astimezone(DHAKA_TZ).strftime("%Y-%m-%dT%H:%M:%S+06:00")


def _cust(cid: str = "C-1", home: str = "Dhaka", avg: int = 10000) -> dict[str, Any]:
    return {
        "id": cid,
        "segment": "SALARIED",
        "age_band": "26-35",
        "account_age_days": 100,
        "last_active_days": 1,
        "avg_monthly_out": avg,
        "home_geo": home,
    }


def _make_qualifying_event(spec: dict[str, Any], seq: int, ts_str: str) -> dict[str, Any]:
    """Build a minimal event that qualifies for `spec`."""
    ev_type = spec["types"][0]
    ev: dict[str, Any] = {
        "session_id": "S-1",
        "seq": seq,
        "type": ev_type,
        "ts": ts_str,
        "received_at": ts_str,
        "customer": _cust(),
        "account_id": "A-1",
        "device_id": "D-1",
        "card_id": "CARD-1",
        "agent_id": "AG-1",
        "counterparty": {"account_id": "X-1", "bank": "EBL", "name": "Payee", "first_seen": "2026-01-01"},
        "amount": 500,
        "memo": "hello",
        "method": "SMS_OTP",
        "new_device_id": "D-NEW",
        "success": True,
    }
    filt = spec["filter"]
    if filt is not None:
        op, path, target = filt
        if op == "eq" and path == "success":
            ev["success"] = target
        elif op in ("gte", "lte") and path == "amount":
            ev["amount"] = target
        elif op == "is_missing" and path == "counterparty.first_seen":
            ev["counterparty"]["first_seen"] = None
    return ev


@pytest.mark.parametrize("feat_name", sorted(FEATURE_SPECS.keys()))
def test_every_feature_window_edges_and_empty(feat_name: str) -> None:
    spec = FEATURE_SPECS[feat_name]
    t0_str = _ts(0)
    current = _make_qualifying_event(spec, seq=99, ts_str=t0_str)

    # 1. Empty history (only current if include_current)
    h_empty = History()
    ctx_empty = FactContext(history=h_empty)
    val_empty = compute_fact(feat_name, current, ctx_empty)
    if spec["include_current"]:
        assert val_empty != spec["default"] or spec["agg"] in ("count", "sum", "distinct")
        if spec["agg"] in ("count", "distinct"):
            assert val_empty == 1
        elif spec["agg"] in ("sum", "max"):
            assert val_empty == current["amount"]
    else:
        assert val_empty == spec["default"]

    # 2. Window edges [t - W, t] vs t - W - 1s
    w = spec["window_min"]
    if w is not None:
        h = History()
        ev_out = _make_qualifying_event(spec, seq=1, ts_str=_ts(-w * 60 - 1))
        ev_in = _make_qualifying_event(spec, seq=2, ts_str=_ts(-w * 60))
        h.add(ev_out)
        h.add(ev_in)
        val = compute_fact(feat_name, current, FactContext(history=h))
        expected_count = 2 if spec["include_current"] else 1
        if spec["agg"] == "count":
            assert val == expected_count
        elif spec["agg"] == "sum":
            assert val == expected_count * 500
        elif spec["agg"] == "max":
            assert val == 500
        elif spec["agg"] == "distinct":
            assert val == 1
    else:
        # mins_since or latest_field
        h = History()
        ev_past = _make_qualifying_event(spec, seq=1, ts_str=_ts(-125))  # 2 mins 5s ago -> floor 2
        h.add(ev_past)
        val = compute_fact(feat_name, current, FactContext(history=h))
        if spec["agg"] == "mins_since":
            assert val == 2
        elif spec["agg"] == "latest_field":
            assert val is not None


@pytest.mark.parametrize("feat_name", ["f.out_count_10m", "f.card_30m", "f.cp_senders_30m", "f.mins_since_sim_swap"])
def test_feature_key_missing_returns_none(feat_name: str) -> None:
    h = History()
    # Event without any key fields
    bare_event = {
        "session_id": "S-1",
        "seq": 1,
        "type": "SESSION_END",
        "ts": _ts(0),
        "received_at": _ts(0),
    }
    assert compute_fact(feat_name, bare_event, FactContext(history=h)) is None


def test_distinct_type_sensitivity() -> None:
    h = History()
    for seq, agent in enumerate([1, "1", True], start=1):
        h.add({
            "session_id": "S-1",
            "seq": seq,
            "type": "MFS_CASHOUT",
            "ts": _ts(-60 * (10 - seq)),
            "received_at": _ts(0),
            "account_id": "A-1",
            "agent_id": agent,
            "amount": 100,
        })
    curr = {
        "session_id": "S-1",
        "seq": 4,
        "type": "MFS_CASHOUT",
        "ts": _ts(0),
        "received_at": _ts(0),
        "account_id": "A-1",
        "agent_id": "1",  # duplicate of "1"
        "amount": 100,
    }
    # 1 (int), "1" (str), True (bool) -> 3 distinct values
    assert compute_fact("f.agents_90m", curr, FactContext(history=h)) == 3


def test_latest_field_does_not_look_further_back() -> None:
    h = History()
    h.add({
        "session_id": "S-1",
        "seq": 1,
        "type": "TRANSFER",
        "ts": _ts(-300),
        "received_at": _ts(-300),
        "account_id": "A-1",
        "amount": 100,
        "memo": "old memo",
    })
    h.add({
        "session_id": "S-1",
        "seq": 2,
        "type": "TRANSFER",
        "ts": _ts(-60),
        "received_at": _ts(-60),
        "account_id": "A-1",
        "amount": 200,
        "memo": None,  # latest transfer has no memo!
    })
    curr = {
        "session_id": "S-1",
        "seq": 3,
        "type": "TRANSFER",
        "ts": _ts(0),
        "received_at": _ts(0),
        "account_id": "A-1",
        "amount": 300,
    }
    assert compute_fact("f.last_memo", curr, FactContext(history=h)) is None


def test_cust_amt_60m_skips_login_without_amount() -> None:
    h = History()
    h.add({
        "session_id": "S-1",
        "seq": 1,
        "type": "LOGIN",
        "ts": _ts(-120),
        "received_at": _ts(-120),
        "customer": _cust("C-1"),
        "device_id": "D-1",
        "geo": "Dhaka",
        "success": True,
    })
    h.add({
        "session_id": "S-1",
        "seq": 2,
        "type": "TRANSFER",
        "ts": _ts(-60),
        "received_at": _ts(-60),
        "customer": _cust("C-1"),
        "account_id": "A-1",
        "amount": 2500,
    })
    curr = {
        "session_id": "S-1",
        "seq": 3,
        "type": "TRANSFER",
        "ts": _ts(0),
        "received_at": _ts(0),
        "customer": _cust("C-1"),
        "account_id": "A-1",
        "amount": 1000,
    }
    assert compute_fact("f.cust_amt_60m", curr, FactContext(history=h)) == 2500


def test_builtin_facts_and_confirmed_fraud_d4() -> None:
    h = History()
    # seq 1: LOGIN (not a TRANSFER)
    h.add({
        "session_id": "S-1",
        "seq": 1,
        "type": "LOGIN",
        "ts": _ts(-600),
        "received_at": _ts(-600),
        "customer": _cust("C-1"),
        "device_id": "D-1",
        "geo": "Dhaka",
        "success": True,
    })
    # seq 2: BENEFICIARY_ADD 10 mins 30s ago
    h.add({
        "session_id": "S-1",
        "seq": 2,
        "type": "BENEFICIARY_ADD",
        "ts": _ts(-630),
        "received_at": _ts(-630),
        "customer": _cust("C-1"),
        "beneficiary": {"account_id": "X-99", "bank": "EBL", "name": "Bob"},
    })
    # seq 3: TRANSFER to X-88
    h.add({
        "session_id": "S-1",
        "seq": 3,
        "type": "TRANSFER",
        "ts": _ts(-300),
        "received_at": _ts(-300),
        "customer": _cust("C-1"),
        "account_id": "A-1",
        "amount": 1000,
        "counterparty": {"account_id": "X-88", "bank": "EBL", "name": "Eve", "first_seen": None},
    })
    # seq 4: ANALYST_VERDICT FRAUD on seq 1 (LOGIN) -> no effect per D4
    h.add({"session_id": "S-1", "seq": 4, "type": "ANALYST_VERDICT", "ts": _ts(-200), "received_at": _ts(-200), "ref_seq": 1, "verdict": "FRAUD"})
    # seq 5: ANALYST_VERDICT FRAUD on seq 3 (TRANSFER) -> marks X-88 confirmed_fraud
    h.add({"session_id": "S-1", "seq": 5, "type": "ANALYST_VERDICT", "ts": _ts(-100), "received_at": _ts(-100), "ref_seq": 3, "verdict": "FRAUD"})

    curr = {
        "session_id": "S-1",
        "seq": 6,
        "type": "TRANSFER",
        "ts": _ts(0),
        "received_at": _ts(0),
        "customer": _cust("C-1", home="Rajshahi", avg=30000),
        "account_id": "A-1",
        "amount": 15000,
        "geo": "Dhaka",
        "counterparty": {"account_id": "X-99", "bank": "EBL", "name": "Bob", "first_seen": "2026-12-01"},
    }
    ctx = FactContext(history=h, get_balance=lambda aid: 80000 if aid == "A-1" else None)

    assert compute_fact("account.balance", curr, ctx) == 80000
    assert compute_fact("txn.hour", curr, ctx) == 23
    assert compute_fact("txn.geo_is_home", curr, ctx) is False
    assert compute_fact("txn.amount_pct_of_monthly_avg", curr, ctx) == 50
    assert compute_fact("counterparty.is_new", curr, ctx) is False
    assert compute_fact("counterparty.first_seen_days", curr, ctx) == 9
    assert compute_fact("counterparty.confirmed_fraud", curr, ctx) is False
    assert compute_fact("counterparty.mins_since_beneficiary_add", curr, ctx) == 10
    assert compute_fact("event.amount", curr, ctx) == 15000
    assert compute_fact("unknown.fact", curr, ctx) is None

    # Transfer to X-88 sees confirmed_fraud == True
    curr_fraud = {**curr, "counterparty": {"account_id": "X-88", "bank": "EBL", "name": "Eve", "first_seen": None}}
    assert compute_fact("counterparty.confirmed_fraud", curr_fraud, ctx) is True


def test_night_0_reconstruction() -> None:
    """Reconstruct Night 0 (P-03) seq 2, 3, 4 -> seq 6 TRANSFER against compiled R-2."""
    night0 = json.loads(Path("tests/data/Night_Watch_Night_0.json").read_text(encoding="utf-8"))
    deliveries = {d["event"]["seq"]: d for d in night0["deliveries"]}

    history = History()
    history.add(deliveries[2]["event"])  # LOGIN fail 22:40
    history.add(deliveries[3]["event"])  # LOGIN fail 23:03
    history.add(deliveries[4]["event"])  # SIM_SWAP 23:05

    transfer_ev = deliveries[6]["event"]
    expected_body = deliveries[6]["body"]

    # R-2 from RL §1.7
    r2 = RulesetAST.model_validate({
        "version": "R-2",
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [
            {
                "id": "R-ATO-02",
                "priority": 10,
                "enabled": True,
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
            },
            {
                "id": "R-ATO-03",
                "priority": 20,
                "enabled": True,
                "when": {
                    "all": [
                        {"fact": "f.failed_logins_45m", "op": "gte", "value": 2},
                        {"fact": "f.mins_since_sim_swap", "op": "lte", "value": 60},
                    ]
                },
                "then": {"decision": "HOLD", "reason": "ACCOUNT_TAKEOVER"},
                "stop": False,
            },
        ],
    })

    ctx = FactContext(history=history, get_balance=lambda _aid: 80000)
    result = evaluate(r2, transfer_ev, ctx)

    assert result.decision == expected_body["decision"]
    assert result.reason_codes == expected_body["reason_codes"]
    assert result.matched_rules == expected_body["matched_rules"]
    assert result.freeze is False
    assert result.facts_read == expected_body["facts"]
