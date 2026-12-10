# Compiled Rule AST JSON Schema (RL §1.1)

Used by `ruleset_from_compiled(version, default, rules_with_compiled) -> RulesetAST` in `nightwatch/compiler/loader.py`.

## 1. Compiled Rule Object
```json
{
  "id": "R-ATO-02",
  "priority": 10,
  "enabled": true,
  "when": { ... },
  "then": {
    "decision": "APPROVE | HOLD | DECLINE",
    "reason": "ACCOUNT_TAKEOVER | MULE_ACTIVITY | SOCIAL_ENGINEERING_SCAM | CARD_TESTING | DORMANT_REACTIVATION | NONE",
    "freeze": false
  },
  "stop": false
}
```
- `freeze` is optional (defaults to `false`), and `freeze: true` is **only** valid when `decision == "DECLINE"`.
- `priority` (integer) and `enabled` (boolean) are copied from the input rule JSON.

## 2. Condition Tree (`when`, max nesting depth = 5)
A condition node must be **one** of:
1. **Leaf**: `{"fact": "<keyword>", "op": "<op>", "value": <val>}`
   - Valid `op`: `eq`, `neq`, `gt`, `gte`, `lt`, `lte`, `in`, `not_in`, `contains_any`, `is_missing`
   - `gt`/`gte`/`lt`/`lte`: `value` must be a strict `int` (not `bool`).
   - `in`/`not_in`: `value` must be a JSON array (`list`).
   - `contains_any`: `value` must be a JSON array of strings (`list[str]`).
   - `is_missing`: `value` is ignored (may be omitted or `null`).
2. **All**: `{"all": [<condition>, ...]}` (empty `all` is `true`)
3. **Any**: `{"any": [<condition>, ...]}` (empty `any` is `false`)
4. **Not**: `{"not": <condition>}`

## 3. Loader Signature
```python
def ruleset_from_compiled(
    version: str,
    default: dict[str, Any],          # {"decision": ..., "reason": ...}
    rules_with_compiled: list[dict[str, Any]],
) -> RulesetAST
```
Raises `ValueError` with a descriptive path message on any schema, enum, type, or nesting-depth violation.
