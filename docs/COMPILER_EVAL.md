# Compiler Evaluation

How the rule compiler is measured, what has been measured so far, and what is
still missing.

The compiler is the highest-leverage code in the project: there is no separate
mark for translation, so a wrong rule loses Facts, Rule engine, Taka and Ledger
marks wherever it changes an outcome. A compile bug is not a cosmetic bug.

---

## 1. What is measured

| Metric | Definition | Target |
|---|---|---|
| **exact AST match** | The compiled rule's condition tree equals the expected tree, under the canonical form (see below). | ≥ 95% |
| **outcome match** | `decision`, `reason`, `freeze` and `stop` all match, regardless of the condition tree. | ≥ 99% |
| **latency p50 / p95** | Wall time of one rule's compilation, end to end. | p95 < 2 s (the budget is 4–5 s, D17) |
| **verifier error rate** | How often a model's answer is rejected by a deterministic verifier. | tracked, not gated |

### The canonical form

`tools/gold.py:canonical` defines "the same rule". Without it the measurement
would be a formatting lottery:

- `all` inside `all` and `any` inside `any` are flattened.
- `all`/`any` children are sorted by their canonical JSON, so the order the
  model happened to use does not matter.
- A group holding a **single** child is the same as that child, so
  `{"all": [leaf]}`, `leaf` and `{"any": [leaf]}` all compare equal.
- `in`/`not_in` **list order is significant** and is preserved, because the
  desk says every element of the list in order.

### The gold set

`tests/data/gold_rules.jsonl` — 300 items, built by `tools/gold.py`:

- **15 adversarial** items, hand-written from the spec's traps: bool vs number
  (`is the number 1`), string vs number (`is the string "7000"`), an empty
  `in` list, `it is not the case that` over a nested group, `contains_any`
  ignoring case, a negative number, Bangla quoted text, and every decoy
  feature family (`out_cnt_60m` ≠ `out_count_60m`, `failed_25m` ≠
  `failed_logins_25m`, `cashouts_10m` is account-based while
  `cash_count_60m` is customer-based, `senders_15m` counts the current event
  while `payers_60m` does not, `out_sum_30m_inc` vs `out_sum_30m`,
  `card_max_120m` vs `card_max_30m`, and an unknown 90-minute window).
- **285 generated** items: a seeded random AST over the real keyword table,
  rendered by `tools/desk_speaker.py` as the English the desk speaks. The AST
  is the expected answer by construction.

The gold set is itself checked for honesty by `tests/test_gold_roundtrip.py`:
the rendered text must never leak a code name, a banned word, an operator
token, or a spelled-out number, and every fact a gold AST references must be a
published keyword (the `unknown.*` prefix is the one deliberate exception).
If the gold text cheats, a compiler failure is the gold set's fault — so this
is checked, not assumed.

---

## 2. Measured results

### 2.1 The deterministic pattern fallback — **measured**

The pattern fallback (`nightwatch/compiler/fallback_parser.py`, D22) needs no
network, so it is measured on the full gold set offline.

| Metric | Value |
|---|---|
| Items | 300 |
| Compiled at all | **157 (52.3%)** |
| Exactly correct | **157 (100% of compiled, 52.3% of all)** |
| **Wrong answers** | **0** |
| Latency p50 / p95 / max | 2.24 ms / 4.14 ms / 14.88 ms |
| Adversarial items compiled | 9 / 15 |

The headline is the **zero wrong answers**. The fallback follows one rule —
*never guess* — so a rule it cannot fully understand becomes a never-matching
placeholder rather than a rule that might fire on the wrong transactions. The
52.3% coverage is therefore a floor on safety, not a claim of capability: the
other 47.7% is refused, and refusing is correct.

### 2.2 The Gemini compiler — **NOT MEASURED**

**No `GEMINI_API_KEY` was usable in the build environment.** The live
evaluation could not be run, so there are **no live accuracy or latency
numbers** in this document. Everything below is a placeholder with the exact
command to fill it in.

To fill this section in:

```bash
python tools/eval_compiler.py --n 60 --no-cache
```

The tool exits non-zero if the exact-match rate falls below 95%. It prints
exact-AST %, outcome %, model calls, model errors, retries, hedges, cache
hits/misses, latency p50/p95, and a per-feature confusion table for the decoy
families.

| Metric | Value |
|---|---|
| Exact AST match | _not measured — run the command above_ |
| Outcome match | _not measured_ |
| Latency p50 / p95 | _not measured_ |
| Verifier error rate | _not measured_ |

### 2.3 The offline test suite — **measured**

| Suite | Tests | Status |
|---|---|---|
| `tests/test_verify.py` | verifier behaviour | pass |
| `tests/test_gemini_client.py` | REST shape, retries, budget, fence stripping | pass |
| `tests/test_gemini_compiler.py` | cache, single-flight, retry, hedging, hard budget, fallback | pass |
| `tests/test_gold_roundtrip.py` | gold set honesty, desk speaker determinism | pass |
| `tests/test_night0_gemini.py` | Night 0 through the Gemini path; timing under 8 s | pass |
| `tests/test_fallback_parser.py` | the pattern fallback | pass |
| **Whole suite** | Run `pytest` for the current count | — |

`ruff check .` → **All checks passed!**

### 2.4 Verifier property tests — **measured**

Five hundred seeded, desk-rendered valid ASTs passed `verify()` with zero
errors. Five hundred AST mutations were also checked; all were rejected or
normalized back to the original by the deterministic outcome override:

| Mutation | Caught / tested |
|---|---:|
| Number | 72 / 72 (100%) |
| String | 72 / 72 (100%) |
| Feature decoy sibling | 72 / 72 (100%) |
| Operator | 71 / 71 (100%) |
| `all` / `any` swap | 71 / 71 (100%) |
| Dropped `not` | 71 / 71 (100%) |
| Outcome | 71 / 71 (100%; corrected to the unambiguous spoken outcome) |

This exposed and fixed false rejections for age-band labels and intrinsic
feature thresholds, a missed threshold at sentence end, missing operator and
group-marker verification, and invalid over-depth trees emitted by the random
gold-rule generator. The generated tree depth is now capped at the loader's
accepted maximum.

`python tools/eval_compiler.py --offline-replay` was run. No recorded fixture
file exists at `tests/data/compiler_fixtures.jsonl`, so replay was correctly
skipped; no model outputs were fabricated.

---

## 3. Timing (PS §6.2, PS §12)

The HTTP budget is 8 s per request. These are measured offline with a scripted
fake client whose delay is the compile latency:

| Scenario | Budget | Expected result |
|---|---|---|---|
| `RULES_UPDATE` behind a 1.5 s gap, compile takes 3.9 s | 8 s HTTP timeout | Return within the 3.5 s compile budget; use deterministic fallback if the model misses it |
| Compile takes longer than the event budget | 4.5 s / 3.5 s | Bound/cancel provider work; return deterministic fallback or a placeholder, with no late patch |

The compile deadline takes precedence over late completion (D18, D25). A
provider request that misses the budget cannot continue in the background or
mutate a later session ruleset.

---

## 4. How the compile chain works

`COMPILER_MODE=auto` (the default) tries, in order (D15):

1. **Persistent cache** — keyed on `sha256(PROMPT_VERSION + "\n" + NFC(text))`
   (D16). Only *verified* model output is cached.
2. **Gemini model chain** — retry with verifier feedback; fail over for
   ordinary model errors and hedge only inside the remaining deadline. HTTP
   429/503 errors skip further provider attempts and go directly to fallback.
3. **Deterministic pattern fallback** — D22, the last resort.
4. **Never-matching placeholder** — the rule keeps its `id`, `priority` and
   `enabled` but can never fire.

The service **never returns 422** (D1, D11). A rule that cannot be compiled
degrades to a placeholder, and a `RULES_UPDATE` that fails entirely keeps the
previous ruleset.

### The trust ladder (D20)

The model's JSON is a *candidate*, never an authority:

- `parse_outcome` decides `decision`, `reason`, `freeze` and `stop` by regex
  whenever the regex is unambiguous. The model is trusted for them only when
  the regex cannot tell.
- `check_numbers` compares every number in the text against the numbers in the
  compiled leaves. A threshold that contradicts the text is an **error**, and
  a candidate with errors is rejected outright.
- `check_quoted` compares quoted values.
- `check_facts` rejects a fact that is not a published keyword, rewriting it
  to `unknown.<slug>` (D21) — usable, but never matching.
- `check_types` compares the leaf value's type against the keyword's declared
  type.
- Explicit spoken operators and desk-speaker group markers are compared with
  the candidate AST (`check_condition_language`, RL §1.3 and §1.7). Numeric
  age-band labels and fixed thresholds intrinsic to features are not treated as
  independent conditions (D27).

Errors and warnings are different. A candidate with **errors** is rejected and
the rule becomes a placeholder. A candidate with only **warnings** is usable
but **never cached**, because it was not fully verified.

---

## 5. Known limitations

1. **The live Gemini numbers are missing.** Everything in §2.2 is a
   placeholder. Until the eval is run with a real key, the model's accuracy
   on the gold set is unknown.
2. **The pattern fallback covers 52.3% of the gold set.** The refusals are
   spread thinly across many features whose desk phrasing the parser does not
   yet know. This is safe but leaves the fallback weaker than it could be.
3. **The gold set is generated by the same speaker the parser reads.** The
   parser's coverage number is therefore optimistic for *real* analyst prose.
   The 15 adversarial items are hand-written and are the honest signal.
4. **The prompt has never been tuned against a live model.** `prompt.py` was
   written from the RL §1.7 semantics, but the iteration loop it was designed
   for ("iterate the prompt until ≥95% exact match") requires the live eval
   that could not be run here.
