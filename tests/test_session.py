"""Tests for SessionStore ordering, timers, idempotency, errors, and isolation."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
from typing import Any

import httpx
import pytest

import nightwatch.session as session_mod
from nightwatch.app import app
from nightwatch.compiler import HandwrittenCompiler, get_compiler, set_compiler
from nightwatch.rules.ast import RulesetAST
from nightwatch.validation import DHAKA_TZ


def _ts(seq: int) -> str:
    dt = datetime(2026, 12, 10, 22, 30, 0, tzinfo=DHAKA_TZ) + timedelta(minutes=seq)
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


def _start_ev(sid: str, gap_ms: int = 60, seq: int = 1) -> dict[str, Any]:
    return {
        "session_id": sid,
        "seq": seq,
        "type": "SESSION_START",
        "ts": _ts(seq),
        "received_at": _ts(seq),
        "config": {
            "night_start": "2026-12-10T22:30:00+06:00",
            "night_end": "2026-12-11T04:00:00+06:00",
            "hold_capacity_per_hour": 5,
            "gap_timeout_ms": gap_ms,
            "accounts": [
                {"account_id": "A-1", "customer_id": "C-1", "balance": 10000},
                {"account_id": "A-2", "customer_id": "C-2", "balance": 5000},
            ],
            "rules": {"version": "R-1", "default": {"decision": "APPROVE", "reason": "NONE"}, "rules": []},
        },
    }


def _login_ev(sid: str, seq: int, *, cid: str = "C-1", success: bool = True) -> dict[str, Any]:
    return {
        "session_id": sid,
        "seq": seq,
        "type": "LOGIN",
        "ts": _ts(seq),
        "received_at": _ts(seq),
        "customer": _cust(cid),
        "device_id": "D-1",
        "geo": "Dhaka",
        "success": success,
    }


def _bill_ev(sid: str, seq: int, *, acct: str = "A-1", amt: int = 1000) -> dict[str, Any]:
    return {
        "session_id": sid,
        "seq": seq,
        "type": "BILL_PAY",
        "ts": _ts(seq),
        "received_at": _ts(seq),
        "customer": _cust(),
        "account_id": acct,
        "amount": amt,
        "biller_category": "ELECTRICITY",
    }


@pytest.mark.anyio
async def test_in_order_and_reversed_order_of_10_events() -> None:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        # In-order
        sid1 = "S-ORD-1"
        assert (await client.post("/decide", json=_start_ev(sid1))).status_code == 200
        for s in range(2, 10):
            r = await client.post("/decide", json=_login_ev(sid1, s))
            assert r.status_code == 200
            assert r.json()["decision"] == "ACK"

        # Reversed order of seqs 2..10
        sid2 = "S-REV-1"
        assert (await client.post("/decide", json=_start_ev(sid2, gap_ms=300))).status_code == 200
        tasks = []
        for idx, s in enumerate(range(10, 1, -1)):
            async def send(seq_num: int, d: float) -> httpx.Response:
                await asyncio.sleep(d)
                return await client.post("/decide", json=_login_ev(sid2, seq_num))

            tasks.append(send(s, idx * 0.005))
        resps = await asyncio.gather(*tasks)
        assert all(r.status_code == 200 and r.json()["decision"] == "ACK" for r in resps)


@pytest.mark.anyio
async def test_ooo_4_3_and_dropped_seq_stale() -> None:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        sid = "S-GAP-1"
        assert (await client.post("/decide", json=_start_ev(sid, gap_ms=60))).status_code == 200

        # OOO [4, 3] with seq 2 dropped
        r4_task = asyncio.create_task(client.post("/decide", json=_bill_ev(sid, 4, amt=500)))
        await asyncio.sleep(0.01)
        r3_task = asyncio.create_task(client.post("/decide", json=_bill_ev(sid, 3, amt=400)))
        r4, r3 = await asyncio.gather(r4_task, r3_task)
        assert r3.status_code == 200 and r3.json()["balance_after"] == 9600
        assert r4.status_code == 200 and r4.json()["balance_after"] == 9100

        # Late copy of dropped seq 2 -> 409 STALE_SEQ, no state change
        r2_late = await client.post("/decide", json=_bill_ev(sid, 2, amt=1000))
        assert r2_late.status_code == 409
        assert r2_late.json() == {"error": "STALE_SEQ"}

        # Multi-seq missing run (5, 6, 7 missing; 8 arrives) given up at once
        r8 = await client.post("/decide", json=_bill_ev(sid, 8, amt=100))
        assert r8.status_code == 200 and r8.json()["balance_after"] == 9000
        for s in (5, 6, 7):
            late = await client.post("/decide", json=_login_ev(sid, s))
            assert late.status_code == 409 and late.json() == {"error": "STALE_SEQ"}


@pytest.mark.anyio
async def test_two_separate_gaps() -> None:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        sid = "S-2GAPS"
        assert (await client.post("/decide", json=_start_ev(sid, gap_ms=50))).status_code == 200
        # Gap 1: seq 2 missing, seq 3 arrives
        r3 = await client.post("/decide", json=_login_ev(sid, 3))
        assert r3.status_code == 200
        # Gap 2: seq 4 missing, seq 5 arrives
        r5 = await client.post("/decide", json=_login_ev(sid, 5))
        assert r5.status_code == 200
        assert (await client.post("/decide", json=_login_ev(sid, 2))).status_code == 409
        assert (await client.post("/decide", json=_login_ev(sid, 4))).status_code == 409


@pytest.mark.anyio
async def test_cap_timer_forces_release(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(session_mod, "MAX_WAIT_S", 0.12)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        sid = "S-CAP"
        # gap_timeout_ms clamped to 3000ms, so cap timer (120ms) fires first!
        assert (await client.post("/decide", json=_start_ev(sid, gap_ms=3000))).status_code == 200
        r3 = await client.post("/decide", json=_login_ev(sid, 3))
        assert r3.status_code == 200
        assert (await client.post("/decide", json=_login_ev(sid, 2))).status_code == 409


@pytest.mark.anyio
async def test_idempotency_after_rules_update_and_while_pending() -> None:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        sid = "S-IDEM"
        start = _start_ev(sid)
        r1 = await client.post("/decide", json=start)
        assert r1.status_code == 200
        # Duplicate SESSION_START replays
        r1_dup = await client.post("/decide", json=start)
        assert r1_dup.status_code == 200 and r1_dup.json() == r1.json()

        # seq 2 bill pay
        b2 = _bill_ev(sid, 2, amt=500)
        r2 = await client.post("/decide", json=b2)
        assert r2.status_code == 200

        # RULES_UPDATE at seq 3
        ru = {
            "session_id": sid,
            "seq": 3,
            "type": "RULES_UPDATE",
            "ts": _ts(3),
            "received_at": _ts(3),
            "rules": {
                "version": "R-2",
                "default": {"decision": "DECLINE", "reason": "ACCOUNT_TAKEOVER"},
                "rules": [],
            },
        }
        assert (await client.post("/decide", json=ru)).status_code == 200

        # Duplicate of seq 2 (different received_at) returns original APPROVE body
        b2_dup = {**b2, "received_at": _ts(99)}
        r2_dup = await client.post("/decide", json=b2_dup)
        assert r2_dup.status_code == 200 and r2_dup.json() == r2.json()

        # Payload mismatch -> 409
        b2_bad = {**b2, "amount": 999}
        r2_bad = await client.post("/decide", json=b2_bad)
        assert r2_bad.status_code == 409 and r2_bad.json() == {"error": "PAYLOAD_MISMATCH"}
        b2_changed_ts = {**b2, "ts": _ts(99)}
        r2_changed_ts = await client.post("/decide", json=b2_changed_ts)
        assert r2_changed_ts.status_code == 409
        assert r2_changed_ts.json() == {"error": "PAYLOAD_MISMATCH"}

        # Duplicate while pending (slow compiler on RULES_UPDATE)
        orig_compiler = get_compiler()

        class SlowCompiler:
            async def compile_ruleset(
                self,
                raw: dict[str, Any],
                on_late: Any = None,
                budget_s: float | None = None,
            ) -> RulesetAST:
                await asyncio.sleep(0.08)
                return await HandwrittenCompiler().compile_ruleset(raw)

            def prefetch(self, raw: dict[str, Any]) -> None:
                return None

        set_compiler(SlowCompiler())
        try:
            ru4 = {**ru, "seq": 4, "ts": _ts(4), "received_at": _ts(4)}
            t_a = asyncio.create_task(client.post("/decide", json=ru4))
            await asyncio.sleep(0.02)
            t_b = asyncio.create_task(client.post("/decide", json=ru4))
            ra, rb = await asyncio.gather(t_a, t_b)
            assert ra.status_code == 200 and rb.status_code == 200
            assert ra.json() == rb.json()
        finally:
            set_compiler(orig_compiler)


@pytest.mark.anyio
async def test_errors_400_do_not_consume_seq_and_isolation() -> None:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        # UNKNOWN_SESSION
        r_unk = await client.post("/decide", json=_login_ev("S-NOPE", 1))
        assert r_unk.status_code == 400 and r_unk.json() == {"error": "UNKNOWN_SESSION"}

        # SESSION_START seq 2 -> 400 INVALID_FIELD
        r_bad_start = await client.post("/decide", json=_start_ev("S-BADSTART", seq=2))
        assert r_bad_start.status_code == 400 and r_bad_start.json() == {"error": "INVALID_FIELD"}

        sid = "S-ERR"
        assert (await client.post("/decide", json=_start_ev(sid))).status_code == 200
        assert (await client.post("/decide", json=_login_ev(sid, 2))).status_code == 200

        # Invalid event (400) at seq 3 does NOT consume seq 3
        bad3 = _bill_ev(sid, 3, amt=-10)
        r_bad3 = await client.post("/decide", json=bad3)
        assert r_bad3.status_code == 400 and r_bad3.json() == {"error": "INVALID_FIELD"}

        # UNKNOWN_ACCOUNT at seq 3 does NOT consume seq 3
        unk_acct3 = _bill_ev(sid, 3, acct="A-999", amt=100)
        r_ua3 = await client.post("/decide", json=unk_acct3)
        assert r_ua3.status_code == 400 and r_ua3.json() == {"error": "UNKNOWN_ACCOUNT"}

        # UNKNOWN_ACCOUNT for INTERNAL counterparty
        bad_int3 = {
            "session_id": sid,
            "seq": 3,
            "type": "TRANSFER",
            "ts": _ts(3),
            "received_at": _ts(3),
            "customer": _cust(),
            "account_id": "A-1",
            "amount": 100,
            "rail": "INTERNAL",
            "device_id": "D-1",
            "geo": "Dhaka",
            "counterparty": {"account_id": "A-MISSING", "bank": "Byte", "name": "X", "first_seen": None},
        }
        r_int3 = await client.post("/decide", json=bad_int3)
        assert r_int3.status_code == 400 and r_int3.json() == {"error": "UNKNOWN_ACCOUNT"}

        # Valid seq 3 afterwards works!
        r_ok3 = await client.post("/decide", json=_bill_ev(sid, 3, amt=1000))
        assert r_ok3.status_code == 200 and r_ok3.json()["balance_after"] == 9000

        # Isolation: second session starts with fresh 10000 balance
        sid2 = "S-ISO-2"
        assert (await client.post("/decide", json=_start_ev(sid2))).status_code == 200
        r_iso = await client.post("/decide", json=_bill_ev(sid2, 2, amt=1000))
        assert r_iso.status_code == 200 and r_iso.json()["balance_after"] == 9000
