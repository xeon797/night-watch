"""Table-driven tests for event validation (PS §7, §8.4)."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import pytest

from nightwatch.validation import ValidationError, validate


def _base_customer() -> dict[str, Any]:
    return {
        "id": "C-113",
        "segment": "SALARIED",
        "age_band": "26-35",
        "account_age_days": 1460,
        "last_active_days": 1,
        "avg_monthly_out": 30000,
        "home_geo": "Rajshahi",
    }


def _env(ev_type: str, seq: int = 2) -> dict[str, Any]:
    return {
        "session_id": "S-014",
        "seq": seq,
        "type": ev_type,
        "ts": "2026-12-10T23:20:00+06:00",
        "received_at": "2026-12-10T23:20:03+06:00",
    }


VALID_EVENTS: dict[str, dict[str, Any]] = {
    "SESSION_START": {
        **_env("SESSION_START", seq=1),
        "config": {
            "night_start": "2026-12-10T22:30:00+06:00",
            "night_end": "2026-12-11T04:00:00+06:00",
            "hold_capacity_per_hour": 5,
            "gap_timeout_ms": 1500,
            "accounts": [{"account_id": "A-113", "customer_id": "C-113", "balance": 80000}],
            "rules": {"version": "R-1", "default": {"decision": "APPROVE", "reason": "NONE"}, "rules": []},
        },
    },
    "SESSION_END": _env("SESSION_END", seq=10),
    "RULES_UPDATE": {
        **_env("RULES_UPDATE"),
        "rules": {"version": "R-2", "default": {"decision": "APPROVE", "reason": "NONE"}, "rules": []},
    },
    "ANALYST_VERDICT": {**_env("ANALYST_VERDICT"), "ref_seq": 1, "verdict": "FRAUD"},
    "SIM_SWAP": {**_env("SIM_SWAP"), "customer": _base_customer()},
    "LOGIN": {**_env("LOGIN"), "customer": _base_customer(), "device_id": "D-1", "geo": "Dhaka", "success": False},
    "DEVICE_CHANGE": {
        **_env("DEVICE_CHANGE"),
        "customer": _base_customer(),
        "old_device_id": "D-1",
        "new_device_id": "D-2",
    },
    "PASSWORD_RESET": {**_env("PASSWORD_RESET"), "customer": _base_customer(), "device_id": "D-1", "method": "SMS_OTP"},
    "BENEFICIARY_ADD": {
        **_env("BENEFICIARY_ADD"),
        "customer": _base_customer(),
        "beneficiary": {"account_id": "X-1", "bank": "DBBL", "name": "Karim"},
    },
    "TRANSFER": {
        **_env("TRANSFER"),
        "customer": _base_customer(),
        "account_id": "A-113",
        "amount": 15000,
        "rail": "NPSB",
        "device_id": "D-ff02",
        "geo": "Dhaka",
        "counterparty": {
            "account_id": "X-771",
            "bank": "Eastern Bank",
            "name": "Rakib Traders",
            "first_seen": None,
        },
        "memo": "invest bonus",
    },
    "MFS_CASHOUT": {
        **_env("MFS_CASHOUT"),
        "customer": _base_customer(),
        "account_id": "A-113",
        "amount": 5000,
        "agent_id": "AG-1",
        "geo": "Dhaka",
    },
    "CARD_TXN": {
        **_env("CARD_TXN"),
        "customer": _base_customer(),
        "account_id": "A-113",
        "amount": 1200,
        "card_id": "CARD-1",
        "merchant": {"id": "M-1", "category": "GROCERY", "country": "BD"},
        "entry_mode": "POS",
    },
    "BILL_PAY": {
        **_env("BILL_PAY"),
        "customer": _base_customer(),
        "account_id": "A-113",
        "amount": 800,
        "biller_category": "ELECTRICITY",
    },
    "SALARY_CREDIT": {
        **_env("SALARY_CREDIT"),
        "customer": _base_customer(),
        "account_id": "A-113",
        "amount": 50000,
        "source": "Acme Corp",
    },
    "REMITTANCE_IN": {
        **_env("REMITTANCE_IN"),
        "customer": _base_customer(),
        "account_id": "A-113",
        "amount": 25000,
        "source_country": "AE",
    },
}


@pytest.mark.parametrize("ev_type", sorted(VALID_EVENTS.keys()))
def test_valid_event_all_types(ev_type: str) -> None:
    ev = copy.deepcopy(VALID_EVENTS[ev_type])
    ev["extra_unlisted_field"] = "ignored"
    res = validate(ev)
    assert isinstance(res, dict)


def test_night_0_events_all_valid() -> None:
    data = json.loads(Path("tests/data/Night_Watch_Night_0.json").read_text(encoding="utf-8"))
    for delivery in data["deliveries"]:
        res = validate(delivery["event"])
        assert isinstance(res, dict)


def test_malformed_json_non_dict() -> None:
    for bad in ([1, 2], "hello", None, 123):
        res = validate(bad)
        assert res == ValidationError(400, "MALFORMED_JSON")


def test_unknown_type() -> None:
    ev = copy.deepcopy(VALID_EVENTS["SESSION_END"])
    ev["type"] = "CRYPTO_BUY"
    assert validate(ev) == ValidationError(400, "UNKNOWN_TYPE")


@pytest.mark.parametrize(
    "ev_type,missing_key",
    [
        ("SESSION_START", "config"),
        ("RULES_UPDATE", "rules"),
        ("ANALYST_VERDICT", "verdict"),
        ("SIM_SWAP", "customer"),
        ("LOGIN", "success"),
        ("DEVICE_CHANGE", "new_device_id"),
        ("PASSWORD_RESET", "method"),
        ("BENEFICIARY_ADD", "beneficiary"),
        ("TRANSFER", "counterparty"),
        ("MFS_CASHOUT", "agent_id"),
        ("CARD_TXN", "merchant"),
        ("BILL_PAY", "biller_category"),
        ("SALARY_CREDIT", "source"),
        ("REMITTANCE_IN", "source_country"),
        ("SESSION_END", "ts"),
    ],
)
def test_missing_and_null_required_field_per_type(ev_type: str, missing_key: str) -> None:
    ev_absent = copy.deepcopy(VALID_EVENTS[ev_type])
    del ev_absent[missing_key]
    assert validate(ev_absent) == ValidationError(400, "MISSING_FIELD")

    ev_null = copy.deepcopy(VALID_EVENTS[ev_type])
    ev_null[missing_key] = None
    assert validate(ev_null) == ValidationError(400, "MISSING_FIELD")


def test_optional_memo_and_first_seen_null() -> None:
    tr = copy.deepcopy(VALID_EVENTS["TRANSFER"])
    del tr["memo"]
    assert isinstance(validate(tr), dict)
    tr["memo"] = None
    assert isinstance(validate(tr), dict)
    tr["memo"] = 123
    assert validate(tr) == ValidationError(400, "INVALID_FIELD")

    # first_seen key required, value may be null or YYYY-MM-DD
    tr_cp = copy.deepcopy(VALID_EVENTS["TRANSFER"])
    del tr_cp["counterparty"]["first_seen"]
    assert validate(tr_cp) == ValidationError(400, "MISSING_FIELD")

    tr_cp["counterparty"]["first_seen"] = "2026-02-30"
    assert validate(tr_cp) == ValidationError(400, "INVALID_FIELD")

    tr_cp["counterparty"]["first_seen"] = "2026-01-15"
    assert isinstance(validate(tr_cp), dict)


@pytest.mark.parametrize(
    "mutator",
    [
        lambda e: e.update({"seq": True}),  # bool-as-int
        lambda e: e.update({"seq": 0}),
        lambda e: e.update({"amount": True}),  # bool-as-int
        lambda e: e.update({"amount": 0}),
        lambda e: e.update({"amount": -100}),
        lambda e: e.update({"amount": 15.5}),
        lambda e: e.update({"rail": "SWIFT"}),
        lambda e: e.update({"ts": "2026-12-10T23:20:00Z"}),
        lambda e: e.update({"ts": "2026-02-29T23:20:00+06:00"}),
        lambda e: e["customer"].update({"segment": "VIP"}),
        lambda e: e["customer"].update({"age_band": "70+"}),
        lambda e: e["customer"].update({"avg_monthly_out": True}),
    ],
)
def test_invalid_fields_on_transfer(mutator: Any) -> None:
    ev = copy.deepcopy(VALID_EVENTS["TRANSFER"])
    mutator(ev)
    assert validate(ev) == ValidationError(400, "INVALID_FIELD")


def test_invalid_enums_on_card_and_verdict() -> None:
    card = copy.deepcopy(VALID_EVENTS["CARD_TXN"])
    card["entry_mode"] = "TAP"
    assert validate(card) == ValidationError(400, "INVALID_FIELD")

    ver = copy.deepcopy(VALID_EVENTS["ANALYST_VERDICT"])
    ver["verdict"] = "MAYBE"
    assert validate(ver) == ValidationError(400, "INVALID_FIELD")
