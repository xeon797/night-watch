"""Out-of-order and load driver for Night Watch's HTTP API."""

from __future__ import annotations

import argparse
import asyncio
import random
import sys
import time
from datetime import datetime, timedelta
from typing import Any

import httpx

if __package__:
    from tools.fuzz_night import generate_night
else:
    from fuzz_night import generate_night


async def _post(
    client: httpx.AsyncClient,
    url: str,
    event: dict[str, Any],
    delay: float = 0.0,
) -> tuple[dict[str, Any], int, dict[str, Any], bytes, float]:
    if delay:
        await asyncio.sleep(delay)
    started = time.perf_counter()
    response = await client.post(f"{url.rstrip('/')}/decide", json=event, timeout=8.0)
    elapsed = time.perf_counter() - started
    try:
        body = response.json()
    except ValueError:
        body = {"error": "INVALID_JSON_RESPONSE"}
    return event, response.status_code, body, response.content, elapsed


async def run_chaos_session(
    client: httpx.AsyncClient,
    url: str,
    events: list[dict[str, Any]],
    *,
    session_id: str,
    seed: int,
    wave_size: int = 8,
    max_stagger_s: float = 0.1,
    drop_seq: int | None = None,
    inject_invalid: bool = False,
    late_delay_s: float = 0.02,
) -> list[tuple[dict[str, Any], int, dict[str, Any], bytes, float]]:
    """Deliver one generated night with shuffled waves, duplicates, and optional faults."""
    rng = random.Random(seed)
    rewritten: list[dict[str, Any]] = []
    for source in events:
        event = dict(source)
        event["session_id"] = session_id
        if event["type"] == "SESSION_START":
            event["config"] = dict(event["config"])
            event["config"]["gap_timeout_ms"] = max(
                10, min(3000, int(event["config"].get("gap_timeout_ms", 1500)))
            )
        rewritten.append(event)

    start = next(event for event in rewritten if event["type"] == "SESSION_START")
    results = [await _post(client, url, start)]
    rest = [event for event in rewritten if event is not start and event["seq"] != drop_seq]
    if inject_invalid:
        first = min((event for event in rest if event["seq"] > 1), key=lambda ev: ev["seq"])
        invalid = dict(first)
        invalid["seq"] = "not-an-integer"
        invalid_result = await _post(client, url, invalid)
        results.append(invalid_result)

    cursor = 0
    while cursor < len(rest):
        size = rng.randint(2, max(2, wave_size))
        wave = rest[cursor : cursor + size]
        cursor += len(wave)
        rng.shuffle(wave)
        requests: list[tuple[dict[str, Any], float]] = []
        duplicate_target: dict[str, Any] | None = None
        if len(wave) > 1 and rng.randrange(2) == 0:
            duplicate_target = wave[rng.randrange(len(wave))]
        for event in wave:
            requests.append((event, rng.uniform(0, max_stagger_s)))
        if duplicate_target is not None:
            requests.append((dict(duplicate_target), rng.uniform(0, max_stagger_s)))
        wave_results = await asyncio.gather(
            *(_post(client, url, event, delay) for event, delay in requests)
        )
        results.extend(wave_results[: len(wave)])
        if duplicate_target is not None:
            original = next(
                result for result in wave_results[: len(wave)]
                if result[0]["seq"] == duplicate_target["seq"]
            )
            duplicate = wave_results[-1]
            if duplicate[1] != original[1] or duplicate[3] != original[3]:
                raise AssertionError(
                    f"seq={duplicate_target['seq']} duplicate response differs"
                )
            results.append(duplicate)

    if drop_seq is not None:
        late = next(event for event in rewritten if event["seq"] == drop_seq)
        await asyncio.sleep(late_delay_s)
        late_result = await _post(client, url, late)
        if late_result[1] != 409 or late_result[2] != {"error": "STALE_SEQ"}:
            raise AssertionError(f"late seq={drop_seq} was not rejected as stale: {late_result!r}")
        results.append(late_result)
    return results


def _stress_night(session_id: str, event_count: int = 200) -> list[dict[str, Any]]:
    start = datetime(2026, 12, 10, 22, 0, 0)

    def stamp(offset: int) -> str:
        return (start + timedelta(seconds=offset)).strftime("%Y-%m-%dT%H:%M:%S+06:00")

    events: list[dict[str, Any]] = [{
        "session_id": session_id,
        "seq": 1,
        "type": "SESSION_START",
        "ts": stamp(0),
        "received_at": stamp(0),
        "config": {
            "night_start": stamp(0),
            "night_end": stamp(3600),
            "hold_capacity_per_hour": 10,
            "gap_timeout_ms": 1500,
            "accounts": [{"account_id": "A-1", "customer_id": "C-1", "balance": 1_000_000_000}],
            "rules": {"version": "R-1", "default": {"decision": "APPROVE", "reason": "NONE"}, "rules": []},
        },
    }]
    customer = {
        "id": "C-1", "segment": "SALARIED", "age_band": "26-35",
        "account_age_days": 1000, "last_active_days": 1,
        "avg_monthly_out": 100000, "home_geo": "Dhaka",
    }
    for seq in range(2, event_count + 2):
        ts = stamp(seq)
        events.append({
            "session_id": session_id, "seq": seq, "type": "BILL_PAY",
            "ts": ts, "received_at": ts, "customer": customer,
            "account_id": "A-1", "amount": 1, "biller_category": "ELECTRICITY",
        })
    seq = event_count + 2
    events.append({
        "session_id": session_id, "seq": seq, "type": "SESSION_END",
        "ts": stamp(seq), "received_at": stamp(seq),
    })
    return events


def _rss_mb() -> float:
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes

        class ProcessMemoryCounters(ctypes.Structure):
            _fields_ = [
                ("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD),
                ("PeakWorkingSetSize", ctypes.c_size_t), ("WorkingSetSize", ctypes.c_size_t),
                ("QuotaPeakPagedPoolUsage", ctypes.c_size_t), ("QuotaPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t), ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                ("PagefileUsage", ctypes.c_size_t), ("PeakPagefileUsage", ctypes.c_size_t),
            ]

        counters = ProcessMemoryCounters()
        counters.cb = ctypes.sizeof(counters)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.GetCurrentProcess.restype = wintypes.HANDLE
        psapi = ctypes.WinDLL("psapi", use_last_error=True)
        psapi.GetProcessMemoryInfo.argtypes = (
            wintypes.HANDLE,
            ctypes.POINTER(ProcessMemoryCounters),
            wintypes.DWORD,
        )
        psapi.GetProcessMemoryInfo.restype = wintypes.BOOL
        if psapi.GetProcessMemoryInfo(
            kernel32.GetCurrentProcess(),
            ctypes.byref(counters),
            counters.cb,
        ):
            return counters.WorkingSetSize / (1024 * 1024)
        return 0.0
    import resource

    value = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return value / (1024 * 1024 if sys.platform != "darwin" else 1024)


def _percentile(samples: list[float], percentile: float) -> float:
    ordered = sorted(samples)
    if not ordered:
        return 0.0
    index = min(len(ordered) - 1, int((len(ordered) - 1) * percentile))
    return ordered[index]


async def _rush_burst(
    client: httpx.AsyncClient,
    url: str,
    seed: int,
) -> tuple[list[float], list[str]]:
    sid = f"S-CHAOS-RUSH-{seed}"
    events = _stress_night(sid, event_count=30)
    _, status, body, _, _ = await _post(client, url, events[0])
    if status != 200:
        return [], [f"{sid} SESSION_START status={status} body={body}"]
    rng = random.Random(seed)
    requests = events[1:-1]
    rng.shuffle(requests)
    results = await asyncio.gather(*(_post(client, url, event) for event in requests))
    failures = [
        f"{sid} seq={event['seq']} status={status} body={body}"
        for event, status, body, _, _ in results
        if status != 200 or body.get("decision") != "APPROVE"
    ]
    return [result[4] for result in results], failures


async def _run(args: argparse.Namespace) -> int:
    latencies: list[float] = []
    failures: list[str] = []
    async with httpx.AsyncClient() as client:
        if args.stress:
            async def stress_one(index: int) -> None:
                sid = f"S-CHAOS-STRESS-{args.seed}-{index}"
                for event in _stress_night(sid, args.events):
                    _, status, body, _, elapsed = await _post(client, args.url, event)
                    latencies.append(elapsed)
                    if status != 200:
                        failures.append(f"{sid} seq={event['seq']} status={status} body={body}")

            await asyncio.gather(*(stress_one(i) for i in range(args.sessions)))
        else:
            nights = [generate_night(args.seed + i)[0] for i in range(args.sessions)]

            async def chaos_one(index: int) -> None:
                sid = f"S-CHAOS-{args.seed}-{index}"
                results = await run_chaos_session(
                    client,
                    args.url,
                    nights[index],
                    session_id=sid,
                    seed=args.seed + index,
                    wave_size=args.wave_size,
                    max_stagger_s=args.max_stagger_ms / 1000,
                    drop_seq=3,
                    inject_invalid=True,
                )
                latencies.extend(result[4] for result in results)
                failures.extend(
                    f"{sid} seq={event['seq']} status={status} body={body}"
                    for event, status, body, _, _ in results
                    if status != 200
                    and not (status == 400 and body == {"error": "INVALID_FIELD"})
                    and not (status == 409 and body == {"error": "STALE_SEQ"})
                )

            await asyncio.gather(*(chaos_one(i) for i in range(args.sessions)))
            if args.rush:
                rush_latencies, rush_failures = await _rush_burst(client, args.url, args.seed)
                latencies.extend(rush_latencies)
                failures.extend(rush_failures)

    print(
        f"requests={len(latencies)} max={max(latencies, default=0):.3f}s "
        f"p50={_percentile(latencies, .50):.3f}s "
        f"p95={_percentile(latencies, .95):.3f}s "
        f"p99={_percentile(latencies, .99):.3f}s rss={_rss_mb():.1f}MiB"
    )
    for failure in failures:
        print(f"FAIL {failure}")
    return int(
        bool(failures)
        or max(latencies, default=0) >= 8.0
        or (args.stress and _percentile(latencies, .95) >= 0.150)
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://localhost:8000")
    parser.add_argument("--seed", type=int, default=1)
    parser.add_argument("--sessions", type=int, default=5)
    parser.add_argument("--wave-size", type=int, default=8)
    parser.add_argument("--max-stagger-ms", type=int, default=100)
    parser.add_argument("--rush", action="store_true", help="add 30 simultaneous requests to one account")
    parser.add_argument("--stress", action="store_true", help="run sequential 200-event sessions concurrently")
    parser.add_argument("--events", type=int, default=200, help="money events per stress session")
    args = parser.parse_args()
    if args.sessions < 1 or args.wave_size < 2 or args.max_stagger_ms < 0 or args.events < 1:
        parser.error("sessions/events must be positive, wave-size >= 2, and stagger nonnegative")
    return asyncio.run(_run(args))


if __name__ == "__main__":
    raise SystemExit(main())
