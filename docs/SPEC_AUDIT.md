# Spec Audit

## Differential findings

The independent standard-library oracle and the ASGI service agreed on every
graded response field across 300 seeded nights (`FUZZ_N=300`). No differential
findings or spec-driven corrections were needed in this run.

## Chaos and load findings

Five generated sessions were driven concurrently with shuffled delivery,
duplicates, an invalid retry, and a dropped/late sequence. All processed bodies
matched the independent oracle; there were no task exceptions, 500s, leaked
session state, or ledger-invariant violations. A separate buffered-duplicate
case returned byte-identical responses.

The in-process no-op-compiler stress run processed 50 sessions x 200 money
events plus start/end (10,100 requests) in 12.73 s: p50 1.06 ms, p95 1.73 ms,
p99 2.51 ms, max 76.96 ms, peak RSS 107.4 MiB. The 20-rule evaluation reading
all 49 window features over 5,000 history events took 2.39 ms, below the 300 ms
budget. The existing one-account 30-request burst regression also passes.
