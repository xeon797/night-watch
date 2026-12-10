# Night Watch — Spec Decisions

Every judgment call or ambiguity resolution is recorded here.

| ID | Question | Decision | Spec Section | Where Implemented |
|---|---|---|---|---|
| D1 | Should compilation failure return HTTP 422? | The service NEVER returns 422. Compilation degrades gracefully (unknown concepts become facts that always read as missing). | RL §1.8, PS §8.4 | `compiler/` (future), `rules/facts.py` |
| D2 | How are multiple matched rules combined into a single decision, reasons, matched_rules, and freeze? | `decision` = most severe of matched rules (`DECLINE` > `HOLD` > `APPROVE`); no match = `ruleset.default.decision`. `reason_codes` = distinct reasons of all matched rules in evaluation order, dropping `NONE` if any real reason exists; `["NONE"]` if empty; with no match use `[default.reason]`. `matched_rules` = ids in evaluation order. `freeze` = final decision is `DECLINE` and any matched `DECLINE` rule has `freeze: true`. | RL §1.2, PS §8.2, PS §10.2 | `nightwatch/rules/resolve.py` |
| D3 | How are duplicate payloads compared for `PAYLOAD_MISMATCH`? | Duplicate detection compares the canonical JSON of the payload excluding `received_at`. | PS §6, PS §7.2, PS §8.4 | `nightwatch/session.py` (future) |
| D4 | When does an `ANALYST_VERDICT` with `FRAUD` mark a payee as `confirmed_fraud`? | A `FRAUD` verdict marks the payee as `confirmed_fraud` only if `ref_seq` is a processed `TRANSFER` in history. | PS §10.4, RL §1.5 | `nightwatch/history.py`, `nightwatch/ledger.py` (future) |
| D5 | How are timezones and DST handled in time math? | All time math uses fixed `UTC+06:00` (Dhaka has no DST). | PS §4, PS §7.2, RL §1.5 | `nightwatch/validation.py`, `nightwatch/history.py`, `nightwatch/rules/facts.py`, `nightwatch/rules/features.py` |
