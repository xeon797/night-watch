"""FastAPI application for Night Watch (PS §5)."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from contextlib import asynccontextmanager
from typing import Any

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from nightwatch.compiler import build_compiler, get_compiler, set_compiler
from nightwatch.persistence import WalWriter, recover_store
from nightwatch.pipeline import ACK_BODY
from nightwatch.session import SessionStore
from nightwatch.validation import ValidationError, validate

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
)
logger = logging.getLogger("nightwatch.api")

store = SessionStore()


async def _keepalive_loop(url: str) -> None:
    async with httpx.AsyncClient(timeout=10.0) as client:
        while True:
            await asyncio.sleep(480)
            try:
                response = await client.get(f"{url.rstrip('/')}/health")
                response.raise_for_status()
            except (httpx.HTTPError, ValueError) as exc:
                logger.debug("Keepalive ping failed: %s", exc)


@asynccontextmanager
async def lifespan(_: FastAPI):
    wal = WalWriter.from_env()
    store.wal = wal
    await recover_store(store, wal.path)
    keepalive_url = os.environ.get("KEEPALIVE_URL", "").strip()
    keepalive_task = (
        asyncio.create_task(_keepalive_loop(keepalive_url)) if keepalive_url else None
    )
    try:
        yield
    finally:
        if keepalive_task is not None:
            keepalive_task.cancel()
            try:
                await keepalive_task
            except asyncio.CancelledError:
                pass
        store.wal = None


app = FastAPI(title="Night Watch", version="0.3.0", lifespan=lifespan)


def _install_compiler() -> None:
    """Install the compiler for the configured COMPILER_MODE (D15)."""
    mode = os.environ.get("COMPILER_MODE", "auto").strip().lower()
    if mode == "handwritten":
        # Tests and offline runs use the stub; leave it alone.
        return
    try:
        compiler = build_compiler(mode)
    except Exception:
        logger.exception("Could not build the %s compiler; keeping the current one", mode)
        return
    set_compiler(compiler)
    logger.info("Compiler installed: mode=%s", mode)


_install_compiler()


@app.get("/health")
async def health() -> dict[str, str]:
    """Health check endpoint (PS §5)."""
    return {"status": "ok"}


@app.get("/debug/compiler-stats")
async def compiler_stats(request: Request) -> JSONResponse:
    """Compiler statistics. Enabled only when DEBUG_TOKEN is set and matches."""
    expected = os.environ.get("DEBUG_TOKEN")
    if not expected:
        return JSONResponse(status_code=404, content={"error": "NOT_FOUND"})
    if request.headers.get("x-debug-token") != expected:
        return JSONResponse(status_code=403, content={"error": "FORBIDDEN"})
    compiler = get_compiler()
    stats = getattr(compiler, "stats", None)
    if stats is None or not hasattr(stats, "snapshot"):
        return JSONResponse(
            status_code=200,
            content={"mode": os.environ.get("COMPILER_MODE", "auto"), "stats": None},
        )
    snapshot = stats.snapshot()
    snapshot.pop("cache_size", None)
    return JSONResponse(
        status_code=200,
        content={"mode": os.environ.get("COMPILER_MODE", "auto"), "stats": snapshot},
    )


@app.post("/decide")
async def decide(request: Request) -> JSONResponse:
    """Validate and process one Night Watch event synchronously (PS §5, §8.4)."""
    t0 = time.perf_counter()
    raw_bytes = await request.body()
    try:
        payload: Any = json.loads(raw_bytes)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return JSONResponse(status_code=400, content={"error": "MALFORMED_JSON"})

    validated = validate(payload)
    if isinstance(validated, ValidationError):
        return JSONResponse(status_code=validated.status, content=validated.to_dict())

    sid = validated["session_id"]
    seq = validated["seq"]
    ev_type = validated["type"]

    try:
        status, body = await store.submit(validated)
    except Exception:
        logger.exception("Unexpected error in /decide session=%s seq=%s type=%s", sid, seq, ev_type)
        status = 200
        body = dict(ACK_BODY)

    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    decision = body.get("decision") or body.get("error") or "UNKNOWN"
    logger.info(
        "session=%s seq=%s type=%s status=%s decision=%s elapsed_ms=%.2f",
        sid,
        seq,
        ev_type,
        status,
        decision,
        elapsed_ms,
    )
    return JSONResponse(status_code=status, content=body)
