# Night Watch — Spec Digest

## 1. Decision Pipeline (PS §10.2)
Every valid, new **money event** goes through steps 1–7 in order (first step producing a response ends it, except 5–7 always follow 4). Non-money events return `ACK` (`reason_codes: ["NONE"]`, `matched_rules: []`, `actions: []`) and skip the pipeline.

1. **Money coming in** (`SALARY_CREDIT`, `REMITTANCE_IN`): Credit `amount` (even if frozen); respond `APPROVE` with `["NONE"]`. No rules evaluated.
2. **Frozen account**: If `account_id` is frozen -> `DECLINE` with `["ACCOUNT_FROZEN"]`, `matched_rules: []`, `actions: []`.
3. **Insufficient funds**: If available balance `< amount` -> `DECLINE` with `["INSUFFICIENT_FUNDS"]`, `matched_rules: []`, `actions: []`.
4. **Rule engine** (RL §1): Evaluate enabled rules sorted by `(priority, id codepoint order)`. Stop only if a `stop: true` rule **matches**.
5. **Hold capacity** (PS §10.3): If decision is `HOLD` and Dhaka-hour capacity (`hold_capacity_per_hour`) is exhausted -> decision becomes `APPROVE`, `reason_codes` becomes `["HOLD_CAPACITY_EXCEEDED"]`. `matched_rules` unchanged.
6. **Freeze** (PS §10.5): If final decision is `DECLINE` and any matched `DECLINE` rule has `freeze: true` -> `actions = [{"type": "FREEZE", "account_id": <account_id>}]` and freeze account permanently for the night. Otherwise `actions = []`.
7. **Apply & store**: Apply money effect (`APPROVE` debits, `HOLD` reserves, `DECLINE` no change; `INTERNAL` approved transfer credits payee immediately, held credits on `LEGIT`), set `balance_after`, store response under `seq`.

## 2. Response Schema (PS §8.1–8.2)
- **HTTP 200**:
  ```json
  {
    "decision": "APPROVE | HOLD | DECLINE | ACK",
    "reason_codes": ["..."],
    "matched_rules": ["..."],
    "actions": [{"type": "FREEZE", "account_id": "..."}],
    "balance_after": 65000,
    "facts": {"fact_name": "value_or_null"},
    "explanation": "..."
  }
  ```
- `balance_after` & `explanation`: required on money events; omit/`null` otherwise.
- `facts`: every non-`event.*` fact (built-in or `f.*`) referenced by **all enabled rules** in the live ruleset (even if unreached due to `stop` or non-matching), with `null` for missing. Do not echo `event.*` or disabled rules' facts.

## 3. Error Table (PS §8.4)
Body is `{"error": "<CODE>"}`. Invalid events (400) change no state and do not take `seq`.
| Status | Code | When |
|---|---|---|
| 400 | `MALFORMED_JSON` | Invalid JSON or not a JSON object |
| 400 | `MISSING_FIELD` | Required field absent or `null` (except `memo` and `counterparty.first_seen` value) |
| 400 | `INVALID_FIELD` | Wrong type, bool-as-int, non-positive amount, unknown enum, bad timestamp |
| 400 | `UNKNOWN_TYPE` | `type` not one of the 15 event types |
| 400 | `UNKNOWN_SESSION` | `session_id` has had no `SESSION_START` |
| 400 | `UNKNOWN_ACCOUNT` | Money event `account_id` or `INTERNAL` transfer `counterparty.account_id` not in `config.accounts` |
| 409 | `PAYLOAD_MISMATCH` | Same `seq` arrives with different payload (ignoring `received_at`) |
| 409 | `STALE_SEQ` | Event arrives after night moved past its `seq` without it |
| 422 | `COMPILATION_FAILED` | (Never returned per D1; ruleset compilation degrades gracefully) |

## 4. Scoring Dimensions (PS §11, 100 marks + Taka saved)
- Facts & features (18), Rule engine (14), Concurrency (12), Out-of-order handling (12), Consequences/Taka (12), Ledger (10), Idempotency (9), Validation (7), Isolation (6).
- **Taka saved**: `Fraud held/declined - 1.5 * Legit held/declined`, normalized against reference service `[0, 1]`.

## 5. Traps & Edge Cases
- **Bool is int in Python**: `isinstance(True, int)` is `True`! Always guard `not isinstance(x, bool)` in validation, evaluator (`eq`, `neq`, `gt`..`lte`, `in`, `not_in`), and `distinct` features.
- **Missing/null/wrong-type in evaluator**: ALL operators except `is_missing` return `False` when fact is missing, `null`, or wrong type—including `neq` and `not_in`! `not` flips `False` -> `True`.
- **Window boundaries**: `[t - W, t]` inclusive on both ends. `include_current` only adds current event if it matches types, filter, and has key.
- **Key missing on current event**: Feature is `None` (missing), even for counts/sums!
- **`latest_field` lookback**: Only check the **latest** qualifying event; if that event lacks the field, return `None` (do NOT look further back).
- **`facts_read` scope**: Must include facts from ALL enabled rules (even after a `stop` rule), excluding `event.*` and disabled rules.
- **Extra fields**: Unlisted extra fields on events are ignored, never rejected.
- **`first_seen` key**: Key is required on `TRANSFER` `counterparty`, but its value may be `null`. `memo` may be absent or `null`.
- **Timestamps**: Strict `YYYY-MM-DDTHH:MM:SS+06:00` (real calendar date, fixed UTC+06:00).
- **Empty arrays/groups**: `all: []` -> `True`; `any: []` -> `False`; `in: []` -> `False`; `not_in: []` -> `True` (if fact present); `contains_any: []` -> `False`; `contains_any: [""]` -> `True` for any present string.
