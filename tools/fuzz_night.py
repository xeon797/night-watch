"""Seeded generator of valid Night Watch sessions for offline differential tests."""

from __future__ import annotations

import argparse
import json
import random
from datetime import datetime, timedelta, timezone
from typing import Any

if __package__:
    from tools.desk_speaker import speak_rule
    from tools.oracle import BUILTINS, EVENT_FIELDS, FEATURES
else:
    from desk_speaker import speak_rule
    from oracle import BUILTINS, EVENT_FIELDS, FEATURES

DHAKA = timezone(timedelta(hours=6))
EVENT_TYPES = (
    "ANALYST_VERDICT",
    "BENEFICIARY_ADD",
    "BILL_PAY",
    "CARD_TXN",
    "DEVICE_CHANGE",
    "LOGIN",
    "MFS_CASHOUT",
    "PASSWORD_RESET",
    "REMITTANCE_IN",
    "SALARY_CREDIT",
    "SIM_SWAP",
    "TRANSFER",
)
DECISIONS = ("APPROVE", "HOLD", "DECLINE")
REASONS = (
    "ACCOUNT_TAKEOVER",
    "MULE_ACTIVITY",
    "SOCIAL_ENGINEERING_SCAM",
    "CARD_TESTING",
    "DORMANT_REACTIVATION",
    "NONE",
)
FEATURE_NAMES = tuple(sorted(FEATURES))
FACT_NAMES = (
    *sorted(EVENT_FIELDS),
    *sorted(BUILTINS),
    *FEATURE_NAMES,
    "unknown.risk_score",
)
EVENT_FIELD_TYPES = {
    "event.type": "str",
    "event.amount": "int",
    "event.account_id": "str",
    "event.customer.id": "str",
    "event.customer.segment": "str",
    "event.customer.age_band": "str",
    "event.customer.account_age_days": "int",
    "event.customer.last_active_days": "int",
    "event.customer.avg_monthly_out": "int",
    "event.customer.home_geo": "str",
    "event.geo": "str",
    "event.device_id": "str",
    "event.rail": "str",
    "event.memo": "str",
    "event.counterparty.account_id": "str",
    "event.counterparty.bank": "str",
    "event.counterparty.name": "str",
    "event.counterparty.first_seen": "str",
    "event.agent_id": "str",
    "event.card_id": "str",
    "event.merchant.id": "str",
    "event.merchant.category": "str",
    "event.merchant.country": "str",
    "event.entry_mode": "str",
    "event.biller_category": "str",
    "event.source": "str",
    "event.source_country": "str",
    "event.success": "bool",
    "event.old_device_id": "str",
    "event.new_device_id": "str",
    "event.method": "str",
    "event.beneficiary.account_id": "str",
    "event.beneficiary.bank": "str",
    "event.beneficiary.name": "str",
    "event.ref_seq": "int",
    "event.verdict": "str",
}
BUILTIN_TYPES = {
    "account.balance": "int",
    "txn.hour": "int",
    "txn.geo_is_home": "bool",
    "txn.amount_pct_of_monthly_avg": "int",
    "counterparty.is_new": "bool",
    "counterparty.first_seen_days": "int",
    "counterparty.confirmed_fraud": "bool",
    "counterparty.mins_since_beneficiary_add": "int",
}
ENUMS = {
    "event.customer.segment": ("STUDENT", "SALARIED", "BUSINESS", "ELDERLY", "EXPAT_FAMILY", "GENERAL"),
    "event.customer.age_band": ("18-25", "26-35", "36-45", "46-59", "60+"),
    "event.rail": ("NPSB", "BEFTN", "RTGS", "INTERNAL"),
    "event.entry_mode": ("ONLINE", "POS"),
    "event.verdict": ("FRAUD", "LEGIT"),
}
STRING_VALUES = (
    "Cash",
    "café",
    "Straße",
    "Dhaka",
    "Rajshahi",
    "DBBL",
    "GROCERY",
    "ELECTRICITY",
    "SMS_OTP",
    "CALL_CENTER",
)


def _fact_type(name: str) -> str:
    if name in EVENT_FIELD_TYPES:
        return EVENT_FIELD_TYPES[name]
    if name in BUILTIN_TYPES:
        return BUILTIN_TYPES[name]
    if name in BUILTINS:
        return BUILTIN_TYPES[name]
    if name.startswith("unknown."):
        return "int"
    spec = FEATURES[name]
    agg, value_path = spec[5], spec[6]
    if agg == "latest":
        return "str"
    if agg in ("count", "sum", "max", "distinct", "mins_since"):
        return "int"
    if value_path in ("memo", "method", "new_device_id"):
        return "str"
    return "int"


def _random_value(name: str, kind: str, rng: random.Random) -> Any:
    if name in ENUMS:
        return rng.choice(ENUMS[name])
    if kind == "bool":
        return rng.choice((True, False))
    if kind == "int":
        return rng.choice((0, 1, 2, 10, 100, 1000, 20000, rng.randint(0, 100000)))
    if kind == "str":
        return rng.choice(STRING_VALUES)
    raise AssertionError(kind)


def _leaf(rng: random.Random) -> dict[str, Any]:
    name = rng.choice(FACT_NAMES)
    kind = _fact_type(name)
    options = ["eq", "neq", "in", "not_in", "is_missing"]
    if kind == "int":
        options.extend(("gt", "gte", "lt", "lte"))
    if kind == "str":
        options.append("contains_any")
    op = rng.choice(options)
    if op == "is_missing":
        return {"fact": name, "op": op, "value": None}
    if op in ("in", "not_in"):
        if rng.randrange(12) == 0:
            values: list[Any] = []
        else:
            values = [_random_value(name, kind, rng) for _ in range(rng.randint(1, 3))]
            if kind == "bool" and rng.randrange(5) == 0:
                values.append(1)
        return {"fact": name, "op": op, "value": values}
    if op == "contains_any":
        return {
            "fact": name,
            "op": op,
            "value": rng.choice(([], [rng.choice(STRING_VALUES)], [rng.choice(STRING_VALUES), ""])),
        }
    return {"fact": name, "op": op, "value": _random_value(name, kind, rng)}


def _condition(rng: random.Random, depth: int = 0) -> dict[str, Any]:
    if depth >= 3 or rng.random() < 0.55:
        return _leaf(rng)
    kind = rng.choice(("all", "any", "not"))
    if kind == "not":
        return {"not": _condition(rng, depth + 1)}
    return {
        kind: [
            _condition(rng, depth + 1)
            for _ in range(rng.randint(0, 3))
        ]
    }


def _rule_set(rng: random.Random, version: str) -> tuple[dict[str, Any], dict[str, Any]]:
    rules: list[dict[str, Any]] = []
    compiled: list[dict[str, Any]] = []
    for index in range(rng.randint(1, 6)):
        condition = _condition(rng)
        # Ensure explicit coverage of unknown.* with not(neq) in the night.
        if index == 0 and rng.randrange(2) == 0:
            condition = {
                "not": {
                    "fact": "unknown.risk_score",
                    "op": "neq",
                    "value": rng.randint(0, 5),
                }
            }
        then = {
            "decision": rng.choice(DECISIONS),
            "reason": rng.choice(REASONS),
            "freeze": False,
        }
        if then["decision"] == "DECLINE":
            then["freeze"] = rng.randrange(4) == 0
        rule = {
            "id": f"R-{index + 1}",
            "priority": rng.choice((10, 20, 20, 30)),
            "enabled": rng.randrange(5) != 0,
            "when": condition,
            "then": then,
            "stop": rng.randrange(4) == 0,
        }
        text = speak_rule(rule, rng)
        rules.append({
            "id": rule["id"],
            "priority": rule["priority"],
            "enabled": rule["enabled"],
            "text": text,
        })
        compiled.append(rule)
    raw = {
        "version": version,
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": rules,
    }
    ast = {
        "version": version,
        "default": raw["default"],
        "rules": compiled,
    }
    return raw, ast


def _customer(account_index: int) -> dict[str, Any]:
    segments = ("STUDENT", "SALARIED", "BUSINESS", "GENERAL", "ELDERLY", "EXPAT_FAMILY")
    ages = ("18-25", "26-35", "36-45", "46-59", "60+")
    return {
        "id": f"C-{account_index + 1}",
        "segment": segments[account_index % len(segments)],
        "age_band": ages[account_index % len(ages)],
        "account_age_days": 400 + account_index,
        "last_active_days": account_index % 7,
        "avg_monthly_out": 20000 + account_index * 1000,
        "home_geo": "Dhaka" if account_index % 2 == 0 else "Rajshahi",
    }


def _event(
    kind: str,
    seq: int,
    ts: str,
    received_at: str,
    rng: random.Random,
    accounts: list[dict[str, Any]],
) -> dict[str, Any]:
    base: dict[str, Any] = {
        "session_id": "S-FUZZ",
        "seq": seq,
        "type": kind,
        "ts": ts,
        "received_at": received_at,
    }
    account_index = rng.randrange(len(accounts))
    account = accounts[account_index]
    customer = _customer(account_index)
    amount = rng.randint(1, 40000)
    if kind == "ANALYST_VERDICT":
        base.update({
            "ref_seq": rng.choice((rng.randint(1, max(1, seq - 1)), 99999)),
            "verdict": rng.choice(("FRAUD", "LEGIT")),
        })
    elif kind == "BENEFICIARY_ADD":
        base.update({
            "customer": customer,
            "beneficiary": {
                "account_id": f"X-{rng.randint(1, 8)}",
                "bank": "DBBL",
                "name": f"Beneficiary {rng.randint(1, 4)}",
            },
        })
    elif kind == "DEVICE_CHANGE":
        base.update({
            "customer": customer,
            "old_device_id": f"D-{rng.randint(1, 4)}",
            "new_device_id": f"D-{rng.randint(5, 8)}",
        })
    elif kind == "LOGIN":
        base.update({
            "customer": customer,
            "device_id": f"D-{rng.randint(1, 8)}",
            "geo": customer["home_geo"],
            "success": rng.choice((True, False)),
        })
    elif kind == "PASSWORD_RESET":
        base.update({
            "customer": customer,
            "device_id": f"D-{rng.randint(1, 8)}",
            "method": rng.choice(("SMS_OTP", "CALL_CENTER")),
        })
    elif kind == "SIM_SWAP":
        base["customer"] = customer
    elif kind == "TRANSFER":
        internal = rng.randrange(4) == 0 and len(accounts) > 1
        if internal:
            receiver = rng.choice([item for item in accounts if item["account_id"] != account["account_id"]])
            cp_id, bank = receiver["account_id"], "Byte City Bank"
            rail = "INTERNAL"
        else:
            cp_id, bank, rail = f"X-{rng.randint(1, 8)}", "Eastern Bank", rng.choice(("NPSB", "BEFTN", "RTGS"))
        first_seen = None if rng.randrange(3) == 0 else "2026-12-09"
        base.update({
            "customer": customer,
            "account_id": account["account_id"],
            "amount": amount,
            "rail": rail,
            "device_id": f"D-{rng.randint(1, 8)}",
            "geo": customer["home_geo"],
            "counterparty": {
                "account_id": cp_id,
                "bank": bank,
                "name": f"Payee {rng.randint(1, 8)}",
                "first_seen": first_seen,
            },
            "memo": rng.choice(("Cash", "café", None)),
        })
    elif kind == "MFS_CASHOUT":
        base.update({
            "customer": customer,
            "account_id": account["account_id"],
            "amount": amount,
            "agent_id": f"AG-{rng.randint(1, 5)}",
            "geo": customer["home_geo"],
            "memo": rng.choice(("Cash", "Grocery", None)),
        })
    elif kind == "CARD_TXN":
        base.update({
            "customer": customer,
            "account_id": account["account_id"],
            "amount": amount,
            "card_id": f"CARD-{account_index + 1}",
            "merchant": {
                "id": f"M-{rng.randint(1, 5)}",
                "category": rng.choice(("GROCERY", "ELECTRONICS")),
                "country": "BD",
            },
            "entry_mode": rng.choice(("ONLINE", "POS")),
        })
    elif kind == "BILL_PAY":
        base.update({
            "customer": customer,
            "account_id": account["account_id"],
            "amount": amount,
            "biller_category": rng.choice(("ELECTRICITY", "GAS")),
        })
    elif kind == "SALARY_CREDIT":
        base.update({
            "customer": customer,
            "account_id": account["account_id"],
            "amount": amount,
            "source": "ACME",
        })
    elif kind == "REMITTANCE_IN":
        base.update({
            "customer": customer,
            "account_id": account["account_id"],
            "amount": amount,
            "source_country": rng.choice(("AE", "GB")),
        })
    return base


def generate_night(seed: int) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
    rng = random.Random(seed)
    account_count = rng.randint(2, 6)
    accounts = [
        {
            "account_id": f"A-{index + 1}",
            "customer_id": f"C-{index + 1}",
            "balance": 1_000_000,
        }
        for index in range(account_count)
    ]
    event_count = rng.randint(20, 120)
    event_types = list(EVENT_TYPES)
    rng.shuffle(event_types)
    update_at = max(4, min(event_count - 2, event_count // 2))
    sequence = list(event_types)
    while len(sequence) < event_count - 3:
        sequence.insert(
            rng.randint(1, len(sequence)),
            rng.choice(EVENT_TYPES),
        )
    sequence.insert(update_at - 1, "RULES_UPDATE")
    sequence = ["SESSION_START", *sequence, "SESSION_END"]

    start = datetime(2026, 12, 10, 22, 0, tzinfo=DHAKA)
    current = start
    initial_rules, initial_ast = _rule_set(rng, "R-1")
    updated_rules, updated_ast = _rule_set(rng, "R-2")
    texts: dict[str, dict[str, Any]] = {}
    for ast in (initial_ast, updated_ast):
        for rule in ast["rules"]:
            raw_rule = next(
                item for item in (
                    initial_rules["rules"] if ast is initial_ast else updated_rules["rules"]
                )
                if item["id"] == rule["id"]
            )
            texts[raw_rule["text"]] = rule

    events: list[dict[str, Any]] = []
    for seq, kind in enumerate(sequence, 1):
        if seq > 1:
            if seq % 10 == 0:
                current += timedelta(seconds=600)
            elif seq % 10 == 1:
                current += timedelta(seconds=601)
            else:
                current += timedelta(seconds=rng.randint(5, 180))
        ts = current.strftime("%Y-%m-%dT%H:%M:%S+06:00")
        received = (current + timedelta(seconds=rng.randint(0, 5))).strftime("%Y-%m-%dT%H:%M:%S+06:00")
        if kind == "SESSION_START":
            event = {
                "session_id": "S-FUZZ",
                "seq": seq,
                "type": kind,
                "ts": ts,
                "received_at": received,
                "config": {
                    "night_start": start.strftime("%Y-%m-%dT%H:%M:%S+06:00"),
                    "night_end": (start + timedelta(hours=8)).strftime("%Y-%m-%dT%H:%M:%S+06:00"),
                    "hold_capacity_per_hour": rng.randint(1, 5),
                    "gap_timeout_ms": 1500,
                    "accounts": accounts,
                    "rules": initial_rules,
                },
                "_oracle_ruleset": initial_ast,
            }
        elif kind == "RULES_UPDATE":
            event = {
                "session_id": "S-FUZZ",
                "seq": seq,
                "type": kind,
                "ts": ts,
                "received_at": received,
                "rules": updated_rules,
                "_oracle_ruleset": updated_ast,
            }
        elif kind == "SESSION_END":
            event = {
                "session_id": "S-FUZZ",
                "seq": seq,
                "type": kind,
                "ts": ts,
                "received_at": received,
            }
        else:
            event = _event(kind, seq, ts, received, rng, accounts)
        events.append(event)
    return events, texts


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed", type=int, required=True)
    parser.add_argument("--dump", action="store_true", help="print the generated night and rule table as JSON")
    args = parser.parse_args()
    events, registry = generate_night(args.seed)
    if args.dump:
        print(json.dumps({"events": events, "rule_text_to_ast": registry}, indent=2))
    else:
        print(f"seed={args.seed} events={len(events)} rules={len(registry)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
