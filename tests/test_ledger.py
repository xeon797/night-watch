"""Unit and property-based tests for nightwatch.ledger."""

from __future__ import annotations

from hypothesis import given
from hypothesis import strategies as st

from nightwatch.ledger import Ledger


def test_ledger_debit_credit_internal_and_invariants() -> None:
    ledger = Ledger({"A-1": 10000, "A-2": 5000}, hold_capacity=2)
    ledger.check_invariants()

    ledger.credit_in("A-1", 2000)
    assert ledger.available("A-1") == 12000
    ledger.check_invariants()

    ledger.debit_approved("A-1", 3000)
    assert ledger.available("A-1") == 9000
    ledger.check_invariants()

    # INTERNAL transfer moves money inside bank (net zero outflow)
    ledger.debit_approved("A-1", 1000, receiver="A-2")
    assert ledger.available("A-1") == 8000
    assert ledger.available("A-2") == 6000
    ledger.check_invariants()


def test_ledger_holds_release_capture_and_idempotent_verdicts() -> None:
    ledger = Ledger({"A-1": 10000, "A-2": 1000}, hold_capacity=1)

    # External hold -> release
    ledger.reserve(seq=2, acct="A-1", amt=4000)
    assert ledger.available("A-1") == 6000
    assert ledger.has_open_hold(2)
    ledger.check_invariants()

    assert ledger.release(2) is True
    assert ledger.available("A-1") == 10000
    assert not ledger.has_open_hold(2)
    # Repeated verdict is a no-op
    assert ledger.release(2) is False
    assert ledger.capture(2) is False
    ledger.check_invariants()

    # Internal hold -> capture (receiver frozen still receives!)
    ledger.freeze("A-2")
    assert ledger.is_frozen("A-2")
    ledger.reserve(seq=3, acct="A-1", amt=2500, receiver="A-2")
    assert ledger.available("A-1") == 7500
    assert ledger.available("A-2") == 1000
    assert ledger.capture(3) is True
    assert ledger.available("A-2") == 3500
    assert ledger.capture(3) is False
    ledger.check_invariants()


def test_ledger_capacity_never_returns() -> None:
    ledger = Ledger({"A-1": 10000}, hold_capacity=2)
    h1 = 1000
    assert ledger.can_hold(h1) is True
    ledger.use_capacity(h1)
    assert ledger.can_hold(h1) is True
    ledger.use_capacity(h1)
    assert ledger.can_hold(h1) is False
    # Next hour resets
    assert ledger.can_hold(h1 + 1) is True


@given(
    ops=st.lists(
        st.tuples(
            st.sampled_from(["credit_in", "approve", "approve_int", "hold", "hold_int", "release", "capture"]),
            st.sampled_from(["A-1", "A-2"]),
            st.integers(min_value=1, max_value=5000),
        ),
        max_size=60,
    )
)
def test_ledger_property_invariants(ops: list[tuple[str, str, int]]) -> None:
    ledger = Ledger({"A-1": 10000, "A-2": 10000}, hold_capacity=100)
    open_seqs: list[int] = []
    seq = 1
    for kind, acct, amt in ops:
        seq += 1
        other = "A-2" if acct == "A-1" else "A-1"
        if kind == "credit_in":
            ledger.credit_in(acct, amt)
        elif kind == "approve":
            if ledger.available(acct) >= amt:
                ledger.debit_approved(acct, amt)
        elif kind == "approve_int":
            if ledger.available(acct) >= amt:
                ledger.debit_approved(acct, amt, receiver=other)
        elif kind == "hold":
            if ledger.available(acct) >= amt:
                ledger.reserve(seq, acct, amt)
                open_seqs.append(seq)
        elif kind == "hold_int":
            if ledger.available(acct) >= amt:
                ledger.reserve(seq, acct, amt, receiver=other)
                open_seqs.append(seq)
        elif kind == "release" and open_seqs:
            target = open_seqs[amt % len(open_seqs)]
            ledger.release(target)
        elif kind == "capture" and open_seqs:
            target = open_seqs[amt % len(open_seqs)]
            ledger.capture(target)

        ledger.check_invariants()
