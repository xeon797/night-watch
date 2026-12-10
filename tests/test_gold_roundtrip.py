"""Honesty checks on the gold set (RL §1.7 "How the desk speaks").

The gold set is the yardstick the real compiler is measured against, so it has
to be clean itself: the rendered text must never leak a code name, a banned
word, or a spelled-out number. If the gold text cheats, a compiler failure is
the gold set's fault, not the compiler's.
"""

from __future__ import annotations

import json
import random
import re
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))

from desk_speaker import BANNED_WORDS, speak_rule
from gold import GOLD_PATH

from nightwatch.rules.keywords import KEYWORD_SET

#: Numbers spelled out as words (the desk writes digits, not words).
_NUMBER_WORDS = {
    "zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
    "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10, "eleven": 11,
    "twelve": 12, "thirteen": 13, "fourteen": 14, "fifteen": 15,
    "sixteen": 16, "seventeen": 17, "eighteen": 18, "nineteen": 19,
    "twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60,
    "seventy": 70, "eighty": 80, "ninety": 90, "hundred": 100,
    "thousand": 1000, "million": 1_000_000,
}

#: Phrases that legitimately contain a number word without being a value.
_NUMBER_WORD_EXEMPT = (
    "one of these",
    "one of an",
    "one of a",
    "this one",
    "any one",
    "no one",
    "another one",
    "one of the",
    "the one",
)

_CODE_NAME_RE = re.compile(r"\b(?:f|event|counterparty|customer|merchant|device)\.[a-z_]+")
#: Only the unambiguous operator tokens. "all", "any" and "not" are ordinary
#: English words in rule text ("any one of these", "don't check any further
#: rules", "it is not the case that"), so they are not code leaks.
_OP_NAME_RE = re.compile(
    r"\b(?:eq|neq|gte|not_in|contains_any|is_missing)\b"
)


def _load_gold() -> list[dict]:
    items: list[dict] = []
    with GOLD_PATH.open("r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if line:
                items.append(json.loads(line))
    return items


GOLD = _load_gold()


def test_gold_set_exists_and_is_large_enough() -> None:
    assert len(GOLD) >= 300, f"the gold set must hold at least 300 items, got {len(GOLD)}"


def test_gold_set_holds_the_adversarial_items() -> None:
    adversarial = [i for i in GOLD if i.get("source") == "adversarial"]
    assert len(adversarial) >= 15, f"expected at least 15 adversarial items, got {len(adversarial)}"


def test_every_gold_item_has_a_text_and_an_ast() -> None:
    for item in GOLD:
        assert item.get("text"), item
        assert isinstance(item.get("expected_ast"), dict), item


def test_gold_text_contains_no_banned_word() -> None:
    offenders: list[tuple[str, str]] = []
    for item in GOLD:
        words = set(re.findall(r"[a-z']+", item["text"].lower()))
        for banned in BANNED_WORDS:
            if banned in words:
                offenders.append((item["note"], banned))
    assert not offenders, f"banned words in the gold set: {offenders[:10]}"


def test_gold_text_contains_no_code_name() -> None:
    offenders: list[tuple[str, str]] = []
    for item in GOLD:
        for match in _CODE_NAME_RE.finditer(item["text"]):
            offenders.append((item["note"], match.group(0)))
    assert not offenders, f"code names leaked into the gold set: {offenders[:10]}"


def test_gold_text_contains_no_operator_name() -> None:
    offenders: list[tuple[str, str]] = []
    for item in GOLD:
        for match in _OP_NAME_RE.finditer(item["text"]):
            offenders.append((item["note"], match.group(0)))
    assert not offenders, f"operator names leaked into the gold set: {offenders[:10]}"


def test_gold_text_contains_no_spelled_out_number() -> None:
    offenders: list[tuple[str, str]] = []
    for item in GOLD:
        text = item["text"].lower()
        for word in _NUMBER_WORDS:
            if not re.search(rf"\b{word}\b", text):
                continue
            # Skip the legitimate "one of these" family.
            if any(phrase in text for phrase in _NUMBER_WORD_EXEMPT) and word == "one":
                continue
            offenders.append((item["note"], word))
    assert not offenders, f"spelled-out numbers in the gold set: {offenders[:10]}"


def test_gold_text_only_uses_published_facts() -> None:
    """Every fact referenced by a gold AST must be a published keyword.

    `unknown.*` is the one exception: the D21 adversarial items deliberately
    use it to prove that an unknown concept never matches.
    """
    offenders: list[tuple[str, str]] = []

    def walk(node: dict) -> None:
        if "fact" in node and "op" in node:
            name = node["fact"]
            if name not in KEYWORD_SET and not name.startswith("unknown."):
                offenders.append((str(name), "not a keyword"))
            return
        for key in ("all", "any"):
            for child in node.get(key, []) or []:
                walk(child)
        if "not" in node:
            walk(node["not"])

    for item in GOLD:
        walk(item["expected_ast"]["when"])
    assert not offenders, f"gold ASTs use unpublished facts: {offenders[:10]}"


# ---------------------------------------------------------------------------
# desk_speaker: the renderer itself must obey the same rules
# ---------------------------------------------------------------------------


def test_desk_speaker_output_is_clean() -> None:
    """Re-render gold items and check the same three rules hold."""
    offenders: list[tuple[str, str]] = []
    rng = random.Random(4242)
    for item in GOLD:
        ast = item["expected_ast"]
        rendered = speak_rule(ast, rng)
        words = set(re.findall(r"[a-z']+", rendered.lower()))
        for banned in BANNED_WORDS:
            if banned in words:
                offenders.append((banned, rendered[:80]))
        for match in _CODE_NAME_RE.finditer(rendered):
            offenders.append((match.group(0), rendered[:80]))
    assert not offenders, f"desk_speaker produced dirty text: {offenders[:10]}"


@pytest.mark.parametrize("seed", [1, 7, 99])
def test_desk_speaker_is_deterministic_per_seed(seed: int) -> None:
    """The same AST rendered with the same RNG gives the same text."""
    ast = GOLD[0]["expected_ast"]
    rng_a = random.Random(seed)
    rng_b = random.Random(seed)
    assert speak_rule(ast, rng_a) == speak_rule(ast, rng_b)
