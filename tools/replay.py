"""Replay a Night Watch JSON file against a running server (local or Render)."""

from __future__ import annotations

import argparse
import asyncio
import copy
import json
import sys
from pathlib import Path
from typing import Any

import httpx


def _compare_delivery(delivery: dict[str, Any], actual_status: int, actual_body: dict[str, Any]) -> tuple[int, int, list[str]]:
    """Compare actual response against expected delivery; return (passed_checks, total_checks, diffs)."""
    exp_status: int = delivery["status"]
    exp_body: dict[str, Any] = delivery["body"]
    diffs: list[str] = []
    passed = 0
    total = 0

    def check(label: str, got: Any, want: Any) -> None:
        nonlocal passed, total
        total += 1
        if got == want:
            passed += 1
        else:
            diffs.append(f"  {label}: got={got!r}, want={want!r}")

    check("status", actual_status, exp_status)
    for field in ("decision", "reason_codes", "matched_rules", "actions"):
        if field in exp_body:
            check(field, actual_body.get(field), exp_body[field])

    if "balance_after" in exp_body:
        check("balance_after", actual_body.get("balance_after"), exp_body["balance_after"])

    if "facts" in exp_body:
        actual_facts = actual_body.get("facts") or {}
        for k, v in exp_body["facts"].items():
            check(f"facts.{k}", actual_facts.get(k), v)

    return passed, total, diffs


async def _send_one(
    client: httpx.AsyncClient,
    url: str,
    event: dict[str, Any],
    delay_s: float = 0.0,
) -> tuple[int, dict[str, Any]]:
    if delay_s > 0:
        await asyncio.sleep(delay_s)
    resp = await client.post(f"{url}/decide", json=event, timeout=15.0)
    return resp.status_code, resp.json()


async def replay_night(
    night_path: Path,
    base_url: str,
    session_suffix: str | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> tuple[int, int, list[str]]:
    """Replay all deliveries in `night_path`; return (passed_checks, total_checks, lines)."""
    data = json.loads(night_path.read_text(encoding="utf-8"))
    deliveries: list[dict[str, Any]] = data["deliveries"]
    waves: list[dict[str, Any]] = data.get("waves", [])
    base_url = base_url.rstrip("/")

    def rewrite(ev: dict[str, Any]) -> dict[str, Any]:
        out = copy.deepcopy(ev)
        if session_suffix:
            out["session_id"] = f"{out['session_id']}-{session_suffix}"
        return out

    total_passed = 0
    total_checks = 0
    report_lines: list[str] = []

    client_kwargs: dict[str, Any] = {}
    if transport is not None:
        client_kwargs["transport"] = transport

    async with httpx.AsyncClient(**client_kwargs) as client:
        i = 0
        while i < len(deliveries):
            d = deliveries[i]
            wave_kind = d.get("wave", "seq")

            if wave_kind == "ooo":
                block_id = d.get("block")
                group: list[dict[str, Any]] = []
                while i < len(deliveries) and deliveries[i].get("wave") == "ooo" and deliveries[i].get("block") == block_id:
                    group.append(deliveries[i])
                    i += 1

                # Order by waves[block_id]["order"] if available
                if isinstance(block_id, int) and block_id < len(waves) and "order" in waves[block_id]:
                    order = waves[block_id]["order"]
                    by_seq = {item["event"]["seq"]: item for item in group}
                    ordered = [by_seq[s] for s in order if s in by_seq]
                    for item in group:
                        if item not in ordered:
                            ordered.append(item)
                    group = ordered

                results = await asyncio.gather(*[
                    _send_one(client, base_url, rewrite(item["event"]), delay_s=0.03 * idx)
                    for idx, item in enumerate(group)
                ])
                for item, (st, body) in zip(group, results):
                    p, t, diffs = _compare_delivery(item, st, body)
                    total_passed += p
                    total_checks += t
                    seq = item["event"]["seq"]
                    status_tag = "PASS" if not diffs else "FAIL"
                    report_lines.append(f"seq={seq} (ooo) {status_tag} ({p}/{t})")
                    report_lines.extend(diffs)
            else:
                if wave_kind != "seq":
                    report_lines.append(f"WARN: unknown wave kind {wave_kind!r}; treating as seq")
                st, body = await _send_one(client, base_url, rewrite(d["event"]))
                p, t, diffs = _compare_delivery(d, st, body)
                total_passed += p
                total_checks += t
                seq = d["event"]["seq"]
                status_tag = "PASS" if not diffs else "FAIL"
                report_lines.append(f"seq={seq} ({wave_kind}) {status_tag} ({p}/{t})")
                report_lines.extend(diffs)
                i += 1

    return total_passed, total_checks, report_lines


def main() -> int:
    parser = argparse.ArgumentParser(description="Replay a Night Watch night JSON file.")
    parser.add_argument("night_json", type=Path, help="Path to night JSON file")
    parser.add_argument("--url", default="http://localhost:8000", help="Service base URL")
    parser.add_argument("--session-suffix", default=None, help="Optional suffix for session_id")
    args = parser.parse_args()

    passed, total, lines = asyncio.run(
        replay_night(args.night_json, args.url, args.session_suffix)
    )
    for line in lines:
        print(line)
    print(f"\nSummary: {passed}/{total} checks passed.")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
