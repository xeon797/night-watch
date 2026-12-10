"""FastAPI application for Night Watch (PS §5)."""

from __future__ import annotations

import json
import logging
import time
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from nightwatch.pipeline import ACK_BODY
from nightwatch.session import SessionStore
from nightwatch.validation import ValidationError, validate

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
)
logger = logging.getLogger("nightwatch.api")

app = FastAPI(title="Night Watch", version="0.2.0")
store = SessionStore()


@app.get("/health")
async def health() -> dict[str, str]:
    """Health check endpoint (PS §5)."""
    return {"status": "ok"}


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
