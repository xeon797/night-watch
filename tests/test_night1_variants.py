"""Out-of-order, duplicate, stale, and invalid-delivery Night 1 variants."""

from __future__ import annotations

import copy

import httpx
import pytest

from nightwatch.app import app, store
from nightwatch.compiler import get_compiler, set_compiler
from tests.night1_support import (
    TableCompiler,
    assert_matches_expected,
    expected_by_seq,
    night_data,
    run_schedule,
    send,
)


@pytest.fixture(autouse=True)
def _night1_compiler():
    original = get_compiler()
    set_compiler(TableCompiler())
    try:
        yield
    finally:
        set_compiler(original)


@pytest.mark.anyio
async def test_night1_out_of_order_duplicates_and_payload_mismatch() -> None:
    expected = expected_by_seq(night_data())
    results, _, _ = await run_schedule(
        "pytest-night1-ooo",
        [1, 2, [4, 3], 5, [8, 7, 6], *range(9, 17)],
    )
    assert_matches_expected(results, expected)

    session = store.sessions["S-P-T1-pytest-night1-ooo"]
    original_balance = {
        account_id: session.ledger.available(account_id)
        for account_id in session.accounts
    }
    original_history = len(session.history.events)
    original_freezes = set(session.ledger.frozen)
    original_records = set(session.records)
    original_responses = set(session.responses)
    original_next_seq = session.next_seq
    original_proc_log = list(session.proc_log)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        duplicate_status, duplicate_body = await send(
            client,
            expected[8]["event"],
            "pytest-night1-ooo",
        )
        changed = copy.deepcopy(expected[3]["event"])
        changed["amount"] = 12001
        mismatch_status, mismatch_body = await send(
            client,
            changed,
            "pytest-night1-ooo",
        )

    assert duplicate_status == 200 and duplicate_body == results[8][1]
    assert mismatch_status == 409 and mismatch_body == {"error": "PAYLOAD_MISMATCH"}
    assert session.ledger.frozen == original_freezes == {"A-1"}
    assert len(session.history.events) == original_history
    assert set(session.records) == original_records
    assert set(session.responses) == original_responses
    assert session.next_seq == original_next_seq
    assert session.proc_log == original_proc_log
    assert {
        account_id: session.ledger.available(account_id)
        for account_id in session.accounts
    } == original_balance


@pytest.mark.anyio
async def test_night1_missing_seq_drains_then_late_event_is_stale() -> None:
    expected = expected_by_seq(night_data())
    baseline, _, _ = await run_schedule(
        "pytest-night1-gap-baseline",
        [*range(1, 17)],
    )
    results, _, late_result = await run_schedule(
        "pytest-night1-gap-missing",
        [*range(1, 9), *range(10, 17)],
        late_after=(10, 9),
    )
    assert_matches_expected(baseline, expected)
    assert results[10][1]["balance_after"] == 68000
    assert late_result == (409, {"error": "STALE_SEQ"})
    assert {seq: results[seq] for seq in range(10, 17)} == {
        seq: baseline[seq] for seq in range(10, 17)
    }
    session = store.sessions["S-P-T1-pytest-night1-gap-missing"]
    assert 9 not in session.history.by_seq
    assert "A-1" in session.ledger.frozen


@pytest.mark.anyio
async def test_night1_invalid_seq_does_not_consume_turn() -> None:
    expected = expected_by_seq(night_data())
    results, invalid_results, _ = await run_schedule(
        "pytest-night1-invalid-retry",
        [*range(1, 17)],
        invalid_before={12},
    )
    assert_matches_expected(results, expected)
    assert invalid_results[12] == (400, {"error": "INVALID_FIELD"})
    assert results[12][0] == 200
    session = store.sessions["S-P-T1-pytest-night1-invalid-retry"]
    assert session.next_seq == 17
    assert session.history.by_seq[12].event["amount"] == 10000
