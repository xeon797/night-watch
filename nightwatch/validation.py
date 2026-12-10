"""Hand-written event validation per PS §7 and §8.4."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from nightwatch.rules.keywords import ALL_EVENT_TYPES

# D5: Fixed UTC+06:00 (Dhaka has no DST)
DHAKA_TZ = timezone(timedelta(hours=6))

_TS_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})\+06:00$")
_DATE_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})$")

VALID_RAILS = frozenset({"NPSB", "BEFTN", "RTGS", "INTERNAL"})
VALID_ENTRY_MODES = frozenset({"ONLINE", "POS"})
VALID_VERDICTS = frozenset({"FRAUD", "LEGIT"})
VALID_SEGMENTS = frozenset({"STUDENT", "SALARIED", "BUSINESS", "ELDERLY", "EXPAT_FAMILY", "GENERAL"})
VALID_AGE_BANDS = frozenset({"18-25", "26-35", "36-45", "46-59", "60+"})


@dataclass(frozen=True, slots=True)
class ValidationError:
    """Validation failure with HTTP status and PS §8.4 error code."""

    status: int
    code: str

    def to_dict(self) -> dict[str, str]:
        return {"error": self.code}


def make_error(status: int, code: str) -> ValidationError:
    """Hook for session/pipeline layers to construct PS §8.4 errors."""
    return ValidationError(status=status, code=code)


def _is_int(v: Any) -> bool:
    """Strict JSON integer check; bool is NOT an int in JSON (RL §1.4)."""
    return isinstance(v, int) and not isinstance(v, bool)


def parse_dhaka_ts(value: Any) -> int | None:
    """Parse YYYY-MM-DDTHH:MM:SS+06:00 to integer epoch seconds, or None if invalid."""
    if not isinstance(value, str):
        return None
    m = _TS_RE.match(value)
    if m is None:
        return None
    year, month, day, hour, minute, second = (int(g) for g in m.groups())
    try:
        dt = datetime(year, month, day, hour, minute, second, tzinfo=DHAKA_TZ)
    except ValueError:
        return None
    return int(dt.timestamp())


def parse_dhaka_date(value: Any) -> bool:
    """Return True if value is a valid YYYY-MM-DD calendar date."""
    if not isinstance(value, str):
        return False
    m = _DATE_RE.match(value)
    if m is None:
        return False
    year, month, day = (int(g) for g in m.groups())
    try:
        datetime(year, month, day, tzinfo=DHAKA_TZ)
    except ValueError:
        return False
    return True


def _require_present(obj: dict[str, Any], key: str) -> tuple[Any, ValidationError | None]:
    if key not in obj or obj[key] is None:
        return None, ValidationError(400, "MISSING_FIELD")
    return obj[key], None


def _require_str(obj: dict[str, Any], key: str) -> ValidationError | None:
    val, err = _require_present(obj, key)
    if err is not None:
        return err
    if not isinstance(val, str):
        return ValidationError(400, "INVALID_FIELD")
    return None


def _require_int(obj: dict[str, Any], key: str, *, min_value: int | None = None) -> ValidationError | None:
    val, err = _require_present(obj, key)
    if err is not None:
        return err
    if not _is_int(val):
        return ValidationError(400, "INVALID_FIELD")
    if min_value is not None and val < min_value:
        return ValidationError(400, "INVALID_FIELD")
    return None


def _require_bool(obj: dict[str, Any], key: str) -> ValidationError | None:
    val, err = _require_present(obj, key)
    if err is not None:
        return err
    if not isinstance(val, bool):
        return ValidationError(400, "INVALID_FIELD")
    return None


def _require_enum(obj: dict[str, Any], key: str, allowed: frozenset[str]) -> ValidationError | None:
    val, err = _require_present(obj, key)
    if err is not None:
        return err
    if not isinstance(val, str) or val not in allowed:
        return ValidationError(400, "INVALID_FIELD")
    return None


def _require_ts(obj: dict[str, Any], key: str) -> ValidationError | None:
    val, err = _require_present(obj, key)
    if err is not None:
        return err
    if parse_dhaka_ts(val) is None:
        return ValidationError(400, "INVALID_FIELD")
    return None


def _optional_str(obj: dict[str, Any], key: str) -> ValidationError | None:
    if key not in obj or obj[key] is None:
        return None
    if not isinstance(obj[key], str):
        return ValidationError(400, "INVALID_FIELD")
    return None


def _validate_customer(obj: dict[str, Any]) -> ValidationError | None:
    cust, err = _require_present(obj, "customer")
    if err is not None:
        return err
    if not isinstance(cust, dict):
        return ValidationError(400, "INVALID_FIELD")
    for fn in (
        _require_str(cust, "id"),
        _require_enum(cust, "segment", VALID_SEGMENTS),
        _require_enum(cust, "age_band", VALID_AGE_BANDS),
        _require_int(cust, "account_age_days", min_value=0),
        _require_int(cust, "last_active_days", min_value=0),
        _require_int(cust, "avg_monthly_out", min_value=0),
        _require_str(cust, "home_geo"),
    ):
        if fn is not None:
            return fn
    return None


def _validate_counterparty(obj: dict[str, Any]) -> ValidationError | None:
    cp, err = _require_present(obj, "counterparty")
    if err is not None:
        return err
    if not isinstance(cp, dict):
        return ValidationError(400, "INVALID_FIELD")
    for fn in (
        _require_str(cp, "account_id"),
        _require_str(cp, "bank"),
        _require_str(cp, "name"),
    ):
        if fn is not None:
            return fn
    # PS §7.6: first_seen key itself is required, but value may be null or YYYY-MM-DD
    if "first_seen" not in cp:
        return ValidationError(400, "MISSING_FIELD")
    fs = cp["first_seen"]
    if fs is not None and not parse_dhaka_date(fs):
        return ValidationError(400, "INVALID_FIELD")
    return None


def _validate_beneficiary(obj: dict[str, Any]) -> ValidationError | None:
    ben, err = _require_present(obj, "beneficiary")
    if err is not None:
        return err
    if not isinstance(ben, dict):
        return ValidationError(400, "INVALID_FIELD")
    for fn in (
        _require_str(ben, "account_id"),
        _require_str(ben, "bank"),
        _require_str(ben, "name"),
    ):
        if fn is not None:
            return fn
    return None


def _validate_merchant(obj: dict[str, Any]) -> ValidationError | None:
    merch, err = _require_present(obj, "merchant")
    if err is not None:
        return err
    if not isinstance(merch, dict):
        return ValidationError(400, "INVALID_FIELD")
    for fn in (
        _require_str(merch, "id"),
        _require_str(merch, "category"),
        _require_str(merch, "country"),
    ):
        if fn is not None:
            return fn
    return None


def _validate_config(obj: dict[str, Any]) -> ValidationError | None:
    cfg, err = _require_present(obj, "config")
    if err is not None:
        return err
    if not isinstance(cfg, dict):
        return ValidationError(400, "INVALID_FIELD")
    for fn in (
        _require_ts(cfg, "night_start"),
        _require_ts(cfg, "night_end"),
        _require_int(cfg, "hold_capacity_per_hour", min_value=0),
        _require_int(cfg, "gap_timeout_ms", min_value=0),
    ):
        if fn is not None:
            return fn
    accts, err = _require_present(cfg, "accounts")
    if err is not None:
        return err
    if not isinstance(accts, list):
        return ValidationError(400, "INVALID_FIELD")
    for acct in accts:
        if not isinstance(acct, dict):
            return ValidationError(400, "INVALID_FIELD")
        for fn in (
            _require_str(acct, "account_id"),
            _require_str(acct, "customer_id"),
            _require_int(acct, "balance", min_value=0),
        ):
            if fn is not None:
                return fn
    rules, err = _require_present(cfg, "rules")
    if err is not None:
        return err
    if not isinstance(rules, dict):
        return ValidationError(400, "INVALID_FIELD")
    return None


def validate(raw: Any) -> dict[str, Any] | ValidationError:
    """Validate a raw decoded JSON payload against PS §7 and §8.4.

    Returns the validated event dict on success, or ValidationError on failure.
    """
    if not isinstance(raw, dict):
        return ValidationError(400, "MALFORMED_JSON")

    # Envelope (PS §7.2)
    for fn in (
        _require_str(raw, "session_id"),
        _require_int(raw, "seq", min_value=1),
    ):
        if fn is not None:
            return fn

    ev_type, err = _require_present(raw, "type")
    if err is not None:
        return err
    if not isinstance(ev_type, str):
        return ValidationError(400, "INVALID_FIELD")
    if ev_type not in ALL_EVENT_TYPES:
        return ValidationError(400, "UNKNOWN_TYPE")

    for fn in (_require_ts(raw, "ts"), _require_ts(raw, "received_at")):
        if fn is not None:
            return fn

    # Per-type fields (PS §7.3-7.7)
    checks: list[ValidationError | None] = []
    if ev_type == "SESSION_START":
        checks.append(_validate_config(raw))
    elif ev_type == "SESSION_END":
        pass
    elif ev_type == "RULES_UPDATE":
        rules, r_err = _require_present(raw, "rules")
        if r_err is not None:
            checks.append(r_err)
        elif not isinstance(rules, dict):
            checks.append(ValidationError(400, "INVALID_FIELD"))
    elif ev_type == "ANALYST_VERDICT":
        checks.extend([
            _require_int(raw, "ref_seq", min_value=1),
            _require_enum(raw, "verdict", VALID_VERDICTS),
        ])
    elif ev_type == "SIM_SWAP":
        checks.append(_validate_customer(raw))
    elif ev_type == "LOGIN":
        checks.extend([
            _validate_customer(raw),
            _require_str(raw, "device_id"),
            _require_str(raw, "geo"),
            _require_bool(raw, "success"),
        ])
    elif ev_type == "DEVICE_CHANGE":
        checks.extend([
            _validate_customer(raw),
            _require_str(raw, "old_device_id"),
            _require_str(raw, "new_device_id"),
        ])
    elif ev_type == "PASSWORD_RESET":
        checks.extend([
            _validate_customer(raw),
            _require_str(raw, "device_id"),
            _require_str(raw, "method"),
        ])
    elif ev_type == "BENEFICIARY_ADD":
        checks.extend([
            _validate_customer(raw),
            _validate_beneficiary(raw),
        ])
    elif ev_type == "TRANSFER":
        checks.extend([
            _validate_customer(raw),
            _require_str(raw, "account_id"),
            _require_int(raw, "amount", min_value=1),
            _require_enum(raw, "rail", VALID_RAILS),
            _require_str(raw, "device_id"),
            _require_str(raw, "geo"),
            _validate_counterparty(raw),
            _optional_str(raw, "memo"),
        ])
    elif ev_type == "MFS_CASHOUT":
        checks.extend([
            _validate_customer(raw),
            _require_str(raw, "account_id"),
            _require_int(raw, "amount", min_value=1),
            _require_str(raw, "agent_id"),
            _require_str(raw, "geo"),
            _optional_str(raw, "memo"),
        ])
    elif ev_type == "CARD_TXN":
        checks.extend([
            _validate_customer(raw),
            _require_str(raw, "account_id"),
            _require_int(raw, "amount", min_value=1),
            _require_str(raw, "card_id"),
            _validate_merchant(raw),
            _require_enum(raw, "entry_mode", VALID_ENTRY_MODES),
        ])
    elif ev_type == "BILL_PAY":
        checks.extend([
            _validate_customer(raw),
            _require_str(raw, "account_id"),
            _require_int(raw, "amount", min_value=1),
            _require_str(raw, "biller_category"),
        ])
    elif ev_type == "SALARY_CREDIT":
        checks.extend([
            _validate_customer(raw),
            _require_str(raw, "account_id"),
            _require_int(raw, "amount", min_value=1),
            _require_str(raw, "source"),
        ])
    elif ev_type == "REMITTANCE_IN":
        checks.extend([
            _validate_customer(raw),
            _require_str(raw, "account_id"),
            _require_int(raw, "amount", min_value=1),
            _require_str(raw, "source_country"),
        ])

    for err_item in checks:
        if err_item is not None:
            return err_item

    return raw
