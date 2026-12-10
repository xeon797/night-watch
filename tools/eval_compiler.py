"""Measure the real compiler against the gold set.

Runs the live Gemini compiler over sampled gold items and reports:

- exact-AST-match % (the headline number)
- outcome-match % (decision / reason / freeze / stop)
- per-feature confusion (expected vs got) for the decoy families
- verifier error and retry rates
- latency p50 / p95

Usage:

    python tools/eval_compiler.py --n 60 [--seed S] [--models m1,m2] [--no-cache]

Exit code 1 if the exact-match rate is below the threshold (default 95%).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import random
import statistics
import sys
import time
from collections import Counter
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).parent))
sys.path.insert(0, str(Path(__file__).parent.parent))

from gold import GOLD_PATH, ast_equal

from nightwatch.compiler.gemini import GeminiClient
from nightwatch.compiler.gemini_compiler import GeminiCompiler, cache_key
from nightwatch.compiler.verify import verify


def load_gold(path: Path = GOLD_PATH) -> list[dict[str, Any]]:
    """Load the gold set."""
    items: list[dict[str, Any]] = []
    with path.open("r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if line:
                items.append(json.loads(line))
    return items


def _outcome_of(rule: dict[str, Any]) -> dict[str, Any]:
    then = rule.get("then") or {}
    return {
        "decision": then.get("decision"),
        "reason": then.get("reason"),
        "freeze": bool(then.get("freeze", False)),
        "stop": bool(rule.get("stop", False)),
    }


def _facts_of(rule: dict[str, Any]) -> list[str]:
    """Every fact name referenced by a compiled rule."""
    out: list[str] = []

    def walk(node: Any) -> None:
        if not isinstance(node, dict):
            return
        if "fact" in node and "op" in node:
            out.append(str(node.get("fact")))
            return
        for key in ("all", "any"):
            if key in node and isinstance(node[key], list):
                for child in node[key]:
                    walk(child)
        if "not" in node:
            walk(node["not"])

    walk(rule.get("when"))
    return out


def run_offline_replay(fixtures_path: Path) -> int:
    """Verify recorded model candidates without making provider calls."""
    if not fixtures_path.is_file():
        print(f"SKIP: no recorded offline fixtures at {fixtures_path}")
        return 0

    total = 0
    failed = 0
    with fixtures_path.open("r", encoding="utf-8") as fh:
        for line_number, line in enumerate(fh, start=1):
            if not line.strip():
                continue
            fixture = json.loads(line)
            if not isinstance(fixture, dict):
                raise TypeError(f"{fixtures_path}:{line_number}: expected a JSON object")
            text = fixture.get("text")
            candidate = fixture.get("candidate", fixture.get("ast"))
            if not isinstance(text, str) or not isinstance(candidate, dict):
                raise TypeError(
                    f"{fixtures_path}:{line_number}: each record needs text and candidate/ast"
                )
            total += 1
            report = verify(text, candidate)
            if report.errors:
                failed += 1
                print(f"FAIL line={line_number}: {'; '.join(report.errors)}")

    print(f"offline replay: {total - failed}/{total} candidates verified; errors={failed}")
    return int(failed > 0)


async def compile_one(compiler: GeminiCompiler, item: dict[str, Any]) -> dict[str, Any]:
    """Compile one gold item and return its outcome plus diagnostics."""
    expected = item["expected_ast"]
    rule_id = expected["id"]
    text = item["text"]

    started = time.perf_counter()
    result = await compiler._compile_one(rule_id, text, cache_key(text))
    elapsed_ms = (time.perf_counter() - started) * 1000.0

    report = None
    if result is not None:
        report = verify(text, result)

    return {
        "id": rule_id,
        "note": item.get("note", ""),
        "text": text,
        "expected": expected,
        "got": result,
        "report": report,
        "elapsed_ms": elapsed_ms,
    }


async def run(args: argparse.Namespace) -> int:
    """Run the eval and print the report. Returns the process exit code."""
    items = load_gold()
    if args.n > 0:
        rng = random.Random(args.seed)
        # Always keep the adversarial items: they are the spec's traps.
        adversarial = [i for i in items if i.get("source") == "adversarial"]
        rest = [i for i in items if i.get("source") != "adversarial"]
        rng.shuffle(rest)
        keep = max(0, args.n - len(adversarial))
        items = adversarial + rest[:keep]

    models: list[str] | None = None
    if args.models:
        models = [m.strip() for m in args.models.split(",") if m.strip()]

    client = GeminiClient(models=models)
    if not client.available:
        print("GEMINI_API_KEY is not set; cannot run a live evaluation.", file=sys.stderr)
        return 2

    cache_path = Path(args.cache_path) if args.cache_path else None
    compiler = GeminiCompiler(client, cache_path=cache_path, use_cache=not args.no_cache)

    print(f"Evaluating {len(items)} gold items against {client.models} ...")
    results: list[dict[str, Any]] = []
    sem = asyncio.Semaphore(args.concurrency)

    async def worker(item: dict[str, Any]) -> None:
        async with sem:
            results.append(await compile_one(compiler, item))

    started = time.perf_counter()
    await asyncio.gather(*(worker(i) for i in items))
    total_s = time.perf_counter() - started

    exact = 0
    outcome_match = 0
    failures: list[dict[str, Any]] = []
    confusion: Counter[tuple[str, str]] = Counter()
    latencies: list[float] = []

    for res in results:
        latencies.append(res["elapsed_ms"])
        expected = res["expected"]
        got = res["got"]
        if got is None:
            failures.append(res)
            continue
        if ast_equal(expected, got):
            exact += 1
        else:
            failures.append(res)
        if _outcome_of(expected) == _outcome_of(got):
            outcome_match += 1
        exp_facts = _facts_of(expected)
        got_facts = _facts_of(got)
        for ef in exp_facts:
            if ef not in got_facts:
                confusion[(ef, str(got_facts))] += 1

    total = len(results)
    pct = lambda n: (100.0 * n / total) if total else 0.0
    stats = compiler.stats.snapshot()

    print()
    print("=" * 68)
    print("COMPILER EVALUATION")
    print("=" * 68)
    print(f"items                 : {total}")
    print(f"exact AST match       : {exact}/{total}  ({pct(exact):.1f}%)")
    print(f"outcome match         : {outcome_match}/{total}  ({pct(outcome_match):.1f}%)")
    print(f"model calls           : {stats['model_calls']}")
    print(f"model errors          : {stats['model_errors']}")
    print(f"retries               : {stats['retries']}")
    print(f"hedges                : {stats['hedges']}")
    print(f"cache hits / misses   : {stats['cache_hits']} / {stats['cache_misses']}")
    if latencies:
        ordered = sorted(latencies)
        print(f"latency p50           : {statistics.median(ordered):.0f} ms")
        print(f"latency p95           : {ordered[min(len(ordered) - 1, int(0.95 * (len(ordered) - 1)))]:.0f} ms")
    print(f"wall clock            : {total_s:.1f} s")
    print()

    if confusion:
        print("Per-feature confusion (expected fact missing from the answer):")
        for (exp, got), count in confusion.most_common(15):
            print(f"  {count:3d}x  expected {exp}")
            print(f"        got      {got}")
        print()

    if failures:
        print(f"--- {min(len(failures), 10)} worst failures ---")
        for res in failures[:10]:
            print()
            print(f"[{res['id']}] {res['note']}")
            print(f"  text     : {res['text'][:300]}")
            print(f"  expected : {json.dumps(res['expected'], ensure_ascii=False)[:400]}")
            print(f"  got      : {json.dumps(res['got'], ensure_ascii=False)[:400] if res['got'] else None}")
            if res["report"] is not None:
                for err in res["report"].errors[:4]:
                    print(f"  error    : {err}")
                for warn in res["report"].warnings[:3]:
                    print(f"  warning  : {warn}")
    print()

    threshold = args.threshold
    ok = pct(exact) >= threshold
    print(f"RESULT: {'PASS' if ok else 'FAIL'} "
          f"(exact-match {pct(exact):.1f}% vs threshold {threshold:.1f}%)")

    if args.json_out:
        Path(args.json_out).write_text(
            json.dumps(
                {
                    "items": total,
                    "exact": exact,
                    "exact_pct": round(pct(exact), 2),
                    "outcome_pct": round(pct(outcome_match), 2),
                    "latency_p50_ms": round(statistics.median(latencies), 1) if latencies else 0,
                    "latency_p95_ms": (
                        round(sorted(latencies)[min(len(latencies) - 1, int(0.95 * (len(latencies) - 1)))], 1)
                        if latencies
                        else 0
                    ),
                    "model_calls": stats["model_calls"],
                    "model_errors": stats["model_errors"],
                    "retries": stats["retries"],
                    "failures": [
                        {
                            "id": r["id"],
                            "note": r["note"],
                            "text": r["text"],
                            "expected": r["expected"],
                            "got": r["got"],
                            "errors": r["report"].errors if r["report"] else [],
                        }
                        for r in failures
                    ],
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        print(f"Wrote {args.json_out}")

    return 0 if ok else 1


def main() -> int:
    """CLI entry point."""
    parser = argparse.ArgumentParser(description="Evaluate the rule compiler on the gold set.")
    parser.add_argument("--n", type=int, default=60, help="how many gold items to evaluate")
    parser.add_argument("--seed", type=int, default=7, help="sampling seed")
    parser.add_argument("--models", type=str, default=None, help="comma-separated model list")
    parser.add_argument("--no-cache", action="store_true", help="ignore the persistent cache")
    parser.add_argument("--cache-path", type=str, default=None, help="override the cache path")
    parser.add_argument("--concurrency", type=int, default=4, help="parallel compiles")
    parser.add_argument("--threshold", type=float, default=95.0, help="exact-match threshold")
    parser.add_argument("--json-out", type=str, default=None, help="write a JSON report here")
    parser.add_argument(
        "--offline-replay",
        nargs="?",
        const="tests/data/compiler_fixtures.jsonl",
        metavar="JSONL",
        help="verify recorded text/candidate JSONL fixtures without network calls",
    )
    args = parser.parse_args()
    if args.offline_replay is not None:
        return run_offline_replay(Path(args.offline_replay))
    return asyncio.run(run(args))


if __name__ == "__main__":
    raise SystemExit(main())
