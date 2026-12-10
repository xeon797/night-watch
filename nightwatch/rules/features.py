"""Generic declarative feature computation engine (RL §1.6, §2)."""

from __future__ import annotations

from typing import Any

from nightwatch.history import History, get_dotted_path
from nightwatch.rules.evaluator import _is_strict_int, _json_type, _strict_eq
from nightwatch.rules.keywords import get_feature_spec
from nightwatch.validation import parse_dhaka_ts


def _passes_filter(event: dict[str, Any], pred: tuple[str, str, Any]) -> bool:
    op, path, target = pred
    val = get_dotted_path(event, path)
    if op == "is_missing":
        return val is None
    if val is None:
        return False
    if op == "eq":
        return _strict_eq(val, target)
    if op == "gte":
        return _is_strict_int(val) and val >= target
    if op == "lte":
        return _is_strict_int(val) and val <= target
    return False


def compute_feature(name: str, event: dict[str, Any], history: History) -> Any:
    """Compute a feature f.<name> from history and current event (RL §1.6)."""
    spec = get_feature_spec(name)
    if spec is None:
        return None

    key_path: str = spec["key"]
    key_val = get_dotted_path(event, key_path)
    # RL §1.6 item 3: If current event has no value at the key, the feature is missing.
    if key_val is None:
        return None

    t = parse_dhaka_ts(event.get("ts"))
    if t is None:
        return None

    allowed_types: list[str] = spec["types"]
    window_min: int | None = spec["window_min"]
    filter_pred: tuple[str, str, Any] | None = spec["filter"]

    qualifying: list[tuple[int, dict[str, Any]]] = []
    for entry in history.get_by_key(key_path, key_val):
        ev = entry.event
        if ev.get("type") not in allowed_types:
            continue
        if window_min is not None and not (t - window_min * 60 <= entry.ts_epoch <= t):
            # RL §1.6 item 4: [t - W, t] inclusive on both ends
            continue
        if filter_pred is not None and not _passes_filter(ev, filter_pred):
            continue
        qualifying.append((entry.ts_epoch, ev))

    if (
        spec["include_current"]
        and event.get("type") in allowed_types
        and (filter_pred is None or _passes_filter(event, filter_pred))
    ):
        qualifying.append((t, event))

    agg: str = spec["agg"]
    value_field: str | None = spec["value_field"]

    if agg == "count":
        return len(qualifying)

    if agg == "sum":
        assert value_field is not None
        total = 0
        for _, ev in qualifying:
            val = get_dotted_path(ev, value_field)
            if _is_strict_int(val):
                total += val
        return total

    if agg == "max":
        assert value_field is not None
        best: int | None = None
        for _, ev in qualifying:
            val = get_dotted_path(ev, value_field)
            if _is_strict_int(val) and (best is None or val > best):
                best = val
        return best

    if agg == "distinct":
        assert value_field is not None
        seen: set[tuple[str, Any]] = set()
        for _, ev in qualifying:
            val = get_dotted_path(ev, value_field)
            if val is not None:
                # RL §2: values of different types differ
                seen.add((_json_type(val), val))
        return len(seen)

    if agg == "mins_since":
        if not qualifying:
            return None
        latest_ts = qualifying[-1][0]
        return (t - latest_ts) // 60

    if agg == "latest_field":
        assert value_field is not None
        if not qualifying:
            return None
        # RL §2: If the latest qualifying event lacks the field, result is None (do not look further back).
        latest_ev = qualifying[-1][1]
        return get_dotted_path(latest_ev, value_field)

    return None
