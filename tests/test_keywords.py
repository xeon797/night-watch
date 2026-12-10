"""Tests for nightwatch.rules.keywords."""

from nightwatch.rules.keywords import (
    ALL_EVENT_TYPES,
    BUILTIN_FACTS,
    EVENT_FIELDS,
    FEATURE_NAMES,
    FEATURE_SPECS,
    KEYWORD_SET,
    RULE_EVENT_TYPES,
    get_feature_spec,
    is_feature,
    is_known_keyword,
)


def test_event_types_counts() -> None:
    assert len(RULE_EVENT_TYPES) == 12
    assert len(ALL_EVENT_TYPES) == 15


def test_builtin_facts_and_event_fields() -> None:
    assert len(BUILTIN_FACTS) == 8
    assert len(EVENT_FIELDS) == 36
    assert "event.amount" in KEYWORD_SET
    assert "counterparty.is_new" in KEYWORD_SET


def test_feature_expansions_and_exclusions() -> None:
    assert len(FEATURE_SPECS) == 49
    assert len(FEATURE_NAMES) == 49

    # Templated expansions present
    for n in (20, 30, 45, 60):
        assert is_feature(f"f.failed_logins_{n}m")
    for n in (10, 15, 20, 25, 30):
        assert is_feature(f"f.out_count_{n}m")
    for n in (15, 30, 60, 90):
        assert is_feature(f"f.out_sum_{n}m")

    # Non-existent windows must NOT be present
    assert not is_known_keyword("f.out_count_60m")
    assert is_known_keyword("f.out_cnt_60m")
    assert not is_known_keyword("f.failed_logins_15m")
    assert not is_known_keyword("f.risk_score")
    assert get_feature_spec("f.out_count_60m") is None
    assert get_feature_spec("f.out_cnt_60m") is not None
