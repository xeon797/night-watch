"""Fact resolution for event.*, built-ins, and f.* features (RL §1.5, D1, D5)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

from nightwatch.history import History, get_dotted_path
from nightwatch.rules.features import compute_feature
from nightwatch.rules.keywords import BUILTIN_FACTS, EVENT_FIELDS, MONEY_OUT_TYPES
from nightwatch.validation import DHAKA_TZ, parse_dhaka_ts


@dataclass(slots=True)
class FactContext:
    """Runtime context passed to compute_fact and evaluate."""

    history: History
    get_balance: Callable[[str], int | None] | None = None


def _dhaka_dt(ts_str: Any) -> datetime | None:
    epoch = parse_dhaka_ts(ts_str)
    if epoch is None:
        return None
    return datetime.fromtimestamp(epoch, tz=DHAKA_TZ)


def _compute_builtin(name: str, event: dict[str, Any], ctx: FactContext | None) -> Any:
    ev_type = event.get("type")

    if name == "account.balance":
        if ev_type not in MONEY_OUT_TYPES or ctx is None or ctx.get_balance is None:
            return None
        acct_id = event.get("account_id")
        if not isinstance(acct_id, str):
            return None
        return ctx.get_balance(acct_id)

    if name == "txn.hour":
        if ev_type not in MONEY_OUT_TYPES:
            return None
        dt = _dhaka_dt(event.get("ts"))
        return dt.hour if dt is not None else None

    if name == "txn.geo_is_home":
        if ev_type not in MONEY_OUT_TYPES:
            return None
        geo = event.get("geo")
        home_geo = get_dotted_path(event, "customer.home_geo")
        if geo is None or home_geo is None:
            return None
        return geo == home_geo

    if name == "txn.amount_pct_of_monthly_avg":
        if ev_type not in MONEY_OUT_TYPES:
            return None
        amount = event.get("amount")
        avg_out = get_dotted_path(event, "customer.avg_monthly_out")
        if amount is None or avg_out is None:
            return None
        return (amount * 100) // max(1, avg_out)

    if name == "counterparty.is_new":
        if ev_type != "TRANSFER":
            return None
        cp = event.get("counterparty")
        if not isinstance(cp, dict) or "first_seen" not in cp:
            return None
        return cp["first_seen"] is None

    if name == "counterparty.first_seen_days":
        if ev_type != "TRANSFER":
            return None
        first_seen = get_dotted_path(event, "counterparty.first_seen")
        if not isinstance(first_seen, str):
            return None
        dt = _dhaka_dt(event.get("ts"))
        if dt is None:
            return None
        try:
            fs_date = date.fromisoformat(first_seen)
        except ValueError:
            return None
        return (dt.date() - fs_date).days

    if name == "counterparty.confirmed_fraud":
        if ev_type != "TRANSFER" or ctx is None:
            return None
        payee_id = get_dotted_path(event, "counterparty.account_id")
        if not isinstance(payee_id, str):
            return None
        return ctx.history.is_confirmed_fraud(payee_id)

    if name == "counterparty.mins_since_beneficiary_add":
        if ev_type != "TRANSFER" or ctx is None:
            return None
        cust_id = get_dotted_path(event, "customer.id")
        payee_id = get_dotted_path(event, "counterparty.account_id")
        if not isinstance(cust_id, str) or not isinstance(payee_id, str):
            return None
        add_ts = ctx.history.get_beneficiary_add_ts(cust_id, payee_id)
        if add_ts is None:
            return None
        t = parse_dhaka_ts(event.get("ts"))
        if t is None:
            return None
        return (t - add_ts) // 60

    return None


def compute_fact(name: str, event: dict[str, Any], ctx: FactContext | None = None) -> Any:
    """Resolve any fact keyword (event.*, built-in, f.*) for an event (RL §1.5, D1).

    Unknown fact names return None (missing).
    """
    if name.startswith("event."):
        if name not in EVENT_FIELDS:
            return None
        return get_dotted_path(event, name[len("event."):])

    if name in BUILTIN_FACTS:
        return _compute_builtin(name, event, ctx)

    if name.startswith("f."):
        if ctx is None:
            return None
        return compute_feature(name, event, ctx.history)

    return None
