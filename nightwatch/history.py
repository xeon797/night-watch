"""Append-only event history and indexes for feature computation (RL §1.6)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from nightwatch.validation import parse_dhaka_ts


def get_dotted_path(obj: dict[str, Any], path: str) -> Any:
    """Traverse a dotted path on a dict; return None if absent, null, or non-dict intermediate."""
    cur: Any = obj
    for part in path.split("."):
        if not isinstance(cur, dict):
            return None
        cur = cur.get(part)
        if cur is None:
            return None
    return cur


@dataclass(frozen=True, slots=True)
class HistoryEntry:
    """A processed event stored with its parsed UTC+06:00 epoch timestamp."""

    seq: int
    ts_epoch: int
    event: dict[str, Any]


class History:
    """Append-only history of processed events in seq order with key indexes (RL §1.6)."""

    def __init__(self) -> None:
        self.events: list[HistoryEntry] = []
        self.by_seq: dict[int, HistoryEntry] = {}
        self._indexes: dict[str, dict[Any, list[HistoryEntry]]] = {
            "account_id": {},
            "customer.id": {},
            "card_id": {},
            "device_id": {},
            "counterparty.account_id": {},
        }
        self._beneficiary_adds: dict[tuple[str, str], list[int]] = {}
        self._confirmed_fraud_payees: set[str] = set()

    def add(self, event: dict[str, Any]) -> None:
        """Append a valid, non-duplicate processed event to history (RL §1.6)."""
        ev_type = event.get("type")
        if ev_type in ("SESSION_START", "RULES_UPDATE", "SESSION_END"):
            return
        ts_epoch = parse_dhaka_ts(event.get("ts"))
        if ts_epoch is None:
            raise ValueError(f"Invalid ts in event seq={event.get('seq')}")
        seq = event["seq"]
        entry = HistoryEntry(seq=seq, ts_epoch=ts_epoch, event=event)
        self.events.append(entry)
        self.by_seq[seq] = entry

        for key_path, idx in self._indexes.items():
            val = get_dotted_path(event, key_path)
            if val is not None:
                idx.setdefault(val, []).append(entry)

        if ev_type == "BENEFICIARY_ADD":
            cust_id = get_dotted_path(event, "customer.id")
            ben_acct = get_dotted_path(event, "beneficiary.account_id")
            if isinstance(cust_id, str) and isinstance(ben_acct, str):
                self._beneficiary_adds.setdefault((cust_id, ben_acct), []).append(ts_epoch)
        elif ev_type == "ANALYST_VERDICT" and event.get("verdict") == "FRAUD":
            # D4: Marks payee as confirmed_fraud only if ref_seq is a processed TRANSFER in history.
            ref_seq = event.get("ref_seq")
            if isinstance(ref_seq, int) and not isinstance(ref_seq, bool):
                ref_entry = self.by_seq.get(ref_seq)
                if ref_entry is not None and ref_entry.event.get("type") == "TRANSFER":
                    payee_id = get_dotted_path(ref_entry.event, "counterparty.account_id")
                    if isinstance(payee_id, str):
                        self._confirmed_fraud_payees.add(payee_id)

    def get_by_key(self, key_path: str, key_val: Any) -> list[HistoryEntry]:
        """Return all history entries matching key_path == key_val in seq order."""
        idx = self._indexes.get(key_path)
        if idx is None:
            return []
        return idx.get(key_val, [])

    def get_beneficiary_add_ts(self, customer_id: str, payee_account_id: str) -> int | None:
        """Return epoch ts of latest BENEFICIARY_ADD for (customer_id, payee_account_id), or None."""
        timestamps = self._beneficiary_adds.get((customer_id, payee_account_id))
        if not timestamps:
            return None
        return timestamps[-1]

    def mark_confirmed_fraud(self, payee_account_id: str) -> None:
        """Mark a counterparty account_id as confirmed fraud (PS §10.4)."""
        self._confirmed_fraud_payees.add(payee_account_id)

    def is_confirmed_fraud(self, payee_account_id: str) -> bool:
        """Return True if payee_account_id has been confirmed as fraud (RL §1.5)."""
        return payee_account_id in self._confirmed_fraud_payees
