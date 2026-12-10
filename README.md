<div align="center">

# 🌙 Night Watch

### Real-time transaction decisions. Spec-led. Recoverable. Fast.

![Python 3.12](https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/API-FastAPI-009688?logo=fastapi&logoColor=white)
![Render](https://img.shields.io/badge/Deploy-Render-5433FF?logo=render&logoColor=white)
![Testing](https://img.shields.io/badge/Tests-pytest%20%7C%20Ruff-6C5CE7)

**RUET CSE Fest 2K27 · Event-driven fraud detection**

</div>

Night Watch evaluates a bank's event stream against desk-authored rules,
preserving deterministic outcomes across reordered delivery, duplicate
requests, and process restarts.

## 🧭 How it works

```mermaid
flowchart LR
    E["📨 Bank events"] --> V["✅ Validate"]
    V --> S["↕️ Sequence & session"]
    S --> R["🧠 Rule compiler"]
    S --> L["💳 Ledger"]
    R --> D["⚖️ Decision"]
    L --> D
    W[("📜 JSONL WAL")] -. "recover on startup" .-> S
    C[("⚡ Verified cache")] --> R
    G["✨ Gemini · optional"] --> R
    F["🛟 Deterministic fallback"] --> R
    classDef api fill:#dff4ff,stroke:#168aad,color:#073b4c
    classDef engine fill:#eee5ff,stroke:#7b2cbf,color:#3c096c
    classDef durable fill:#dcfce7,stroke:#2d6a4f,color:#1b4332
    class E,V,S api
    class R,L,D,G,F engine
    class W,C durable
```

| Layer | Responsibility |
|---|---|
| **API & ordering** | `/decide` validates each event; a per-night session processes by `seq`, buffers gaps, and replays idempotent duplicates. |
| **Compiler** | `auto` checks verified cache, then bounded Gemini calls, deterministic pattern parsing, and finally a safe placeholder. |
| **Decision engine** | Rules evaluate history-derived facts; the ledger enforces balances, holds, hourly capacity, and freezes. |
| **Recovery** | Accepted events and given-up markers append to a JSONL WAL and rebuild state in sequence order at startup—without external model calls. |

> [!IMPORTANT]
> Run **one worker**: active session state is in memory. `/health` is deliberately
> independent of session locks and compiler work.

## 🚀 Run locally

Use Python 3.12, then install dependencies and start the single-worker service:

```powershell
python -m pip install -r requirements.txt -r requirements-dev.txt
python -m uvicorn nightwatch.app:app --host 127.0.0.1 --port 8000 --workers 1
```

Set `GEMINI_API_KEY` in your environment to enable live model compilation.
Without it, the service still uses verified cache entries and deterministic
fallbacks.

### 🧪 Test & replay

```powershell
python -m pytest
ruff check .
python tools/replay.py tests/data/Night_Watch_Night_0.json --url http://127.0.0.1:8000
python tools/replay.py tests/data/Night_Watch_Night_1.json --url http://127.0.0.1:8000
```

## ☁️ Render deployment

`render.yaml` configures one Uvicorn worker, Python `3.12.8`, and `/health` for
the platform health check. Verify these variable **names** in Render:

| Variable | Needed? | What it controls |
|---|---:|---|
| `PYTHON_VERSION` | Configured | Python runtime |
| `COMPILER_MODE` | Configured | Compiler chain; use `auto` |
| `WAL_PATH` | Configured | WAL location; empty string disables persistence |
| `GEMINI_API_KEY` | Optional | Enables live model calls |
| `GEMINI_MODEL` | Optional | Single model when `GEMINI_MODELS` is unset |
| `GEMINI_MODELS` | Optional | Ordered model fallback chain |
| `GEMINI_RPM` | Optional | Model request-rate limit |
| `GEMINI_CONCURRENCY` | Optional | Concurrent model-call limit |
| `COMPILE_BUDGET_SESSION_START_S` | Optional | Bounded session-start compilation budget |
| `COMPILE_BUDGET_RULES_UPDATE_S` | Optional | Bounded rules-update compilation budget |
| `CACHE_PATH` | Optional | Verified compiler cache location |
| `KEEPALIVE_URL` | Optional | Base URL for the in-process 480-second health pinger |

### 🛡️ Keep the evaluation window warm

Render filesystems may be ephemeral. To preserve the WAL across filesystem
recreation or deployment, attach persistent storage and point `WAL_PATH` at its
mount. The default `.cache/nightwatch_wal.jsonl` survives only as long as that
filesystem does.

For the full **48-hour** evaluation window, configure an external
[UptimeRobot](https://uptimerobot.com/) or [cron-job.org](https://cron-job.org/)
monitor to request `/health` every **5 minutes**. The optional in-process pinger
is supplementary, not a replacement for external monitoring.
