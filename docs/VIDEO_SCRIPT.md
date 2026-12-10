# Night Watch — 90-second walkthrough

**[0:00–0:12 | Show the service diagram]**

Night Watch is a single-worker FastAPI service for event-driven transaction
decisions. Each session has isolated state, and a sequence-aware processor
feeds events to the rule engine and ledger.

**[0:12–0:30 | Show an out-of-order event wave]**

Events can arrive out of order. We buffer them by sequence, process them in
order, and bound the wait for missing events. A repeated sequence with the same
payload returns the original response; a changed payload is rejected. Accepted
events and given-up sequence markers also go to a JSONL write-ahead log, so a
restart can rebuild the session without calling an external model.

**[0:30–0:48 | Show balance, hold, and freeze state]**

Every transaction passes through a ledger that tracks available balances,
analyst holds, hourly hold capacity, and frozen accounts. Verdicts resolve
eligible holds, while declined events remain in history for later rules. These
checks keep the money state consistent as the event stream advances.

**[0:48–1:06 | Show compiler chain and verifier]**

Rules start as desk language. In auto mode, compilation checks verified cache
entries, then uses Gemini within a strict time budget, followed by deterministic
pattern parsing or a safe never-match placeholder. Independent verifiers check
the candidate against the published rule language before it can affect a
decision.

**[1:06–1:30 | Show test results and finish on the dashboard]**

We validate behavior with hand-derived Night 0 and Night 1 goldens, plus an
independent oracle that compares full responses across hundreds of generated
nights. Chaos tests add reordered requests, duplicates, dropped events, and
concurrent sessions; load tests measure latency and ledger invariants. The
result is a fast, recoverable decision service whose behavior is checked
against the specification—not just against itself.
