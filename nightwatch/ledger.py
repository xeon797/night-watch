"""Pure in-memory bank ledger for a single night (PS §10.1, §10.3-10.5, D14)."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class HoldRecord:
    """An open reserved hold awaiting an analyst verdict."""

    seq: int
    account_id: str
    amount: int
    receiver: str | None = None


class Ledger:
    """Tracks account balances, open holds, freezes, and hourly hold capacity."""

    def __init__(self, opening: dict[str, int], hold_capacity: int) -> None:
        self._balances: dict[str, int] = dict(opening)
        self._opening_total: int = sum(opening.values())
        self._hold_capacity: int = hold_capacity
        self._open_holds: dict[int, HoldRecord] = {}
        self.frozen: set[str] = set()
        self.hour_counts: dict[int, int] = {}
        self._credits_in: int = 0
        self._outflow_final: int = 0

    def available(self, acct: str) -> int:
        """Return available balance for account_id (PS §10.1)."""
        return self._balances[acct]

    def credit_in(self, acct: str, amt: int) -> None:
        """Credit external money-in (SALARY_CREDIT / REMITTANCE_IN), even if frozen (PS §10.1)."""
        if amt <= 0:
            raise ValueError(f"credit_in amount must be positive, got {amt}")
        self._balances[acct] += amt
        self._credits_in += amt

    def credit(self, acct: str, amt: int) -> None:
        """Credit an internal account (e.g. INTERNAL transfer receiver)."""
        if amt <= 0:
            raise ValueError(f"credit amount must be positive, got {amt}")
        self._balances[acct] += amt

    def freeze(self, acct: str) -> None:
        """Permanently freeze an account for the rest of the night (PS §10.5)."""
        self.frozen.add(acct)

    def is_frozen(self, acct: str) -> bool:
        """Return True if account_id is frozen."""
        return acct in self.frozen

    def debit_approved(self, acct: str, amt: int, *, receiver: str | None = None) -> None:
        """Debit an approved money-out event; credits receiver immediately if INTERNAL (PS §10.1)."""
        if amt <= 0:
            raise ValueError(f"debit amount must be positive, got {amt}")
        if self._balances[acct] < amt:
            raise ValueError(f"insufficient funds on {acct}: {self._balances[acct]} < {amt}")
        self._balances[acct] -= amt
        if receiver is not None:
            self._balances[receiver] += amt
        else:
            self._outflow_final += amt

    def reserve(self, seq: int, acct: int | str, amt: int, receiver: str | None = None) -> None:
        """Reserve funds for a HOLD decision (PS §10.1)."""
        acct_id = str(acct)
        if amt <= 0:
            raise ValueError(f"reserve amount must be positive, got {amt}")
        if self._balances[acct_id] < amt:
            raise ValueError(f"insufficient funds on {acct_id}: {self._balances[acct_id]} < {amt}")
        self._balances[acct_id] -= amt
        self._open_holds[seq] = HoldRecord(seq=seq, account_id=acct_id, amount=amt, receiver=receiver)

    def release(self, seq: int) -> bool:
        """Release an open hold on FRAUD verdict; returns True if resolved, False if no-op (PS §10.4)."""
        hold = self._open_holds.pop(seq, None)
        if hold is None:
            return False
        self._balances[hold.account_id] += hold.amount
        return True

    def capture(self, seq: int) -> bool:
        """Capture an open hold on LEGIT verdict; returns True if resolved, False if no-op (PS §10.4)."""
        hold = self._open_holds.pop(seq, None)
        if hold is None:
            return False
        if hold.receiver is not None:
            # PS §10.1, §10.4: INTERNAL hold credits receiving account on LEGIT, even if frozen
            self._balances[hold.receiver] += hold.amount
        else:
            self._outflow_final += hold.amount
        return True

    def has_open_hold(self, seq: int) -> bool:
        """Return True if seq currently has an open hold."""
        return seq in self._open_holds

    def can_hold(self, hour_key: int) -> bool:
        """Return True if analyst hold capacity remains in this Dhaka hour (PS §10.3, D14)."""
        return self.hour_counts.get(hour_key, 0) < self._hold_capacity

    def use_capacity(self, hour_key: int) -> None:
        """Consume 1 unit of analyst hold capacity for hour_key (never returned, PS §10.3)."""
        self.hour_counts[hour_key] = self.hour_counts.get(hour_key, 0) + 1

    def check_invariants(self) -> None:
        """Assert non-negative balances and conservation of money across the bank."""
        for acct, bal in self._balances.items():
            assert bal >= 0, f"Negative balance on {acct}: {bal}"
        total_avail = sum(self._balances.values())
        total_holds = sum(h.amount for h in self._open_holds.values())
        expected = self._opening_total + self._credits_in - self._outflow_final
        assert total_avail + total_holds == expected, (
            f"Ledger invariant failed: {total_avail} + {total_holds} != {expected}"
        )
