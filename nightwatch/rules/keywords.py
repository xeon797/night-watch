"""Rule Language §2 keyword table as declarative data."""

from __future__ import annotations

from typing import Any

# RL §2: Event types (12 rule-visible types) + PS §7.3 lifecycle types
RULE_EVENT_TYPES: frozenset[str] = frozenset({
    "LOGIN",
    "DEVICE_CHANGE",
    "SIM_SWAP",
    "PASSWORD_RESET",
    "BENEFICIARY_ADD",
    "TRANSFER",
    "MFS_CASHOUT",
    "CARD_TXN",
    "BILL_PAY",
    "SALARY_CREDIT",
    "REMITTANCE_IN",
    "ANALYST_VERDICT",
})

ALL_EVENT_TYPES: frozenset[str] = RULE_EVENT_TYPES | frozenset({
    "SESSION_START",
    "SESSION_END",
    "RULES_UPDATE",
})

MONEY_IN_TYPES: frozenset[str] = frozenset({"SALARY_CREDIT", "REMITTANCE_IN"})
MONEY_OUT_TYPES: frozenset[str] = frozenset({"TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"})
MONEY_TYPES: frozenset[str] = MONEY_IN_TYPES | MONEY_OUT_TYPES

# RL §2: Event fields (event.<path>)
EVENT_FIELDS: frozenset[str] = frozenset({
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
})

# RL §2: Built-in facts
BUILTIN_FACTS: frozenset[str] = frozenset({
    "account.balance",
    "txn.hour",
    "txn.geo_is_home",
    "txn.amount_pct_of_monthly_avg",
    "counterparty.is_new",
    "counterparty.first_seen_days",
    "counterparty.confirmed_fraud",
    "counterparty.mins_since_beneficiary_add",
})

# RL §2: Outcome words
DECISION_WORDS: frozenset[str] = frozenset({"APPROVE", "HOLD", "DECLINE"})
REASON_CODES: frozenset[str] = frozenset({
    "ACCOUNT_TAKEOVER",
    "MULE_ACTIVITY",
    "SOCIAL_ENGINEERING_SCAM",
    "CARD_TESTING",
    "DORMANT_REACTIVATION",
    "NONE",
})
OUTCOME_FLAGS: frozenset[str] = frozenset({"freeze", "stop", "continue"})

OUTGOING_PAYMENT_TYPES: list[str] = ["TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"]


def _feat(
    name: str,
    types: list[str],
    key: str,
    window_min: int | None,
    include_current: bool,
    filter_pred: tuple[str, str, Any] | None,
    agg: str,
    value_field: str | None,
    default: int | None,
) -> dict[str, Any]:
    return {
        "name": name,
        "types": types,
        "key": key,
        "window_min": window_min,
        "include_current": include_current,
        "filter": filter_pred,
        "agg": agg,
        "value_field": value_field,
        "default": default,
    }


def _build_feature_specs() -> dict[str, dict[str, Any]]:
    specs: list[dict[str, Any]] = [
        _feat("f.agents_90m", ["MFS_CASHOUT"], "account_id", 90, True, None, "distinct", "agent_id", 0),
        _feat("f.bills_20m", ["BILL_PAY"], "account_id", 20, False, None, "count", None, 0),
        _feat("f.card_30m", ["CARD_TXN"], "card_id", 30, False, None, "count", None, 0),
        _feat("f.card_cnt_5m", ["CARD_TXN"], "card_id", 5, False, None, "count", None, 0),
        _feat("f.card_count_10m", ["CARD_TXN"], "card_id", 10, False, None, "count", None, 0),
        _feat("f.card_max_120m", ["CARD_TXN"], "card_id", 120, True, None, "max", "amount", None),
        _feat("f.card_max_30m", ["CARD_TXN"], "card_id", 30, False, None, "max", "amount", None),
        _feat("f.card_txn_15m", ["CARD_TXN"], "card_id", 15, False, None, "count", None, 0),
        _feat("f.cash_count_60m", ["MFS_CASHOUT"], "customer.id", 60, False, None, "count", None, 0),
        _feat("f.cash_max_45m", ["MFS_CASHOUT"], "account_id", 45, False, None, "max", "amount", None),
        _feat("f.cashouts_10m", ["MFS_CASHOUT"], "account_id", 10, False, None, "count", None, 0),
        _feat("f.cp_senders_30m", ["TRANSFER"], "counterparty.account_id", 30, True, None, "distinct", "account_id", 0),
        _feat("f.cust_amt_60m", ["TRANSFER", "LOGIN"], "customer.id", 60, False, None, "sum", "amount", 0),
        _feat("f.dev_big_60m", ["TRANSFER", "MFS_CASHOUT"], "device_id", 60, False, ("gte", "amount", 10000), "count", None, 0),
        _feat("f.dev_fail_30m", ["LOGIN"], "device_id", 30, False, ("eq", "success", False), "count", None, 0),
        _feat("f.dev_people_60m", ["LOGIN", "TRANSFER"], "device_id", 60, False, None, "distinct", "customer.id", 0),
        _feat("f.devices_60m", ["LOGIN"], "customer.id", 60, False, None, "distinct", "device_id", 0),
        _feat("f.failed_25m", ["LOGIN"], "customer.id", 25, False, ("eq", "success", False), "count", None, 0),
        _feat("f.last_memo", ["TRANSFER"], "account_id", None, False, None, "latest_field", "memo", None),
        _feat("f.last_out_memo", ["TRANSFER", "MFS_CASHOUT"], "account_id", None, False, None, "latest_field", "memo", None),
        _feat("f.last_reset_method", ["PASSWORD_RESET"], "customer.id", None, False, None, "latest_field", "method", None),
        _feat("f.mins_since_device_change", ["DEVICE_CHANGE"], "customer.id", None, False, None, "mins_since", None, None),
        _feat("f.mins_since_fail", ["LOGIN"], "customer.id", None, False, ("eq", "success", False), "mins_since", None, None),
        _feat("f.mins_since_login", ["LOGIN"], "customer.id", None, False, ("eq", "success", True), "mins_since", None, None),
        _feat("f.mins_since_out", OUTGOING_PAYMENT_TYPES, "account_id", None, False, None, "mins_since", None, None),
        _feat("f.mins_since_reset", ["PASSWORD_RESET"], "customer.id", None, False, None, "mins_since", None, None),
        _feat("f.mins_since_sim_swap", ["SIM_SWAP"], "customer.id", None, False, None, "mins_since", None, None),
        _feat("f.new_device", ["DEVICE_CHANGE"], "customer.id", None, False, None, "latest_field", "new_device_id", None),
        _feat("f.out_cnt_60m", OUTGOING_PAYMENT_TYPES, "account_id", 60, False, None, "count", None, 0),
        _feat("f.out_new_sum_90m", ["TRANSFER"], "account_id", 90, False, ("is_missing", "counterparty.first_seen", None), "sum", "amount", 0),
        _feat("f.out_sum_30m_inc", OUTGOING_PAYMENT_TYPES, "account_id", 30, True, None, "sum", "amount", 0),
        _feat("f.payers_60m", ["TRANSFER"], "counterparty.account_id", 60, False, None, "distinct", "account_id", 0),
        _feat("f.senders_15m", ["TRANSFER"], "counterparty.account_id", 15, True, None, "distinct", "account_id", 0),
        _feat("f.senders_to_cp_60m", ["TRANSFER"], "counterparty.account_id", 60, True, None, "distinct", "account_id", 0),
        _feat("f.small_card_10m", ["CARD_TXN"], "card_id", 10, False, ("lte", "amount", 100), "count", None, 0),
        _feat("f.tr_max_60m", ["TRANSFER"], "account_id", 60, False, None, "max", "amount", None),
    ]

    # Expand templated features (RL §2)
    for n in (20, 30, 45, 60):
        specs.append(
            _feat(f"f.failed_logins_{n}m", ["LOGIN"], "customer.id", n, False, ("eq", "success", False), "count", None, 0)
        )
    for n in (10, 15, 20, 25, 30):
        specs.append(
            _feat(f"f.out_count_{n}m", OUTGOING_PAYMENT_TYPES, "account_id", n, False, None, "count", None, 0)
        )
    for n in (15, 30, 60, 90):
        specs.append(
            _feat(f"f.out_sum_{n}m", OUTGOING_PAYMENT_TYPES, "account_id", n, False, None, "sum", "amount", 0)
        )

    return {s["name"]: s for s in sorted(specs, key=lambda item: item["name"])}


FEATURE_SPECS: dict[str, dict[str, Any]] = _build_feature_specs()
FEATURE_NAMES: frozenset[str] = frozenset(FEATURE_SPECS.keys())

# All valid fact keywords that can appear in a rule's leaf {"fact": ...} (RL §1.5, §2)
KEYWORD_SET: frozenset[str] = EVENT_FIELDS | BUILTIN_FACTS | FEATURE_NAMES


def is_known_keyword(name: str) -> bool:
    """Return True if `name` is a known fact keyword in RL §2."""
    return name in KEYWORD_SET


def is_feature(name: str) -> bool:
    """Return True if `name` is a known f.<name> feature."""
    return name in FEATURE_SPECS


def get_feature_spec(name: str) -> dict[str, Any] | None:
    """Return the declarative feature spec dict, or None if unknown."""
    return FEATURE_SPECS.get(name)


# ---------------------------------------------------------------------------
# Value types per fact keyword (RL §2 types; needed by the compiler verifier).
#
# "int"    - whole numbers only
# "bool"   - true/false only (never a number)
# "str"    - text only
# "any"    - the keyword may hold any JSON type (e.g. event.type, event.verdict)
# ---------------------------------------------------------------------------

_BUILTIN_FACT_TYPES: dict[str, str] = {
    "account.balance": "int",
    "txn.hour": "int",
    "txn.geo_is_home": "bool",
    "txn.amount_pct_of_monthly_avg": "int",
    "counterparty.is_new": "bool",
    "counterparty.first_seen_days": "int",
    "counterparty.confirmed_fraud": "bool",
    "counterparty.mins_since_beneficiary_add": "int",
}

_EVENT_FIELD_TYPES: dict[str, str] = {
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

# Features whose aggregate yields a number (count / sum / max / mins_since).
_NUMERIC_AGGS = frozenset({"count", "sum", "max", "mins_since"})

# Features that read a text field off the latest qualifying event.
_LATEST_FIELD_FEATURES: dict[str, str] = {
    "f.last_memo": "str",
    "f.last_out_memo": "str",
    "f.last_reset_method": "str",
    "f.new_device": "str",
}


def _build_fact_types() -> dict[str, str]:
    types: dict[str, str] = {}
    types.update(_BUILTIN_FACT_TYPES)
    types.update(_EVENT_FIELD_TYPES)
    for name, spec in FEATURE_SPECS.items():
        if name in _LATEST_FIELD_FEATURES:
            types[name] = _LATEST_FIELD_FEATURES[name]
        elif spec["agg"] in _NUMERIC_AGGS:
            types[name] = "int"
        else:
            types[name] = "any"
    return types


#: Value type of every fact keyword (RL §2). Unknown facts are absent here.
FACT_TYPES: dict[str, str] = _build_fact_types()


def fact_type(name: str) -> str | None:
    """Return the declared value type of a fact keyword, or None if unknown."""
    return FACT_TYPES.get(name)
