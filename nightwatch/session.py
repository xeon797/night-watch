"""Session state, out-of-order buffering, timers, and idempotency (PS §6, §8.4, D6-D10)."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from dataclasses import dataclass, field
from typing import Any

from nightwatch.compiler import get_compiler
from nightwatch.history import History
from nightwatch.ledger import Ledger
from nightwatch.persistence import WalWriter
from nightwatch.pipeline import Record, process
from nightwatch.rules.ast import RulesetAST
from nightwatch.rules.keywords import MONEY_TYPES

MAX_WAIT_S = 5.5  # D7: hard wait cap well below 8 s HTTP timeout

logger = logging.getLogger(__name__)


def payload_hash(event: dict[str, Any]) -> str:
    """SHA-256 of canonical JSON of event excluding received_at (D3, D9)."""
    filtered = {k: v for k, v in event.items() if k != "received_at"}
    canonical = json.dumps(filtered, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _clamp_gap_timeout_s(gap_timeout_ms: int) -> float:
    """Clamp gap_timeout_ms to [10, 3000] ms and return seconds (D6)."""
    clamped = max(10, min(3000, gap_timeout_ms))
    return clamped / 1000.0


@dataclass(slots=True)
class Pending:
    """A buffered event waiting for its turn in seq order."""

    event: dict[str, Any]
    payload_hash: str
    future: asyncio.Future[tuple[int, dict[str, Any]]]
    cap_timer: asyncio.TimerHandle | None = None
    persist_task: asyncio.Task[None] | None = None


@dataclass(slots=True)
class Session:
    """Isolated in-memory state for a single night (session_id)."""

    id: str
    config: dict[str, Any]
    accounts: dict[str, str] = field(default_factory=dict)
    next_seq: int = 1
    buffer: dict[int, Pending] = field(default_factory=dict)
    responses: dict[int, tuple[str, int, dict[str, Any]]] = field(default_factory=dict)
    given_up: set[int] = field(default_factory=set)
    draining: bool = False
    gap_timer: asyncio.TimerHandle | None = None
    history: History = field(default_factory=History)
    ledger: Ledger | None = None
    ruleset: RulesetAST | None = None
    records: dict[int, Record] = field(default_factory=dict)
    proc_log: list[tuple[str, int]] = field(default_factory=list)
    ended: bool = False


class SessionStore:
    """In-memory store of active and completed sessions (single-worker event loop)."""

    def __init__(self, wal: WalWriter | None = None) -> None:
        self.sessions: dict[str, Session] = {}
        self.wal = wal

    def _record_given_up(self, sess: Session, seq: int) -> None:
        if seq in sess.given_up:
            return
        sess.given_up.add(seq)
        sess.proc_log.append(("given_up", seq))
        if self.wal is not None:
            asyncio.create_task(self.wal.append_given_up(sess.id, seq))

    def _arm_gap_timer(self, sess: Session) -> None:
        if sess.gap_timer is not None or not sess.buffer or sess.next_seq in sess.buffer:
            return
        loop = asyncio.get_running_loop()
        gap_s = _clamp_gap_timeout_s(sess.config.get("gap_timeout_ms", 1500))
        expected_head = sess.next_seq
        sess.gap_timer = loop.call_later(gap_s, self._on_gap_timeout, sess, expected_head)

    def _cancel_gap_timer(self, sess: Session) -> None:
        if sess.gap_timer is not None:
            sess.gap_timer.cancel()
            sess.gap_timer = None

    def _on_gap_timeout(self, sess: Session, expected_head: int) -> None:
        sess.gap_timer = None
        if sess.draining:
            return
        if sess.next_seq != expected_head or not sess.buffer or sess.next_seq in sess.buffer:
            return
        # D6: Give up entire contiguous missing run up to lowest buffered seq - 1
        min_buffered = min(sess.buffer.keys())
        for missing_seq in range(sess.next_seq, min_buffered):
            self._record_given_up(sess, missing_seq)
        sess.next_seq = min_buffered
        asyncio.create_task(self.drain(sess))

    def _on_cap_timeout(self, sess: Session, target_seq: int) -> None:
        pending = sess.buffer.get(target_seq)
        if pending is None or target_seq < sess.next_seq:
            return
        pending.cap_timer = None
        if sess.draining:
            # Re-check shortly after current drain finishes so cap is never dropped
            asyncio.get_running_loop().call_later(0.01, self._on_cap_timeout, sess, target_seq)
            return
        # D7: Give up all missing slots below target_seq and drain
        for s in range(sess.next_seq, target_seq):
            if s not in sess.buffer:
                self._record_given_up(sess, s)
        self._cancel_gap_timer(sess)
        asyncio.create_task(self.drain(sess))

    async def drain(self, sess: Session) -> None:
        """Process contiguous buffered events starting at sess.next_seq."""
        if sess.draining:
            return
        sess.draining = True
        try:
            while True:
                while sess.next_seq in sess.given_up:
                    sess.next_seq += 1
                pending = sess.buffer.get(sess.next_seq)
                if pending is None:
                    break
                self._cancel_gap_timer(sess)
                if pending.cap_timer is not None:
                    pending.cap_timer.cancel()
                    pending.cap_timer = None

                if pending.persist_task is not None:
                    await pending.persist_task
                status, body = await process(sess, pending.event)
                # Leave entry in buffer until response is stored so mid-flight duplicates await it
                sess.responses[sess.next_seq] = (pending.payload_hash, status, body)
                sess.proc_log.append(("processed", sess.next_seq))
                if not pending.future.done():
                    pending.future.set_result((status, body))
                del sess.buffer[sess.next_seq]
                sess.next_seq += 1

            # No await between buffer-empty check and draining = False
            if sess.buffer:
                self._arm_gap_timer(sess)
            else:
                self._cancel_gap_timer(sess)
        finally:
            sess.draining = False

    async def submit(self, event: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        """Submit a validated event to its session and return (status, body)."""
        sid: str = event["session_id"]
        seq: int = event["seq"]
        ev_type: str = event["type"]

        # 1. Session lookup
        sess = self.sessions.get(sid)
        if sess is None:
            if ev_type == "SESSION_START":
                if seq != 1:
                    return 400, {"error": "INVALID_FIELD"}  # D10
                cfg = event["config"]
                sess = Session(
                    id=sid,
                    config=cfg,
                    accounts={a["account_id"]: a["customer_id"] for a in cfg["accounts"]},
                )
                self.sessions[sid] = sess
            else:
                return 400, {"error": "UNKNOWN_SESSION"}

        phash = payload_hash(event)

        # 2. Duplicate check against stored responses (D9)
        if seq in sess.responses:
            stored_hash, status, body = sess.responses[seq]
            if stored_hash == phash:
                return status, body
            return 409, {"error": "PAYLOAD_MISMATCH"}

        # 3. Duplicate check against buffered/in-flight events (D9)
        if seq in sess.buffer:
            pending = sess.buffer[seq]
            if pending.payload_hash == phash:
                return await pending.future
            return 409, {"error": "PAYLOAD_MISMATCH"}

        # 4. Stale/given-up seq check (D8)
        if seq < sess.next_seq or seq in sess.given_up:
            return 409, {"error": "STALE_SEQ"}

        # 5. Account existence check for money events (PS §8.4)
        if ev_type in MONEY_TYPES:
            if event["account_id"] not in sess.accounts:
                return 400, {"error": "UNKNOWN_ACCOUNT"}
            if (
                ev_type == "TRANSFER"
                and event.get("rail") == "INTERNAL"
                and event["counterparty"]["account_id"] not in sess.accounts
            ):
                return 400, {"error": "UNKNOWN_ACCOUNT"}

        # 6. Buffer, arm timers, drain, and await result
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[tuple[int, dict[str, Any]]] = loop.create_future()
        persist_task = (
            asyncio.create_task(self.wal.append_event(event)) if self.wal is not None else None
        )
        pending = Pending(
            event=event,
            payload_hash=phash,
            future=fut,
            persist_task=persist_task,
        )
        sess.buffer[seq] = pending
        pending.cap_timer = loop.call_later(MAX_WAIT_S, self._on_cap_timeout, sess, seq)

        if ev_type == "RULES_UPDATE":
            # D19: start compiling now, even though the event may still be
            # waiting for its turn behind a gap. The compile overlaps the
            # gap timer.
            try:
                get_compiler().prefetch(event.get("rules") or {})
            except Exception:
                logger.exception("prefetch failed for session=%s seq=%s", sid, seq)

        if seq != sess.next_seq:
            self._arm_gap_timer(sess)

        await self.drain(sess)
        return await fut
