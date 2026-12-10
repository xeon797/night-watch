"""Append-only JSONL write-ahead log for crash recovery."""

from __future__ import annotations

import asyncio
import json
import logging
import os
from pathlib import Path
from typing import Any

from nightwatch.compiler import get_compiler
from nightwatch.validation import ValidationError, validate

logger = logging.getLogger(__name__)
DEFAULT_WAL_PATH = ".cache/nightwatch_wal.jsonl"


class WalWriter:
    """Serialize accepted events and given-up sequence markers to JSONL."""

    def __init__(self, path: str | os.PathLike[str] | None = None) -> None:
        self.path = Path(path) if path else None
        self._lock = asyncio.Lock()

    @classmethod
    def from_env(cls) -> WalWriter:
        return cls(os.environ.get("WAL_PATH", DEFAULT_WAL_PATH))

    async def append_event(self, event: dict[str, Any]) -> None:
        await self._append({"kind": "event", "event": event})

    async def append_given_up(self, session_id: str, seq: int) -> None:
        await self._append({"kind": "given_up", "session_id": session_id, "seq": seq})

    async def _append(self, record: dict[str, Any]) -> None:
        if self.path is None:
            return
        encoded = (json.dumps(record, sort_keys=True, ensure_ascii=False) + "\n").encode("utf-8")
        async with self._lock:
            try:
                await asyncio.to_thread(self._append_sync, encoded)
            except OSError:
                logger.exception("Could not append to WAL %s; continuing without this recovery record", self.path)

    def _append_sync(self, encoded: bytes) -> None:
        assert self.path is not None
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(self.path, os.O_APPEND | os.O_CREAT | os.O_RDWR, 0o600)
        try:
            size = os.lseek(fd, 0, os.SEEK_END)
            if size:
                os.lseek(fd, -1, os.SEEK_END)
                if os.read(fd, 1) != b"\n":
                    os.write(fd, b"\n")
            remaining = memoryview(encoded)
            while remaining:
                written = os.write(fd, remaining)
                if written == 0:
                    raise OSError("short write while appending WAL record")
                remaining = remaining[written:]
            os.fsync(fd)
        finally:
            os.close(fd)


def read_records(path: str | os.PathLike[str] | None) -> list[dict[str, Any]]:
    """Read valid WAL lines; tolerate and warn about corrupted partial records."""
    if not path:
        return []
    wal_path = Path(path)
    records: list[dict[str, Any]] = []
    try:
        if not wal_path.exists() or wal_path.stat().st_size == 0:
            return records
        with wal_path.open("rb") as stream:
            for line_number, raw in enumerate(stream, 1):
                try:
                    record = json.loads(raw)
                except (json.JSONDecodeError, UnicodeDecodeError):
                    logger.warning("Ignoring malformed WAL record %s:%d", wal_path, line_number)
                    continue
                if isinstance(record, dict):
                    records.append(record)
                else:
                    logger.warning("Ignoring non-object WAL record %s:%d", wal_path, line_number)
    except OSError:
        logger.exception("Could not read WAL %s", wal_path)
    return records


async def recover_store(store: Any, path: str | os.PathLike[str] | None) -> None:
    """Rebuild sessions from WAL without making external compiler calls."""
    records = read_records(path)
    events_by_session: dict[str, dict[int, dict[str, Any]]] = {}
    given_up_by_session: dict[str, set[int]] = {}

    for record in records:
        kind = record.get("kind")
        if kind == "event":
            event = record.get("event")
            validated = validate(event)
            if isinstance(validated, ValidationError):
                logger.warning("Ignoring invalid event in WAL")
                continue
            sid = validated["session_id"]
            events_by_session.setdefault(sid, {})[validated["seq"]] = validated
        elif kind == "given_up":
            sid, seq = record.get("session_id"), record.get("seq")
            if isinstance(sid, str) and isinstance(seq, int) and not isinstance(seq, bool) and seq > 0:
                given_up_by_session.setdefault(sid, set()).add(seq)
            else:
                logger.warning("Ignoring malformed given_up WAL record")
        else:
            logger.warning("Ignoring unknown WAL record kind %r", kind)

    original_wal = store.wal
    store.wal = None
    active_compiler = get_compiler()
    client = getattr(active_compiler, "client", None)
    original_api_key = getattr(client, "api_key", None)
    if original_api_key is not None:
        client.api_key = ""
    try:
        for sid, event_map in events_by_session.items():
            markers = given_up_by_session.get(sid, set())
            for seq in sorted(event_map):
                session = store.sessions.get(sid)
                if session is not None:
                    while session.next_seq < seq:
                        missing = session.next_seq
                        session.given_up.add(missing)
                        session.proc_log.append(("given_up", missing))
                        await store.drain(session)
                await store.submit(event_map[seq])
            session = store.sessions.get(sid)
            if session is not None:
                for seq in sorted(markers):
                    if seq >= session.next_seq and seq not in session.given_up:
                        session.given_up.add(seq)
                        session.proc_log.append(("given_up", seq))
                await store.drain(session)
    finally:
        if original_api_key is not None:
            client.api_key = original_api_key
        store.wal = original_wal
