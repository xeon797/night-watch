"""Deterministic verifiers for compiled rule candidates (D20, D21).

Every function here is pure: it takes a rule text and/or a candidate AST and
returns findings. Nothing here talks to the network or mutates shared state.

The trust ladder (D20): the model's JSON is only a *candidate*. The outcome
fields are decided by regex when the regex parse is unambiguous; the model is
trusted for them only when the regex is ambiguous. Structural problems
(unknown facts, bad types, unmatched numbers/quotes) are errors that trigger a
retry; soft problems are warnings.
"""

from __future__ import annotations

import copy
import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any

from nightwatch.compiler.loader import MAX_NESTING_DEPTH, VALID_OPS
from nightwatch.rules.keywords import (
    DECISION_WORDS,
    FACT_TYPES,
    FEATURE_SPECS,
    KEYWORD_SET,
    REASON_CODES,
)

# ---------------------------------------------------------------------------
# Outcome parsing (RL §1.7)
# ---------------------------------------------------------------------------

#: decision phrase -> decision word
_DECISION_PATTERNS: list[tuple[str, str]] = [
    (r"\bapprove\s+it\b", "APPROVE"),
    (r"\bhold\s+it\b", "HOLD"),
    (r"\bdecline\s+it\b", "DECLINE"),
]

#: reason phrase -> reason code
_REASON_PATTERNS: list[tuple[str, str]] = [
    (r"\b(?:as|for|due to|because of)\s+(?:an?\s+)?account\s+takeover\b", "ACCOUNT_TAKEOVER"),
    (r"\b(?:as|for|due to|because of)\s+mule\s+activity\b", "MULE_ACTIVITY"),
    (
        r"\b(?:as|for|due to|because of)\s+a\s+social\s+engineering\s+scam\b",
        "SOCIAL_ENGINEERING_SCAM",
    ),
    (r"\b(?:as|for|due to|because of)\s+card\s+testing\b", "CARD_TESTING"),
    (
        r"\b(?:as|for|due to|because of)\s+a?\s*dormant\s+reactivation\b",
        "DORMANT_REACTIVATION",
    ),
    (r"\b(?:with\s+)?no\s+fraud\s+reason\b", "NONE"),
]

#: The desk may start a sentence with the decision word ("Decline it as ...").
#: Match case-insensitively, but capture the original casing for the value.
_OUTCOME_PATTERNS_CI: list[tuple[str, str]] = [
    (r"\bapprove\s+it\b", "APPROVE"),
    (r"\bhold\s+it\b", "HOLD"),
    (r"\bdecline\s+it\b", "DECLINE"),
]

_FREEZE_PATTERN = r"\bfreeze\s+the\s+account\b"
_FREEZE_FALSE_PATTERN = r"\b(?:do\s+not|don'?t|never)\s+freeze\s+the\s+account\b"
_STOP_TRUE_PATTERN = (
    r"\b(?:do\s*n[’']?t|do\s+not)\s+check\s+any\s+further\s+rules\b"
    r"|\bstop\s+checking\s+(?:any\s+)?further\s+rules\b"
)
_STOP_FALSE_PATTERN = r"\bkeep\s+checking\s+the\s+rest\b"

#: Typographic apostrophes normalised away before matching.
_APOSTROPHES = "’ʼ`´"


def _normalize_apostrophes(text: str) -> str:
    """Replace typographic apostrophes with the ASCII one (RL §1.7 uses ’)."""
    return "".join("'" if ch in _APOSTROPHES else ch for ch in text)


@dataclass(frozen=True, slots=True)
class OutcomeParse:
    """Outcome fields parsed out of a rule text by regex (D20)."""

    decision: str | None = None
    reason: str | None = None
    freeze: bool = False
    stop: bool | None = None
    ambiguous: bool = False
    #: Which fields were ambiguous (so the caller can trust the model there).
    ambiguous_fields: frozenset[str] = frozenset()

    @property
    def complete(self) -> bool:
        """True when every outcome field was found and none was ambiguous."""
        return (
            self.decision is not None
            and self.reason is not None
            and self.stop is not None
            and not self.ambiguous
        )


def _unique_matches(text: str, patterns: list[tuple[str, str]]) -> tuple[str | None, bool]:
    """Return (value, ambiguous) for a pattern family.

    Matching is case-insensitive: the desk may begin a sentence with the
    decision word ("Decline it as an account takeover"). A family is ambiguous
    when two different values of that family appear in the text (e.g. both
    "approve it" and "decline it").
    """
    found: list[str] = []
    for pattern, value in patterns:
        if re.search(pattern, text, re.IGNORECASE):
            found.append(value)
    if not found:
        return None, False
    unique = list(dict.fromkeys(found))
    if len(unique) > 1:
        return None, True
    return unique[0], False


def parse_outcome(text: str) -> OutcomeParse:
    """Parse the outcome (decision, reason, freeze, stop) out of a rule text.

    Handles typographic apostrophes, varied order, and the "hold it for the
    analysts" variant. If the same field matches two different values, the
    field is reported as ambiguous and is *not* used to override the model.
    """
    norm = _normalize_apostrophes(text)

    decision, dec_amb = _unique_matches(norm, _DECISION_PATTERNS)
    reason, reason_amb = _unique_matches(norm, _REASON_PATTERNS)

    # RL §1.7: an explicit freeze clause is true; explicit negation is false.
    # Remove negated phrases before checking the positive phrase so "do not
    # freeze the account" cannot be mistaken for a freeze instruction.
    freeze_false = bool(re.search(_FREEZE_FALSE_PATTERN, norm, re.IGNORECASE))
    positive_text = re.sub(_FREEZE_FALSE_PATTERN, "", norm, flags=re.IGNORECASE)
    freeze_true = bool(re.search(_FREEZE_PATTERN, positive_text, re.IGNORECASE))
    freeze_amb = freeze_true and freeze_false
    freeze = freeze_true and not freeze_false

    stop_true = bool(re.search(_STOP_TRUE_PATTERN, norm, re.IGNORECASE))
    stop_false = bool(re.search(_STOP_FALSE_PATTERN, norm, re.IGNORECASE))
    stop: bool | None = None
    stop_amb = False
    if stop_true and stop_false:
        stop_amb = True
    elif stop_true:
        stop = True
    elif stop_false:
        stop = False

    ambiguous_fields: set[str] = set()
    if dec_amb:
        ambiguous_fields.add("decision")
    if reason_amb:
        ambiguous_fields.add("reason")
    if stop_amb:
        ambiguous_fields.add("stop")
    if freeze_amb:
        ambiguous_fields.add("freeze")

    return OutcomeParse(
        decision=decision,
        reason=reason,
        freeze=freeze,
        stop=stop,
        ambiguous=bool(ambiguous_fields),
        ambiguous_fields=frozenset(ambiguous_fields),
    )


# ---------------------------------------------------------------------------
# Number checking
# ---------------------------------------------------------------------------

#: Standalone integers in prose, with an optional leading minus. A number that
#: is part of a word (e.g. "f.out_count_10m", "18-25") is not a prose number.
_NUMBER_RE = re.compile(r"(?<![\w.])(?<!\d-)-?\d+(?!\w|\.\d|-\d)")

#: Any integer run inside an identifier (used for feature names).
_EMBEDDED_NUMBER_RE = re.compile(r"-?\d+")


def extract_numbers(text: str) -> list[int]:
    """Return every standalone integer literal in the text, in order."""
    out: list[int] = []
    # RL §1.7: digits inside quoted open text are string data, not thresholds.
    unquoted = _QUOTED_RE.sub("", _normalize_apostrophes(text))
    for m in _NUMBER_RE.finditer(unquoted):
        try:
            out.append(int(m.group(0)))
        except ValueError:  # pragma: no cover - regex guarantees digits
            continue
    return out


def _embedded_numbers(identifier: str) -> set[int]:
    """Return every integer embedded in an identifier (e.g. f.out_count_10m)."""
    out: set[int] = set()
    for m in _EMBEDDED_NUMBER_RE.finditer(identifier):
        try:
            out.add(int(m.group(0)))
        except ValueError:  # pragma: no cover - regex guarantees digits
            continue
    return out


def _ast_values(ast: Any) -> list[Any]:
    """Collect every scalar value used in an AST (leaf values and list items)."""
    values: list[Any] = []

    def walk(node: Any) -> None:
        if not isinstance(node, dict):
            return
        if "fact" in node and "op" in node:
            if "value" in node:
                val = node["value"]
                if isinstance(val, list):
                    values.extend(val)
                else:
                    values.append(val)
            return
        if "when" in node:
            walk(node["when"])
        for key in ("all", "any"):
            if key in node and isinstance(node[key], list):
                for child in node[key]:
                    walk(child)
        if "not" in node:
            walk(node["not"])

    walk(ast)
    return values


def check_numbers(text: str, ast: Any) -> list[str]:
    """Report integer literals in the text that are absent from the AST.

    A number may legitimately live inside a chosen feature's name (e.g.
    "10 minutes" -> f.out_count_10m), so feature names in the AST count as
    uses of every number they embed.
    """
    unquoted = _QUOTED_RE.sub("", _normalize_apostrophes(text))
    # RL §1.7: numeric enum labels and fixed feature thresholds describe facts,
    # rather than independent numeric conditions.
    unquoted = re.sub(r"\baged\s+\d+\s+(?:to\s+\d+|or\s+more)\b", "", unquoted, flags=re.IGNORECASE)
    numbers: list[int] = []
    for match in _NUMBER_RE.finditer(unquoted):
        try:
            numbers.append(int(match.group(0)))
        except ValueError:  # pragma: no cover - regex guarantees digits
            continue
    if not numbers:
        return []

    used: set[int] = set()
    for val in _ast_values(ast):
        if isinstance(val, int) and not isinstance(val, bool):
            used.add(val)
    # Numbers embedded in chosen feature names (f.out_count_10m -> 10).
    for fact in _ast_facts(ast):
        used |= _embedded_numbers(fact)
        feature = FEATURE_SPECS.get(fact)
        predicate = feature.get("filter") if feature else None
        if (
            isinstance(predicate, tuple)
            and len(predicate) == 3
            and isinstance(predicate[2], int)
            and not isinstance(predicate[2], bool)
        ):
            used.add(predicate[2])

    errors: list[str] = []
    for n in dict.fromkeys(numbers):
        if n not in used:
            errors.append(
                f"the number {n} appears in the text but no leaf value or feature name uses it"
            )
    return errors


def check_condition_language(text: str, ast: Any) -> list[str]:
    """Check that spoken operator and group markers agree with the AST (RL §1.3, §1.7)."""
    counts: dict[str, int] = {}
    groups = {"all2": 0, "any2": 0, "any3": 0, "not": 0, "empty_all": 0, "empty_any": 0}

    def walk(node: Any) -> None:
        if not isinstance(node, dict):
            return
        if "fact" in node and "op" in node:
            op = node.get("op")
            if isinstance(op, str):
                counts[op] = counts.get(op, 0) + 1
            return
        if "not" in node:
            groups["not"] += 1
            walk(node["not"])
            return
        for key in ("all", "any"):
            children = node.get(key)
            if not isinstance(children, list):
                continue
            if not children:
                groups["empty_all" if key == "all" else "empty_any"] += 1
            elif len(children) >= 2:
                if key == "all":
                    groups["all2"] += 1
                elif len(children) == 2:
                    groups["any2"] += 1
                else:
                    groups["any3"] += 1
            for child in children:
                walk(child)
            return

    walk(ast.get("when") if isinstance(ast, dict) else ast)
    spoken = _QUOTED_RE.sub("", _normalize_apostrophes(text)).casefold()
    spoken = re.sub(r"\baged\s+\d+\s+(?:to\s+\d+|or\s+more)\b", "", spoken)
    facts = set(_ast_facts(ast))
    if "f.dev_big_60m" in facts:
        spoken = re.sub(r"\bat least 10000 taka\b", "", spoken)
    if "f.small_card_10m" in facts:
        spoken = re.sub(r"\bat most 100 taka\b", "", spoken)
    markers = {
        "neq": r"\bis not equal to\b",
        "gt": r"(?<!no )\bmore than\s+-?\d+\b",
        "gte": (
            r"(?:\b-?\d+(?:\s+taka)?\s+or more\b|\bat least\s+-?\d+(?:\s+taka)?\b"
            r"|\bno less than\s+-?\d+\b)"
        ),
        "lt": r"(?<!no )\bless than\s+-?\d+\b",
        "lte": (
            r"(?:\b-?\d+(?:\s+taka|\s+minutes?\s+ago)?\s+or less\b"
            r"|\bat most\s+-?\d+(?:\s+taka)?\b|\bno more than\s+-?\d+\b)"
        ),
        "in": r"\bis one of (?:these|an empty list of values)\b",
        "not_in": r"\bis none of (?:these|an empty list of values)\b",
        "contains_any": r"\bcontains any of these\b",
        "is_missing": r"\bis missing or null\b",
    }
    errors: list[str] = []
    for op, pattern in markers.items():
        spoken_count = len(re.findall(pattern, spoken, re.IGNORECASE))
        if counts.get(op, 0) != spoken_count:
            errors.append(
                f"operator {op!r}: AST has {counts.get(op, 0)}, text has {spoken_count}"
            )
    group_markers = {
        "all2": (r"\bboth\b", "all-group"),
        "any2": (r"\beither\b", "two-way any-group"),
        "any3": (r"\bany one of these\s*:", "multi-way any-group"),
        "not": (r"\bit is not the case that\b", "not-group"),
        "empty_all": (r"\ball of an empty list of conditions\b", "empty all-group"),
        "empty_any": (r"\bany one of an empty list of conditions\b", "empty any-group"),
    }
    for key, (pattern, label) in group_markers.items():
        spoken_count = len(re.findall(pattern, spoken, re.IGNORECASE))
        if spoken_count and groups[key] != spoken_count:
            errors.append(
                f"{label}: AST has {groups[key]}, text has {spoken_count}"
            )
    return errors


# ---------------------------------------------------------------------------
# Quoted-string checking
# ---------------------------------------------------------------------------

#: Double-quoted strings in the text. Bangla and inner quotes are preserved.
_QUOTED_RE = re.compile(r'"([^"]*)"')


def extract_quoted(text: str) -> list[str]:
    """Return every double-quoted string in the text, in order."""
    return [m.group(1) for m in _QUOTED_RE.finditer(text)]


#: Enum values that may appear as bare strings without quotes.
_ENUM_STRING_VALUES: frozenset[str] = frozenset({
    "STUDENT",
    "SALARIED",
    "BUSINESS",
    "ELDERLY",
    "EXPAT_FAMILY",
    "GENERAL",
    "18-25",
    "26-35",
    "36-45",
    "46-59",
    "60+",
    "NPSB",
    "BEFTN",
    "RTGS",
    "INTERNAL",
    "ONLINE",
    "POS",
    "FRAUD",
    "LEGIT",
    "SMS_OTP",
    "CALL_CENTER",
})


def check_quoted(text: str, ast: Any) -> list[str]:
    """Report quoted strings that are missing from the AST, and AST strings
    that did not come from a quote and are not enum values."""
    quoted = extract_quoted(text)
    ast_values = _ast_values(ast)
    ast_strings = [v for v in ast_values if isinstance(v, str)]
    quoted_normalized = {unicodedata.normalize("NFC", q).casefold() for q in quoted}
    contains_any_values = _contains_any_values(ast)

    errors: list[str] = []
    for q in dict.fromkeys(quoted):
        normalized = unicodedata.normalize("NFC", q).casefold()
        if q not in ast_strings and normalized not in contains_any_values:
            errors.append(f'the quoted text "{q}" does not appear as a value in the compiled rule')

    for s in ast_strings:
        if s in quoted:
            continue
        if (
            unicodedata.normalize("NFC", s).casefold() in quoted_normalized
            and unicodedata.normalize("NFC", s).casefold() in contains_any_values
        ):
            continue
        if s in _ENUM_STRING_VALUES:
            continue
        errors.append(
            f'the value "{s}" is in the compiled rule but is neither quoted in the text '
            "nor a published enum value"
        )
    return errors


def _contains_any_values(ast: Any) -> set[str]:
    """Collect normalized values from `contains_any` leaves (RL §1.7)."""
    out: set[str] = set()

    def walk(node: Any) -> None:
        if not isinstance(node, dict):
            return
        if node.get("op") == "contains_any" and isinstance(node.get("value"), list):
            out.update(
                unicodedata.normalize("NFC", value).casefold()
                for value in node["value"]
                if isinstance(value, str)
            )
            return
        if "when" in node:
            walk(node["when"])
        for key in ("all", "any"):
            if isinstance(node.get(key), list):
                for child in node[key]:
                    walk(child)
        if "not" in node:
            walk(node["not"])

    walk(ast)
    return out


# ---------------------------------------------------------------------------
# Fact-name checking (D21)
# ---------------------------------------------------------------------------

_FACT_RE = re.compile(r"\"fact\"\s*:\s*\"([^\"]+)\"")


def _ast_facts(ast: Any) -> list[str]:
    """Collect every fact name referenced in an AST, in order."""
    facts: list[str] = []

    def walk(node: Any) -> None:
        if not isinstance(node, dict):
            return
        if "fact" in node and "op" in node:
            name = node["fact"]
            if isinstance(name, str):
                facts.append(name)
            return
        if "when" in node:
            walk(node["when"])
        for key in ("all", "any"):
            if key in node and isinstance(node[key], list):
                for child in node[key]:
                    walk(child)
        if "not" in node:
            walk(node["not"])

    walk(ast)
    return facts


def _levenshtein(a: str, b: str) -> int:
    """Plain Levenshtein distance (small strings, so the O(n*m) table is fine)."""
    if a == b:
        return 0
    if not a:
        return len(b)
    if not b:
        return len(a)
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, start=1):
        cur = [i]
        for j, cb in enumerate(b, start=1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def _suggestions(name: str) -> list[str]:
    """Suggest close keyword names for an unknown fact (edit distance <= 2)."""
    out: list[str] = []
    for known in KEYWORD_SET:
        if _levenshtein(name, known) <= 2:
            out.append(known)
    return sorted(out)[:3]


def slugify_concept(name: str) -> str:
    """Turn a free-text concept into a snake_case slug for `unknown.<slug>`.

    A dotted path keeps only its last segment, so a made-up event field such as
    "event.customer.risk_score" becomes "unknown.risk_score" rather than
    "unknown.event_customer_risk_score".
    """
    raw = name.strip()
    if "." in raw:
        raw = raw.rsplit(".", 1)[1]
    norm = unicodedata.normalize("NFKD", raw).strip().lower()
    norm = "".join(ch if ch.isalnum() else " " for ch in norm)
    parts = [p for p in norm.split() if p]
    if not parts:
        return "concept"
    return "_".join(parts)


def check_facts(ast: Any) -> tuple[list[str], list[str]]:
    """Check every fact name in the AST.

    Returns `(errors, warnings)` and rewrites unknown fact names in place to
    `unknown.<slug>` (D21). A rewritten fact is a *warning*, not an error: the
    rule still compiles, it just never matches.
    """
    errors: list[str] = []
    warnings: list[str] = []

    def walk(node: Any) -> None:
        if not isinstance(node, dict):
            return
        if "fact" in node and "op" in node:
            name = node.get("fact")
            if not isinstance(name, str) or not name:
                errors.append("a leaf has a missing or non-string fact")
                return
            if name in KEYWORD_SET or name.startswith("unknown."):
                return
            # Unknown keyword: rewrite to unknown.<slug> (D21).
            slug = slugify_concept(name)
            node["fact"] = f"unknown.{slug}"
            hint = _suggestions(name)
            msg = f'"{name}" is not in the keyword table; rewritten to "unknown.{slug}"'
            if hint:
                msg += " (did you mean " + " or ".join(f'"{h}"' for h in hint) + "?)"
            warnings.append(msg)
            return
        if "when" in node:
            walk(node["when"])
        for key in ("all", "any"):
            if key in node and isinstance(node[key], list):
                for child in node[key]:
                    walk(child)
        if "not" in node:
            walk(node["not"])

    walk(ast)
    return errors, warnings


# ---------------------------------------------------------------------------
# Type checking
# ---------------------------------------------------------------------------

def _value_type_name(value: Any) -> str:
    if isinstance(value, bool):
        return "bool"
    if isinstance(value, int):
        return "int"
    if isinstance(value, str):
        return "str"
    if isinstance(value, list):
        return "list"
    if value is None:
        return "null"
    return "any"


def _text_explicitly_names_type(text: str, value: Any) -> bool:
    """Match an explicitly spoken value type to this exact value (RL §1.7)."""
    if isinstance(value, bool):
        phrase = "true" if value else "false"
        return bool(
            re.search(rf"\bthe\s+boolean\s+{phrase}\b", text, re.IGNORECASE)
        )
    if isinstance(value, int):
        return bool(
            re.search(
                rf"\bthe\s+number\s+{re.escape(str(value))}\b",
                text,
                re.IGNORECASE,
            )
        )
    if isinstance(value, str):
        return value in extract_quoted(text)
    return False


def _type_mismatch_error(fact: str, declared: str, value: Any, text: str) -> str | None:
    if _text_explicitly_names_type(text, value):
        return None
    actual = _value_type_name(value)
    if declared == "int" and actual == "str":
        return (
            f"fact {fact!r} holds a number but the value is a string; "
            'say \'the string "7000"\' in the text if that is intended'
        )
    if declared == "str" and actual == "int":
        return (
            f"fact {fact!r} holds text but the value is a number; "
            "say 'the number 1' in the text if that is intended"
        )
    if declared == "bool" and actual in ("int", "str"):
        return (
            f"fact {fact!r} holds true/false but the value is {actual}; "
            "a boolean is never a number"
        )
    if declared == "int" and actual == "bool":
        return (
            f"fact {fact!r} holds a number but the value is a boolean; "
            "a boolean is never a number"
        )
    return None


def check_types(ast: Any, text: str) -> list[str]:
    """Report leaves whose value type does not match the fact's declared type.

    A type mismatch is excused when the text explicitly names the mismatching
    type ("the number 1", 'the string "7000"', "true", "false", "null").
    """
    errors: list[str] = []
    def walk(node: Any) -> None:
        if not isinstance(node, dict):
            return
        if "fact" in node and "op" in node:
            fact = node.get("fact")
            op = node.get("op")
            value = node.get("value")
            declared = FACT_TYPES.get(fact) if isinstance(fact, str) else None
            if declared is None:
                # unknown.* facts are always missing; any type is harmless.
                return

            if op in ("gt", "gte", "lt", "lte"):
                if declared != "int":
                    errors.append(
                        f"operator {op!r} needs a numeric fact, but {fact!r} is {declared}"
                    )
                if not (isinstance(value, int) and not isinstance(value, bool)):
                    errors.append(
                        f"operator {op!r} needs an integer value, got "
                        f"{_value_type_name(value)} for fact {fact!r}"
                    )
            elif op in ("in", "not_in"):
                if not isinstance(value, list):
                    errors.append(
                        f"operator {op!r} needs a list value, got {_value_type_name(value)}"
                    )
                else:
                    for item in value:
                        mismatch = _type_mismatch_error(fact, declared, item, text)
                        if mismatch:
                            errors.append(mismatch)
            elif op == "contains_any":
                if not isinstance(value, list):
                    errors.append(
                        f"operator 'contains_any' needs a list value, got "
                        f"{_value_type_name(value)}"
                    )
                elif not all(isinstance(v, str) for v in value):
                    errors.append("operator 'contains_any' needs a list of strings")
                if declared != "str":
                    errors.append("operator 'contains_any' needs a string fact")
            elif op == "is_missing":
                if value is not None:
                    errors.append("operator 'is_missing' must have a null value")
            elif op in ("eq", "neq"):
                mismatch = _type_mismatch_error(fact, declared, value, text)
                if mismatch:
                    errors.append(mismatch)
            return
        if "when" in node:
            walk(node["when"])
        for key in ("all", "any"):
            if key in node and isinstance(node[key], list):
                for child in node[key]:
                    walk(child)
        if "not" in node:
            walk(node["not"])

    walk(ast)
    return errors


# ---------------------------------------------------------------------------
# Structure checking
# ---------------------------------------------------------------------------


def check_structure(ast: Any, expected_id: str | None = None) -> list[str]:
    """Check the shape of a compiled rule: nesting depth, `not` arity, ops."""
    errors: list[str] = []

    def walk(node: Any, depth: int, path: str) -> None:
        if depth > MAX_NESTING_DEPTH:
            errors.append(f"{path}: nesting deeper than {MAX_NESTING_DEPTH}")
            return
        if not isinstance(node, dict):
            errors.append(f"{path}: condition is not an object")
            return
        keys = set(node.keys())
        if keys == {"all"} or keys == {"any"}:
            key = "all" if "all" in keys else "any"
            children = node[key]
            if not isinstance(children, list):
                errors.append(f"{path}.{key}: is not a list")
                return
            for i, child in enumerate(children):
                walk(child, depth + 1, f"{path}.{key}[{i}]")
            return
        if keys == {"not"}:
            walk(node["not"], depth + 1, f"{path}.not")
            return
        if "fact" in keys and "op" in keys:
            op = node.get("op")
            if op not in VALID_OPS:
                errors.append(f"{path}.op: unknown operator {op!r}")
            if expected_id is not None:
                pass
            return
        errors.append(f"{path}: invalid condition shape with keys {sorted(keys)}")

    if not isinstance(ast, dict):
        return ["compiled rule is not an object"]

    when = ast.get("when")
    if when is None:
        errors.append("compiled rule has no 'when'")
    else:
        walk(when, 1, "when")

    then = ast.get("then")
    if not isinstance(then, dict):
        errors.append("compiled rule has no 'then' object")
    else:
        decision = then.get("decision")
        reason = then.get("reason")
        freeze = then.get("freeze", False)
        if decision not in DECISION_WORDS:
            errors.append(f"then.decision: invalid decision {decision!r}")
        if reason not in REASON_CODES:
            errors.append(f"then.reason: invalid reason {reason!r}")
        if not isinstance(freeze, bool):
            errors.append("then.freeze: must be a boolean")
        elif freeze and decision != "DECLINE":
            errors.append("then.freeze: freeze is only allowed on a DECLINE rule")

    if not isinstance(ast.get("stop"), bool):
        errors.append("stop: must be a boolean")

    if expected_id is not None and ast.get("id") != expected_id:
        errors.append(f"id: expected {expected_id!r}, got {ast.get('id')!r}")

    return errors


# ---------------------------------------------------------------------------
# Outcome override
# ---------------------------------------------------------------------------


def apply_outcome_override(
    candidate: dict[str, Any], outcome: OutcomeParse
) -> tuple[dict[str, Any], list[str]]:
    """Replace the candidate's outcome fields with the regex parse when the
    regex is unambiguous (D20). Returns (new_candidate, notes)."""
    out = copy.deepcopy(candidate)
    notes: list[str] = []

    then = out.get("then")
    if not isinstance(then, dict):
        then = {}
        out["then"] = then

    if outcome.decision is not None and "decision" not in outcome.ambiguous_fields:
        if then.get("decision") != outcome.decision:
            notes.append(
                f"outcome decision overridden: model said {then.get('decision')!r}, "
                f"text says {outcome.decision!r}"
            )
        then["decision"] = outcome.decision

    if outcome.reason is not None and "reason" not in outcome.ambiguous_fields:
        if then.get("reason") != outcome.reason:
            notes.append(
                f"outcome reason overridden: model said {then.get('reason')!r}, "
                f"text says {outcome.reason!r}"
            )
        then["reason"] = outcome.reason

    if "freeze" not in outcome.ambiguous_fields:
        if then.get("freeze") != outcome.freeze:
            notes.append(
                f"outcome freeze overridden: model said {then.get('freeze')!r}, "
                f"text says {outcome.freeze!r}"
            )
        then["freeze"] = outcome.freeze

    if outcome.stop is not None and "stop" not in outcome.ambiguous_fields:
        if out.get("stop") != outcome.stop:
            notes.append(
                f"outcome stop overridden: model said {out.get('stop')!r}, "
                f"text says {outcome.stop!r}"
            )
        out["stop"] = outcome.stop

    return out, notes


# ---------------------------------------------------------------------------
# Top-level verification
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class VerifyReport:
    """Result of verifying one candidate compiled rule."""

    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    fixed: dict[str, Any] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        """True when the candidate has no errors *and* no warnings.

        Only a fully clean result is cached (D20).
        """
        return not self.errors and not self.warnings


def verify(text: str, candidate: Any) -> VerifyReport:
    """Verify a candidate compiled rule against its source text.

    Applies, in order: outcome override, fact rewriting, then the structural,
    number, quoted-string and type checks.
    """
    report = VerifyReport()

    if not isinstance(candidate, dict):
        report.errors.append("candidate is not a JSON object")
        report.fixed = {}
        return report

    fixed = copy.deepcopy(candidate)
    report.fixed = fixed

    outcome = parse_outcome(text)
    if outcome.ambiguous:
        report.warnings.append(
            "the outcome wording in the text is ambiguous ("
            + ", ".join(sorted(outcome.ambiguous_fields))
            + "); the model's answer was kept"
        )
    fixed, notes = apply_outcome_override(fixed, outcome)
    report.fixed = fixed
    report.notes.extend(notes)

    # Missing outcome fields are errors: the desk always states the outcome.
    if outcome.decision is None and "decision" not in outcome.ambiguous_fields:
        report.errors.append("the text does not state an outcome decision")
    if outcome.reason is None and "reason" not in outcome.ambiguous_fields:
        report.errors.append("the text does not state an outcome reason")
    if outcome.stop is None and "stop" not in outcome.ambiguous_fields:
        report.errors.append("the text does not say whether to stop checking rules")

    expected_id = candidate.get("id")
    report.errors.extend(check_structure(fixed, expected_id if isinstance(expected_id, str) else None))

    fact_errors, fact_warnings = check_facts(fixed)
    report.errors.extend(fact_errors)
    report.warnings.extend(fact_warnings)

    report.errors.extend(check_numbers(text, fixed))
    report.errors.extend(check_quoted(text, fixed))
    report.errors.extend(check_types(fixed, text))
    report.errors.extend(check_condition_language(text, fixed))

    return report


__all__ = [
    "OutcomeParse",
    "VerifyReport",
    "apply_outcome_override",
    "check_facts",
    "check_numbers",
    "check_quoted",
    "check_structure",
    "check_types",
    "extract_numbers",
    "extract_quoted",
    "parse_outcome",
    "slugify_concept",
    "verify",
]
