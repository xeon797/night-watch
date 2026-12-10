# 🎬 Night Watch — 90-second walkthrough

*Presenter cue: keep the pace brisk; each segment is about 15–18 seconds.*

| Time | Visual | Voice-over |
|---|---|---|
| **0:00–0:12** | **🌙 Open:** title, then the service diagram | Night Watch is a single-worker FastAPI service for real-time transaction decisions. Each night has isolated state, and a sequence-aware processor connects the rule engine to a money-safe ledger. |
| **0:12–0:30** | **↕️ Reordering:** animate an event arriving before its predecessor; show the same request twice | Events can arrive out of order, so we buffer by sequence and bound the wait for gaps. An identical duplicate gets the original response; a changed payload is rejected. Accepted events and given-up markers enter a JSONL write-ahead log, allowing recovery without an external model call. |
| **0:30–0:48** | **💳 Ledger:** balance, hold, and freeze indicators | The ledger tracks available balances, analyst holds, hourly capacity, and frozen accounts. Verdicts resolve eligible holds, and declined transactions still feed later history-based rules. |
| **0:48–1:06** | **🧠 Compiler:** reveal cache → Gemini → fallback → placeholder | Desk language becomes a rule AST through a hybrid compiler. Verified cache comes first, then Gemini within a strict time budget, then deterministic parsing or a safe never-match placeholder. Independent verifiers check candidates against the published rule language. |
| **1:06–1:30** | **🧪 Evidence:** golden nights, oracle diff, chaos and latency panels | We test against hand-derived Night 0 and Night 1 outcomes, then compare full responses with an independent oracle across hundreds of generated nights. Chaos tests add reordering, duplicates, dropped events, and concurrent sessions. The result is a fast, recoverable service checked against the specification—not just against itself. |

**Closing frame:** `Night Watch · RUET CSE Fest 2K27`
