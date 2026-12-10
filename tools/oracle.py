"""Deliberately simple independent reference engine for differential tests.

This module uses only the standard library. Feature definitions below are
transcribed from Night_Watch_Rule_Language.md §2; facts are computed by
scanning the complete processed-event list for every request.
"""

from __future__ import annotations

import unicodedata
from datetime import date, datetime, timedelta, timezone
from typing import Any

DHAKA = timezone(timedelta(hours=6))
MONEY_IN = {"SALARY_CREDIT", "REMITTANCE_IN"}
MONEY_OUT = {"TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"}
OUT_TYPES = ("TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY")
EVENT_FIELDS = {
    "event.type",
    "event.amount",
    "event.account_id",
    "event.customer.id",
    "event.customer.segment",
    "event.customer.age_band",
    "event.customer.account_age_days",
    "event.customer.last_active_days",
    "event.customer.avg_monthly_out",
    "event.customer.home_geo",
    "event.geo",
    "event.device_id",
    "event.rail",
    "event.memo",
    "event.counterparty.account_id",
    "event.counterparty.bank",
    "event.counterparty.name",
    "event.counterparty.first_seen",
    "event.agent_id",
    "event.card_id",
    "event.merchant.id",
    "event.merchant.category",
    "event.merchant.country",
    "event.entry_mode",
    "event.biller_category",
    "event.source",
    "event.source_country",
    "event.success",
    "event.old_device_id",
    "event.new_device_id",
    "event.method",
    "event.beneficiary.account_id",
    "event.beneficiary.bank",
    "event.beneficiary.name",
    "event.ref_seq",
    "event.verdict",
}

# (event types, shared key, window minutes, include current, filter, aggregate, value)
FEATURES: dict[str, tuple[Any, ...]] = {
    "f.agents_90m": (("MFS_CASHOUT",), "account_id", 90, True, None, "distinct", "agent_id"),
    "f.bills_20m": (("BILL_PAY",), "account_id", 20, False, None, "count", None),
    "f.card_30m": (("CARD_TXN",), "card_id", 30, False, None, "count", None),
    "f.card_cnt_5m": (("CARD_TXN",), "card_id", 5, False, None, "count", None),
    "f.card_count_10m": (("CARD_TXN",), "card_id", 10, False, None, "count", None),
    "f.card_max_120m": (("CARD_TXN",), "card_id", 120, True, None, "max", "amount"),
    "f.card_max_30m": (("CARD_TXN",), "card_id", 30, False, None, "max", "amount"),
    "f.card_txn_15m": (("CARD_TXN",), "card_id", 15, False, None, "count", None),
    "f.cash_count_60m": (("MFS_CASHOUT",), "customer.id", 60, False, None, "count", None),
    "f.cash_max_45m": (("MFS_CASHOUT",), "account_id", 45, False, None, "max", "amount"),
    "f.cashouts_10m": (("MFS_CASHOUT",), "account_id", 10, False, None, "count", None),
    "f.cp_senders_30m": (("TRANSFER",), "counterparty.account_id", 30, True, None, "distinct", "account_id"),
    "f.cust_amt_60m": (("TRANSFER", "LOGIN"), "customer.id", 60, False, None, "sum", "amount"),
    "f.dev_big_60m": (("TRANSFER", "MFS_CASHOUT"), "device_id", 60, False, ("gte", "amount", 10000), "count", None),
    "f.dev_fail_30m": (("LOGIN",), "device_id", 30, False, ("eq", "success", False), "count", None),
    "f.dev_people_60m": (("LOGIN", "TRANSFER"), "device_id", 60, False, None, "distinct", "customer.id"),
    "f.devices_60m": (("LOGIN",), "customer.id", 60, False, None, "distinct", "device_id"),
    "f.failed_25m": (("LOGIN",), "customer.id", 25, False, ("eq", "success", False), "count", None),
    "f.last_memo": (("TRANSFER",), "account_id", None, False, None, "latest", "memo"),
    "f.last_out_memo": (("TRANSFER", "MFS_CASHOUT"), "account_id", None, False, None, "latest", "memo"),
    "f.last_reset_method": (("PASSWORD_RESET",), "customer.id", None, False, None, "latest", "method"),
    "f.mins_since_device_change": (("DEVICE_CHANGE",), "customer.id", None, False, None, "mins_since", None),
    "f.mins_since_fail": (("LOGIN",), "customer.id", None, False, ("eq", "success", False), "mins_since", None),
    "f.mins_since_login": (("LOGIN",), "customer.id", None, False, ("eq", "success", True), "mins_since", None),
    "f.mins_since_out": (OUT_TYPES, "account_id", None, False, None, "mins_since", None),
    "f.mins_since_reset": (("PASSWORD_RESET",), "customer.id", None, False, None, "mins_since", None),
    "f.mins_since_sim_swap": (("SIM_SWAP",), "customer.id", None, False, None, "mins_since", None),
    "f.new_device": (("DEVICE_CHANGE",), "customer.id", None, False, None, "latest", "new_device_id"),
    "f.out_cnt_60m": (OUT_TYPES, "account_id", 60, False, None, "count", None),
    "f.out_new_sum_90m": (("TRANSFER",), "account_id", 90, False, ("missing", "counterparty.first_seen", None), "sum", "amount"),
    "f.out_sum_30m_inc": (OUT_TYPES, "account_id", 30, True, None, "sum", "amount"),
    "f.payers_60m": (("TRANSFER",), "counterparty.account_id", 60, False, None, "distinct", "account_id"),
    "f.senders_15m": (("TRANSFER",), "counterparty.account_id", 15, True, None, "distinct", "account_id"),
    "f.senders_to_cp_60m": (("TRANSFER",), "counterparty.account_id", 60, True, None, "distinct", "account_id"),
    "f.small_card_10m": (("CARD_TXN",), "card_id", 10, False, ("lte", "amount", 100), "count", None),
    "f.tr_max_60m": (("TRANSFER",), "account_id", 60, False, None, "max", "amount"),
}
for _window in (20, 30, 45, 60):
    FEATURES[f"f.failed_logins_{_window}m"] = (
        ("LOGIN",), "customer.id", _window, False, ("eq", "success", False), "count", None
    )
for _window in (10, 15, 20, 25, 30):
    FEATURES[f"f.out_count_{_window}m"] = (
        OUT_TYPES, "account_id", _window, False, None, "count", None
    )
for _window in (15, 30, 60, 90):
    FEATURES[f"f.out_sum_{_window}m"] = (
        OUT_TYPES, "account_id", _window, False, None, "sum", "amount"
    )

BUILTINS = {
    "account.balance",
    "txn.hour",
    "txn.geo_is_home",
    "txn.amount_pct_of_monthly_avg",
    "counterparty.is_new",
    "counterparty.first_seen_days",
    "counterparty.confirmed_fraud",
    "counterparty.mins_since_beneficiary_add",
}


def _path(obj: Any, dotted: str) -> Any:
    current = obj
    for part in dotted.split("."):
        if not isinstance(current, dict):
            return None
        current = current.get(part)
    return current


def _strict_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _type(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "bool"
    if _strict_int(value):
        return "int"
    if isinstance(value, float):
        return "float"
    if isinstance(value, str):
        return "str"
    if isinstance(value, list):
        return "list"
    if isinstance(value, dict):
        return "dict"
    return type(value).__name__


def _equal(left: Any, right: Any) -> bool:
    return _type(left) == _type(right) and left == right


def _epoch(ts: str) -> int:
    return int(datetime.fromisoformat(ts).timestamp())


def _matches_filter(event: dict[str, Any], pred: tuple[Any, ...] | None) -> bool:
    if pred is None:
        return True
    op, path, target = pred
    value = _path(event, path)
    if op == "missing":
        return value is None
    if op == "eq":
        return _equal(value, target)
    if op == "gte":
        return _strict_int(value) and value >= target
    if op == "lte":
        return _strict_int(value) and value <= target
    return False


def _feature(name: str, event: dict[str, Any], history: list[dict[str, Any]]) -> Any:
    spec = FEATURES.get(name)
    if spec is None:
        return None
    allowed, key_path, window, include_current, pred, agg, value_path = spec
    key = _path(event, key_path)
    if key is None:
        return None
    now = _epoch(event["ts"])
    cutoff = now - window * 60 if window is not None else None
    qualifying: list[dict[str, Any]] = []
    for old in history:
        old_type = old.get("type")
        old_ts = _epoch(old["ts"])
        if old_type not in allowed or not _equal(_path(old, key_path), key):
            continue
        if cutoff is not None and not cutoff <= old_ts <= now:
            continue
        if _matches_filter(old, pred):
            qualifying.append(old)
    if include_current and event.get("type") in allowed and _matches_filter(event, pred):
        qualifying.append(event)

    if agg == "count":
        return len(qualifying)
    if agg == "sum":
        return sum(
            value for old in qualifying
            if _strict_int(value := _path(old, value_path))
        )
    if agg == "max":
        values = [
            value for old in qualifying
            if _strict_int(value := _path(old, value_path))
        ]
        return max(values) if values else None
    if agg == "distinct":
        values = {
            (_type(value), value)
            for old in qualifying
            if (value := _path(old, value_path)) is not None
        }
        return len(values)
    if agg == "mins_since":
        return (now - _epoch(qualifying[-1]["ts"])) // 60 if qualifying else None
    if agg == "latest":
        return _path(qualifying[-1], value_path) if qualifying else None
    return None


class Oracle:
    def __init__(self) -> None:
        self.history: list[dict[str, Any]] = []
        self.balances: dict[str, int] = {}
        self.account_customers: dict[str, str] = {}
        self.frozen: set[str] = set()
        self.holds: dict[int, dict[str, Any]] = {}
        self.records: dict[int, dict[str, Any]] = {}
        self.confirmed_fraud: set[str] = set()
        self.capacity: dict[int, int] = {}
        self.hold_capacity = 0
        self.ruleset: dict[str, Any] | None = None

    def fact(self, name: str, event: dict[str, Any]) -> Any:
        if name in EVENT_FIELDS:
            return _path(event, name[len("event."):]) if name.startswith("event.") else None
        if name == "account.balance":
            return self.balances.get(event.get("account_id")) if event.get("type") in MONEY_OUT else None
        if name == "txn.hour":
            return datetime.fromtimestamp(_epoch(event["ts"]), tz=DHAKA).hour if event.get("type") in MONEY_OUT else None
        if name == "txn.geo_is_home":
            if event.get("type") not in MONEY_OUT or event.get("geo") is None:
                return None
            home = _path(event, "customer.home_geo")
            return event["geo"] == home if home is not None else None
        if name == "txn.amount_pct_of_monthly_avg":
            amount = event.get("amount")
            avg = _path(event, "customer.avg_monthly_out")
            if event.get("type") not in MONEY_OUT or not _strict_int(amount) or not _strict_int(avg):
                return None
            return amount * 100 // max(1, avg)
        if name == "counterparty.is_new":
            if event.get("type") != "TRANSFER" or not isinstance(event.get("counterparty"), dict):
                return None
            cp = event["counterparty"]
            return cp.get("first_seen") is None if "first_seen" in cp else None
        if name == "counterparty.first_seen_days":
            first = _path(event, "counterparty.first_seen")
            if event.get("type") != "TRANSFER" or not isinstance(first, str):
                return None
            return (datetime.fromisoformat(event["ts"]).date() - date.fromisoformat(first)).days
        if name == "counterparty.confirmed_fraud":
            if event.get("type") != "TRANSFER":
                return None
            payee = _path(event, "counterparty.account_id")
            return payee in self.confirmed_fraud if isinstance(payee, str) else None
        if name == "counterparty.mins_since_beneficiary_add":
            if event.get("type") != "TRANSFER":
                return None
            customer = _path(event, "customer.id")
            payee = _path(event, "counterparty.account_id")
            times = [
                _epoch(old["ts"])
                for old in self.history
                if old.get("type") == "BENEFICIARY_ADD"
                and _path(old, "customer.id") == customer
                and _path(old, "beneficiary.account_id") == payee
            ]
            return (_epoch(event["ts"]) - times[-1]) // 60 if times else None
        if name in FEATURES:
            return _feature(name, event, self.history)
        return None

    def _condition(self, cond: dict[str, Any], event: dict[str, Any], cache: dict[str, Any]) -> bool:
        if "all" in cond:
            return all(self._condition(child, event, cache) for child in cond["all"])
        if "any" in cond:
            return any(self._condition(child, event, cache) for child in cond["any"])
        if "not" in cond:
            return not self._condition(cond["not"], event, cache)
        name, op, target = cond["fact"], cond["op"], cond.get("value")
        value = cache[name] if name in cache else self.fact(name, event)
        cache[name] = value
        if op == "is_missing":
            return value is None
        if value is None:
            return False
        if op == "eq":
            return _equal(value, target)
        if op == "neq":
            return _type(value) == _type(target) and value != target
        if op in ("gt", "gte", "lt", "lte"):
            if not _strict_int(value) or not _strict_int(target):
                return False
            return {
                "gt": value > target,
                "gte": value >= target,
                "lt": value < target,
                "lte": value <= target,
            }[op]
        if op == "in":
            return isinstance(target, list) and any(_equal(value, item) for item in target)
        if op == "not_in":
            return isinstance(target, list) and not any(_equal(value, item) for item in target)
        if op == "contains_any":
            if not isinstance(value, str) or not isinstance(target, list):
                return False
            haystack = unicodedata.normalize("NFC", value).casefold()
            return any(
                isinstance(item, str)
                and unicodedata.normalize("NFC", item).casefold() in haystack
                for item in target
            )
        return False

    def _evaluate(self, event: dict[str, Any]) -> tuple[str, list[str], list[str], bool, dict[str, Any]]:
        ruleset = self.ruleset or {
            "default": {"decision": "APPROVE", "reason": "NONE"},
            "rules": [],
        }
        rules = sorted(
            (rule for rule in ruleset["rules"] if rule.get("enabled", True)),
            key=lambda rule: (rule.get("priority", 0), rule["id"]),
        )
        fact_names: list[str] = []

        def gather(cond: dict[str, Any]) -> None:
            if "fact" in cond:
                name = cond["fact"]
                if not name.startswith("event.") and name not in fact_names:
                    fact_names.append(name)
            else:
                for group in ("all", "any"):
                    for child in cond.get(group, []):
                        gather(child)
                if "not" in cond:
                    gather(cond["not"])

        for rule in rules:
            gather(rule["when"])
        facts = {name: self.fact(name, event) for name in fact_names}
        cache = dict(facts)
        matched: list[dict[str, Any]] = []
        for rule in rules:
            if self._condition(rule["when"], event, cache):
                matched.append(rule)
                if rule.get("stop", False):
                    break
        if not matched:
            default = ruleset["default"]
            return default["decision"], [default["reason"]], [], False, facts
        severity = {"APPROVE": 0, "HOLD": 1, "DECLINE": 2}
        decision = max(
            (rule["then"]["decision"] for rule in matched),
            key=severity.__getitem__,
        )
        reasons: list[str] = []
        for rule in matched:
            reason = rule["then"]["reason"]
            if reason not in reasons:
                reasons.append(reason)
        if any(reason != "NONE" for reason in reasons):
            reasons = [reason for reason in reasons if reason != "NONE"]
        if not reasons:
            reasons = ["NONE"]
        freeze = decision == "DECLINE" and any(
            rule["then"]["decision"] == "DECLINE" and rule["then"].get("freeze", False)
            for rule in matched
        )
        return decision, reasons, [rule["id"] for rule in matched], freeze, facts

    def _history_add(self, event: dict[str, Any]) -> None:
        if event.get("type") not in {"SESSION_START", "RULES_UPDATE", "SESSION_END"}:
            self.history.append(event)

    def process(self, event: dict[str, Any]) -> dict[str, Any]:
        kind = event["type"]
        seq = event["seq"]
        ack = {"decision": "ACK", "reason_codes": ["NONE"], "matched_rules": [], "actions": []}
        if kind == "SESSION_START":
            config = event["config"]
            self.balances = {account["account_id"]: account["balance"] for account in config["accounts"]}
            self.account_customers = {
                account["account_id"]: account["customer_id"] for account in config["accounts"]
            }
            self.hold_capacity = config["hold_capacity_per_hour"]
            self.ruleset = event.get("_oracle_ruleset")
            return ack
        if kind == "RULES_UPDATE":
            self.ruleset = event.get("_oracle_ruleset")
            return ack
        if kind == "SESSION_END":
            return ack
        if kind == "ANALYST_VERDICT":
            record = self.records.get(event["ref_seq"])
            if record and record["decision"] == "HOLD" and event["ref_seq"] in self.holds:
                hold = self.holds.pop(event["ref_seq"])
                if event["verdict"] == "FRAUD":
                    self.balances[hold["account_id"]] += hold["amount"]
                elif hold["receiver"] is not None:
                    self.balances[hold["receiver"]] += hold["amount"]
            if (
                event["verdict"] == "FRAUD"
                and record
                and record["type"] == "TRANSFER"
                and record["counterparty_id"] is not None
            ):
                self.confirmed_fraud.add(record["counterparty_id"])
            self._history_add(event)
            return ack
        if kind in MONEY_IN:
            account = event["account_id"]
            self.balances[account] += event["amount"]
            self.records[seq] = {
                "type": kind, "decision": "APPROVE", "account_id": account,
                "amount": event["amount"], "counterparty_id": None, "receiver": None,
            }
            self._history_add(event)
            return {
                "decision": "APPROVE", "reason_codes": ["NONE"], "matched_rules": [],
                "actions": [], "balance_after": self.balances[account], "facts": {},
                "explanation": f"APPROVE {kind} of {event['amount']} into {account} (NONE).",
            }
        if kind in MONEY_OUT:
            account = event["account_id"]
            amount = event["amount"]
            receiver = (
                event["counterparty"]["account_id"]
                if kind == "TRANSFER" and event["rail"] == "INTERNAL"
                else None
            )
            hour = _epoch(event["ts"]) // 3600
            consumed_capacity = False
            freeze = False
            if account in self.frozen:
                decision, reasons, matched, facts = "DECLINE", ["ACCOUNT_FROZEN"], [], {}
                system = True
            elif self.balances[account] < amount:
                decision, reasons, matched, facts = "DECLINE", ["INSUFFICIENT_FUNDS"], [], {}
                system = True
            else:
                decision, reasons, matched, freeze, facts = self._evaluate(event)
                system = False
                if decision == "HOLD":
                    if self.capacity.get(hour, 0) >= self.hold_capacity:
                        decision, reasons = "APPROVE", ["HOLD_CAPACITY_EXCEEDED"]
                    else:
                        consumed_capacity = True
            actions = []
            if decision == "DECLINE" and freeze:
                self.frozen.add(account)
                actions = [{"type": "FREEZE", "account_id": account}]
            if consumed_capacity:
                self.capacity[hour] = self.capacity.get(hour, 0) + 1
            if decision == "APPROVE":
                self.balances[account] -= amount
                if receiver is not None:
                    self.balances[receiver] += amount
            elif decision == "HOLD":
                self.balances[account] -= amount
                self.holds[seq] = {
                    "account_id": account, "amount": amount, "receiver": receiver,
                }
            self.records[seq] = {
                "type": kind, "decision": decision, "account_id": account,
                "amount": amount,
                "counterparty_id": _path(event, "counterparty.account_id") if kind == "TRANSFER" else None,
                "receiver": receiver,
            }
            self._history_add(event)
            reasons_text = ", ".join(reasons)
            if system:
                explanation = f"{decision} by system ({reasons_text})."
            elif matched:
                explanation = f"{decision} by {', '.join(matched)} ({reasons_text})"
                if facts:
                    explanation += "; facts: " + ", ".join(
                        f"{name}={_json_dump(value)}" for name, value in facts.items()
                    )
                explanation += "."
            else:
                explanation = f"{decision} by default ({reasons_text})"
                if facts:
                    explanation += "; facts: " + ", ".join(
                        f"{name}={_json_dump(value)}" for name, value in facts.items()
                    )
                explanation += "."
            return {
                "decision": decision, "reason_codes": reasons, "matched_rules": matched,
                "actions": actions, "balance_after": self.balances[account],
                "facts": facts, "explanation": explanation,
            }
        self._history_add(event)
        return ack


def _json_dump(value: Any) -> str:
    import json

    return json.dumps(value)


def run(
    night_events_in_processing_order: list[dict[str, Any]],
    given_up_seqs: tuple[int, ...] | list[int] | set[int] = (),
) -> list[dict[str, Any]]:
    """Return one expected HTTP-200 response body for every processed event."""
    _ = given_up_seqs
    oracle = Oracle()
    return [oracle.process(event) for event in night_events_in_processing_order]
