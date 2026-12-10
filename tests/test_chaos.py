"""Small deterministic chaos runs against the real ASGI application."""

from __future__ import annotations

import asyncio
import copy
import logging
import time
from typing import Any

import httpx
import pytest

from nightwatch.app import app, store
from nightwatch.compiler import get_compiler, set_compiler
from tests.test_differential import TableCompiler
from tools.chaos import _post, _rss_mb, _stress_night, run_chaos_session
from tools.fuzz_night import generate_night
from tools.oracle import run as oracle_run


@pytest.mark.anyio
async def test_concurrent_chaos_sessions_match_oracle_and_conserve_ledger() -> None:
    nights = [generate_night(seed) for seed in range(901, 906)]
    registry: dict[str, dict[str, Any]] = {}
    for _, entries in nights:
        for text, rule in entries.items():
            if text in registry:
                assert registry[text] == rule
            registry[text] = rule

    original_compiler = get_compiler()
    api_logger = logging.getLogger("nightwatch.api")
    old_level = api_logger.level
    loop = asyncio.get_running_loop()
    old_exception_handler = loop.get_exception_handler()
    task_errors: list[str] = []

    def record_task_error(_loop: asyncio.AbstractEventLoop, context: dict[str, Any]) -> None:
        task_errors.append(str(context.get("message", context)))

    loop.set_exception_handler(record_task_error)
    api_logger.setLevel(logging.WARNING)
    set_compiler(TableCompiler(registry))
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://test",
        ) as client:
            async def drive(index: int) -> tuple[list[dict[str, Any]], list[tuple[Any, ...]]]:
                events = copy.deepcopy(nights[index][0])
                for event in events:
                    if event["type"] == "SESSION_START":
                        event["config"]["gap_timeout_ms"] = 100
                sid = f"S-CHAOS-TEST-{index}"
                results = await run_chaos_session(
                    client,
                    "http://test",
                    events,
                    session_id=sid,
                    seed=901 + index,
                    wave_size=5,
                    max_stagger_s=0.005,
                    drop_seq=3 if index == 0 else None,
                    inject_invalid=True,
                    late_delay_s=0.11,
                )
                return events, results

            runs = await asyncio.gather(*(drive(index) for index in range(len(nights))))

        for index, (events, results) in enumerate(runs):
            sid = f"S-CHAOS-TEST-{index}"
            expected_events = {event["seq"]: event for event in events}
            actual: dict[int, tuple[int, dict[str, Any]]] = {}
            for event, status, body, _, elapsed in results:
                assert elapsed < 8.0
                if status == 200:
                    actual.setdefault(event["seq"], (status, body))
                elif event["seq"] == 3 and index == 0:
                    assert status == 409 and body == {"error": "STALE_SEQ"}
                else:
                    assert status == 400 and body == {"error": "INVALID_FIELD"}, (
                        f"session={sid} seq={event['seq']} response={status} {body!r}"
                    )

            session = store.sessions[sid]
            processed = [seq for kind, seq in session.proc_log if kind == "processed"]
            given_up = {seq for kind, seq in session.proc_log if kind == "given_up"}
            expected_bodies = oracle_run(
                [expected_events[seq] for seq in processed],
                given_up,
            )
            assert len(processed) == len(expected_bodies)
            for seq, expected in zip(processed, expected_bodies, strict=True):
                status, body = actual[seq]
                assert status == 200
                assert body == expected, f"session={sid} seq={seq}: {body!r} != {expected!r}"
            session.ledger.check_invariants()

        chaos_latencies = [result[4] for _, results in runs for result in results]
        assert max(chaos_latencies) < 8.0
        print(
            f"chaos sessions=5 requests={len(chaos_latencies)} "
            f"max={max(chaos_latencies) * 1000:.2f}ms"
        )
        assert not task_errors
    finally:
        set_compiler(original_compiler)
        api_logger.setLevel(old_level)
        loop.set_exception_handler(old_exception_handler)


@pytest.mark.anyio
async def test_duplicate_while_buffered_is_byte_identical() -> None:
    events, registry = generate_night(1901)
    start = copy.deepcopy(events[0])
    start["session_id"] = "S-CHAOS-PENDING-DUP"
    start["config"]["gap_timeout_ms"] = 100
    original_compiler = get_compiler()
    set_compiler(TableCompiler(registry))
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://test",
        ) as client:
            started = await client.post("/decide", json=start)
            assert started.status_code == 200
            seq2 = copy.deepcopy(events[1])
            seq3 = copy.deepcopy(events[2])
            for event in (seq2, seq3):
                event["session_id"] = start["session_id"]
            first = asyncio.create_task(client.post("/decide", json=seq3))
            await asyncio.sleep(0)
            duplicate = asyncio.create_task(client.post("/decide", json=seq3))
            await asyncio.sleep(0)
            await client.post("/decide", json=seq2)
            response1, response2 = await asyncio.gather(first, duplicate)
            assert response1.status_code == response2.status_code == 200
            assert response1.content == response2.content
    finally:
        set_compiler(original_compiler)


@pytest.mark.anyio
async def test_stress_50_sessions_200_events_latency_and_isolation() -> None:
    original_compiler = get_compiler()
    api_logger = logging.getLogger("nightwatch.api")
    old_level = api_logger.level
    set_compiler(TableCompiler({}))
    api_logger.setLevel(logging.WARNING)
    samples: list[float] = []
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://test",
        ) as client:
            async def drive(index: int) -> None:
                sid = f"S-CHAOS-STRESS-{index}"
                for event in _stress_night(sid, event_count=200):
                    _, status, body, _, elapsed = await _post(client, "http://test", event)
                    samples.append(elapsed)
                    assert status == 200, f"session={sid} seq={event['seq']} {body!r}"

            started = time.perf_counter()
            await asyncio.gather(*(drive(index) for index in range(50)))
            elapsed_s = time.perf_counter() - started

        ordered = sorted(samples)
        p50 = ordered[int((len(ordered) - 1) * 0.50)]
        p95 = ordered[int((len(ordered) - 1) * 0.95)]
        p99 = ordered[int((len(ordered) - 1) * 0.99)]
        print(
            f"chaos stress: requests={len(samples)} wall={elapsed_s:.2f}s "
            f"p50={p50 * 1000:.2f}ms p95={p95 * 1000:.2f}ms "
            f"p99={p99 * 1000:.2f}ms max={max(samples) * 1000:.2f}ms "
            f"rss={_rss_mb():.1f}MiB"
        )
        assert len(samples) == 50 * 202
        assert p95 < 0.150
        assert max(samples) < 8.0
        for index in range(50):
            session = store.sessions[f"S-CHAOS-STRESS-{index}"]
            session.ledger.check_invariants()
            assert session.ledger.available("A-1") == 1_000_000_000 - 200
    finally:
        set_compiler(original_compiler)
        api_logger.setLevel(old_level)
