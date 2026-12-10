"""Crash-recovery coverage for the JSONL WAL."""

from __future__ import annotations

import asyncio
import copy
import json
from pathlib import Path
from typing import Any

import pytest

from nightwatch import app as app_module
from nightwatch.compiler import get_compiler, set_compiler
from nightwatch.compiler.handwritten import HandwrittenCompiler
from nightwatch.persistence import WalWriter, recover_store
from nightwatch.session import SessionStore
from nightwatch.validation import validate
from tests.night1_support import RULE_TEXTS, TableCompiler

NIGHT0_PATH = Path("tests/data/Night_Watch_Night_0.json")
NIGHT1_PATH = Path("tests/data/Night_Watch_Night_1.json")


class RecoveryCompiler:
    """Use deterministic compilers only during persistence tests."""

    def __init__(self) -> None:
        self.night1 = TableCompiler()
        self.night0 = HandwrittenCompiler()

    async def compile_ruleset(
        self,
        raw: dict[str, Any],
        on_late: Any = None,
        budget_s: float | None = None,
    ):
        if any(rule.get("text") in RULE_TEXTS for rule in raw.get("rules", [])):
            return await self.night1.compile_ruleset(raw, on_late, budget_s)
        return await self.night0.compile_ruleset(raw, on_late, budget_s)

    def prefetch(self, raw: dict[str, Any]) -> None:
        return None


@pytest.fixture
def recovery_compiler():
    original = get_compiler()
    set_compiler(RecoveryCompiler())
    try:
        yield
    finally:
        set_compiler(original)


def _night(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def _with_suffix(delivery: dict[str, Any], suffix: str) -> dict[str, Any]:
    event = copy.deepcopy(delivery["event"])
    event["session_id"] += suffix
    return event


def _assert_golden(body: dict[str, Any], expected: dict[str, Any]) -> None:
    expected_body = {key: value for key, value in expected.items() if key != "explanation"}
    assert {key: value for key, value in body.items() if key != "explanation"} == expected_body


async def _submit_golden(
    store: SessionStore,
    deliveries: list[dict[str, Any]],
    suffix: str,
) -> None:
    for delivery in deliveries:
        event = _with_suffix(delivery, suffix)
        checked = validate(event)
        assert isinstance(checked, dict)
        status, body = await store.submit(checked)
        assert status == delivery["status"]
        _assert_golden(body, delivery["body"])


@pytest.mark.anyio
async def test_partial_night0_and_night1_wal_recovery_and_duplicate_replay(
    tmp_path: Path, recovery_compiler: None
) -> None:
    wal = WalWriter(tmp_path / "nightwatch.jsonl")
    original = SessionStore(wal=wal)
    night0 = _night(NIGHT0_PATH)["deliveries"]
    night1 = _night(NIGHT1_PATH)["deliveries"]

    await _submit_golden(original, night0[:6], "-persist0")
    await _submit_golden(original, night1[:6], "-persist1")

    with wal.path.open("ab") as stream:
        stream.write(b'{"kind":"event","event":')

    recovered = SessionStore(wal=wal)
    await recover_store(recovered, wal.path)

    session0 = recovered.sessions["S-014-persist0"]
    session1 = recovered.sessions["S-P-T1-persist1"]
    assert session0.ledger.available("A-113") == 65000
    assert session0.ledger.has_open_hold(6)
    assert session1.ledger.available("A-1") == 64000
    assert session1.ledger.has_open_hold(5)

    await _submit_golden(recovered, night0[6:], "-persist0")
    await _submit_golden(recovered, night1[6:], "-persist1")

    for deliveries, suffix, session in (
        (night0, "-persist0", session0),
        (night1, "-persist1", session1),
    ):
        for delivery in (deliveries[5], deliveries[-1]):
            event = _with_suffix(delivery, suffix)
            checked = validate(event)
            assert isinstance(checked, dict)
            status, body = await recovered.submit(checked)
            assert status == delivery["status"]
            _assert_golden(body, delivery["body"])
            assert body == session.responses[event["seq"]][2]

    restarted = SessionStore()
    await recover_store(restarted, wal.path)
    for session_id, complete_session in recovered.sessions.items():
        replayed = restarted.sessions[session_id]
        assert replayed.next_seq == complete_session.next_seq
        assert replayed.responses.keys() == complete_session.responses.keys()


@pytest.mark.anyio
async def test_given_up_wal_marker_is_restored(tmp_path: Path, recovery_compiler: None) -> None:
    night1 = _night(NIGHT1_PATH)["deliveries"]
    wal = WalWriter(tmp_path / "given-up.jsonl")
    await wal.append_event(_with_suffix(night1[0], "-given-up"))
    await wal.append_event(_with_suffix(night1[2], "-given-up"))
    await wal.append_given_up("S-P-T1-given-up", 2)

    store = SessionStore(wal=wal)
    await recover_store(store, wal.path)

    session = store.sessions["S-P-T1-given-up"]
    assert 2 in session.given_up
    assert ("given_up", 2) in session.proc_log
    assert session.next_seq == 4
    assert 3 in session.responses


@pytest.mark.anyio
async def test_app_lifespan_recovers_and_cancels_optional_keepalive(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    wal = WalWriter(tmp_path / "startup.jsonl")
    start = _with_suffix(_night(NIGHT1_PATH)["deliveries"][0], "-startup")
    await wal.append_event(start)
    test_store = SessionStore()
    compiler = RecoveryCompiler()
    original_compiler = get_compiler()
    set_compiler(compiler)
    started = asyncio.Event()
    stopped = asyncio.Event()

    async def keepalive(url: str) -> None:
        assert url == "https://example.test/"
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            stopped.set()
            raise

    monkeypatch.setattr(app_module, "store", test_store)
    monkeypatch.setattr(app_module, "_keepalive_loop", keepalive)
    monkeypatch.setenv("WAL_PATH", str(wal.path))
    monkeypatch.setenv("KEEPALIVE_URL", "https://example.test/")
    try:
        async with app_module.lifespan(app_module.app):
            assert (await app_module.health()) == {"status": "ok"}
            await asyncio.wait_for(started.wait(), timeout=1.0)
            assert "S-P-T1-startup" in test_store.sessions
    finally:
        set_compiler(original_compiler)
    assert stopped.is_set()
    assert test_store.wal is None
