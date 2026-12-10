"""Replay the hand-derived Night 1 golden night."""

from __future__ import annotations

import httpx
import pytest

from nightwatch.app import app
from nightwatch.compiler import get_compiler, set_compiler
from tests.night1_support import NIGHT1_PATH, TableCompiler
from tools.replay import replay_night


@pytest.fixture(autouse=True)
def _night1_compiler():
    original = get_compiler()
    set_compiler(TableCompiler())
    try:
        yield
    finally:
        set_compiler(original)


@pytest.mark.anyio
async def test_night1_hand_derived_golden_replay() -> None:
    passed, total, lines = await replay_night(
        NIGHT1_PATH,
        base_url="http://test",
        session_suffix="pytest-night1-main",
        transport=httpx.ASGITransport(app=app),
    )
    assert passed == total, "\n".join(lines)
    assert total > 0
