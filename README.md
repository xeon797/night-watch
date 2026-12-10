# Night Watch

Night Watch is a single-worker FastAPI service that evaluates a bank's event
stream against English-authored rules. It is designed for RUET CSE Fest 2K27.

## Architecture

- **API and sequencing:** `/decide` validates events and routes them through an
  isolated in-memory session. Events are ordered by `seq`; duplicates replay
  their original response and out-of-order gaps have bounded timers.
- **Recovery:** accepted events and given-up sequence markers are appended to a
  JSONL write-ahead log. At startup, records rebuild balances, holds, freezes,
  history, and stored responses in sequence order. Recovery uses the compile
  cache and deterministic fallback only; it does not call Gemini.
- **Rules:** `COMPILER_MODE=auto` uses verified cache entries, then the Gemini
  model chain when configured, then deterministic pattern parsing or a safe
  placeholder. The evaluator computes rule facts from history and the ledger
  enforces balances, holds, hourly capacity, and freezes.
- **Deployment:** keep one worker because live session state is in memory.
  `/health` is intentionally independent of compiler and session locks.

## Local development

Use Python 3.12, install runtime and development dependencies, then run:

```powershell
python -m pip install -r requirements.txt -r requirements-dev.txt
python -m uvicorn nightwatch.app:app --host 127.0.0.1 --port 8000 --workers 1
```

Set `GEMINI_API_KEY` in the environment to enable live model compilation.
Without it, the cache and deterministic fallback remain available.

Run validation and replay:

```powershell
python -m pytest
ruff check .
python tools/replay.py tests/data/Night_Watch_Night_0.json --url http://127.0.0.1:8000
python tools/replay.py tests/data/Night_Watch_Night_1.json --url http://127.0.0.1:8000
```

## Render configuration

`render.yaml` configures one Uvicorn worker, Python `3.12.8`, and `/health` as
the health-check path. Verify these environment variable **names** in Render:

| Variable | Requirement | Purpose |
|---|---|---|
| `PYTHON_VERSION` | Set by `render.yaml` | Runtime version |
| `COMPILER_MODE` | Set by `render.yaml` | `auto` compiler chain |
| `WAL_PATH` | Set by `render.yaml`; optional override | WAL location; empty string disables persistence |
| `GEMINI_API_KEY` | Optional | Enables live model calls |
| `GEMINI_MODEL` | Optional | Single model fallback when `GEMINI_MODELS` is unset |
| `GEMINI_MODELS` | Optional | Ordered model list |
| `GEMINI_RPM` | Optional | Request-rate token bucket |
| `GEMINI_CONCURRENCY` | Optional | Concurrent model-call limit |
| `COMPILE_BUDGET_SESSION_START_S` | Optional | Bounded start compilation budget |
| `COMPILE_BUDGET_RULES_UPDATE_S` | Optional | Bounded rules-update compilation budget |
| `CACHE_PATH` | Optional | Verified compiler cache location |
| `KEEPALIVE_URL` | Optional | Base service URL for the in-process 480-second pinger |

Render's filesystem may be ephemeral. To retain the WAL across filesystem
recreation or deployment, attach persistent storage and set `WAL_PATH` to its
mount; the default `.cache/nightwatch_wal.jsonl` only survives as long as that
filesystem does. For the 48-hour evaluation window, configure an external
UptimeRobot or cron-job.org monitor to request `/health` every 5 minutes.
